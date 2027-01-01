"""One person's files: whose they are, what is kept of them, and that they go.

Real Postgres as the application role, and real files.
"""

from __future__ import annotations

import io
import uuid

import pytest
from PIL import Image

from robothor.assistant import files, store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound, AssistantTooLarge
from robothor.db.connection import tenant_scope
from robothor.engine.documents import create_document

pytestmark = pytest.mark.integration


def office(kind: str, rows: int = 2) -> bytes:
    if kind == "xlsx":
        sheet = {
            "name": "Late",
            "columns": [{"name": "Order"}, {"name": "Cost", "format": "currency"}],
            "rows": [[f"A-{n}", n] for n in range(rows)],
        }
        request = {"file_name": "x", "sheets": [sheet, {**sheet, "name": "Done"}]}
    else:
        blocks = [{"type": "paragraph", "text": f"Paragraph {n}."} for n in range(rows)]
        request = {"file_name": "x", "blocks": blocks}
    return create_document(request, kind).data


def scan(kind: str = "PDF") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1240, 1754), "white").save(out, format=kind)
    return out.getvalue()


@pytest.fixture
def alice(ours):
    return ours.actor("member")


@pytest.fixture
def stored(db_conn):
    """How many bytes the database holds for these files."""

    def count(*ids: str) -> int:
        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT coalesce(sum(length(data)), 0) FROM assistant_files "
                "WHERE id::text = ANY(%s)",
                (list(ids),),
            )
            return int(cur.fetchone()[0])

    return count


def test_a_file_comes_back_as_it_went_in(alice) -> None:
    data = office("docx")
    kept = files.add_file(alice, name="Plan été.docx", data=data, mime="application/x-test")
    assert set(kept) == {
        "id", "name", "type", "size", "state", "detail", "projectId", "preview", "createdAt",
    }  # fmt: skip
    assert (kept["name"], kept["size"], kept["state"]) == ("Plan été.docx", len(data), "ready")
    assert files.download(alice, kept["id"]) == ("Plan été.docx", data)
    assert files.get_file(alice, kept["id"]) == kept


@pytest.mark.parametrize(
    ("name", "make", "detail", "preview"),
    [
        ("late.xlsx", lambda: office("xlsx"), "2 sheets", ("table", ["Order", "Cost"])),
        ("late.csv", lambda: b"Order;Cost\nA-1;3,50\n", "20 B", ("table", ["Order", "Cost"])),
        ("plan.docx", lambda: office("docx"), None, ("text", "Paragraph 0.")),
        ("plan.pdf", lambda: office("pdf"), "1 page", ("text", "Paragraph 0.")),
        ("notes.md", lambda: "# Café\nplain words".encode(), "19 B", ("text", "# Café")),
        ("notes.txt", lambda: "Café".encode("utf-16"), "10 B", ("text", "Café")),
        ("scan.pdf", scan, "1 page, scanned", None),
        ("photo.png", lambda: scan("PNG"), "Picture", None),
    ],
)
def test_the_person_sees_how_it_starts(alice, name, make, detail, preview) -> None:
    kept = files.add_file(alice, name=name, data=make())
    assert kept["state"] == "ready"
    if detail:
        assert kept["detail"] == detail
    if preview is None:
        assert kept["preview"] is None
        return
    kind, start = preview
    assert kept["preview"]["kind"] == kind and kept["preview"]["more"] is (name == "late.xlsx")
    if kind == "table":
        assert kept["preview"]["columns"] == start
        assert all(len(row) == 2 for row in kept["preview"]["rows"])
    else:
        assert start in kept["preview"]["text"]


def test_a_long_table_says_there_is_more(alice) -> None:
    shown = files.add_file(alice, name="long.xlsx", data=office("xlsx", 500))["preview"]
    assert shown["more"] is True and 10 <= len(shown["rows"]) < 500


@pytest.mark.parametrize(
    ("name", "data", "detail"),
    [
        ("broken.pdf", b"%PDF-1.7 nothing", "Damaged"),
        ("photo.heic", b"\x00\x01" * 9, "Not readable"),
    ],
)
def test_what_cannot_be_read_is_kept_and_says_so(alice, name, data, detail) -> None:
    kept = files.add_file(alice, name=name, data=data)
    assert (kept["state"], kept["detail"], kept["preview"]) == ("failed", detail, None)
    assert files.download(alice, kept["id"]) == (name, data)


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\alice\\plan.txt", "plan.txt"),
        ('a\r\nX-Evil: "1".txt', 'a X-Evil: "1".txt'),
        ("invoice\u202efdp.exe", "invoicefdp.exe"),
        ("", "file"),
        ("x" * 400 + ".docx", "x" * 195 + ".docx"),
    ],
)
def test_a_name_is_only_a_name(alice, given, kept) -> None:
    assert files.add_file(alice, name=given, data=b"words")["name"] == kept


@pytest.mark.parametrize("who", ["admin", "owner", "user", "viewer", "another company"])
def test_nobody_else_has_it(alice, ours, firms, who) -> None:
    project = store.create_project(alice, name="Move")["id"]
    chat = store.create_chat(alice)["id"]
    mine = files.add_file(alice, name="a.txt", data=b"words", project_id=project)["id"]
    firm = firms.theirs if "company" in who else ours
    other = firm.actor("owner" if "company" in who else who)
    calls = (
        lambda: files.get_file(other, mine),
        lambda: files.download(other, mine),
        lambda: files.delete_file(other, mine),
        lambda: files.list_files(other, project_id=project),
        lambda: files.list_files(other, chat_id=chat),
        lambda: files.add_file(other, name="b.txt", data=b"b", project_id=project),
        lambda: files.attach(other, chat, [mine]),
        lambda: files.add_made_file(other, chat, name="b.txt", mime="", data=b"b"),
        lambda: files.open_file(other, chat, mine),
    )
    with tenant_scope(firm.tenant):
        for call in calls:
            with pytest.raises(AssistantNotFound):
                call()
        other_chat = store.create_chat(other)["id"]
        with pytest.raises(AssistantInvalid):
            files.attach(other, other_chat, [mine])
    assert files.get_file(alice, mine)["id"] == mine


def test_a_chat_reads_its_own_files_and_its_projects_and_no_others(alice) -> None:
    move, home = (store.create_project(alice, name=n)["id"] for n in ("Move", "Home"))
    chat = store.create_chat(alice, project_id=move)["id"]
    other = store.create_chat(alice, project_id=home)["id"]
    sent = files.add_file(alice, name="sent.txt", data=b"1")
    always = files.add_file(alice, name="always.txt", data=b"2", project_id=move)
    hidden = files.add_file(alice, name="hidden.txt", data=b"3", project_id=home)
    assert [f["id"] for f in files.attach(alice, chat, [sent["id"]])] == [sent["id"]]
    assert {f["name"] for f in files.files_in_reach(alice, chat)} == {"sent.txt", "always.txt"}
    assert [f["name"] for f in files.list_files(alice, chat_id=chat)] == ["sent.txt"]
    assert [f["name"] for f in files.list_files(alice, project_id=move)] == ["always.txt"]
    assert always["projectId"] == move and sent["projectId"] is None
    assert files.open_file(alice, chat, always["id"]).data == b"2"
    for chat_id, file_id in ((chat, hidden["id"]), (other, sent["id"])):
        with pytest.raises(AssistantNotFound):
            files.open_file(alice, chat_id, file_id)


def test_sending_again_is_fine_and_a_file_goes_to_one_chat(alice) -> None:
    chat, other = (store.create_chat(alice)["id"] for _ in range(2))
    sent = files.add_file(alice, name="a.txt", data=b"1")["id"]
    for _ in range(2):
        assert len(files.attach(alice, chat, [sent])) == 1
    for bad in ([sent], [str(uuid.uuid4())], ["nonsense"], "abc", [3]):
        with pytest.raises(AssistantInvalid):
            files.attach(alice, other, bad)


def test_deleting_a_chat_a_project_or_a_file_deletes_the_bytes(alice, stored) -> None:
    project = store.create_project(alice, name="Move")["id"]
    chat = store.create_chat(alice, project_id=project)["id"]
    loose = files.add_file(alice, name="a.txt", data=b"1")["id"]
    sent = files.add_file(alice, name="b.txt", data=b"22")["id"]
    always = files.add_file(alice, name="c.txt", data=b"333", project_id=project)["id"]
    files.attach(alice, chat, [sent])
    made = files.add_made_file(alice, chat, name="d.txt", mime="text/plain", data=b"4444")["id"]
    assert stored(loose, sent, always, made) == 10
    files.delete_file(alice, loose)
    assert stored(loose, sent, always, made) == 9
    store.delete_project(alice, project)
    assert stored(loose, sent, always, made) == 6
    store.delete_chat(alice, chat)
    assert stored(loose, sent, always, made) == 0
    with pytest.raises(AssistantNotFound):
        files.add_made_file(alice, chat, name="late.txt", mime="", data=b"5")


def test_a_file_never_sent_goes_after_a_day(alice, stored, db_conn) -> None:
    old = files.add_file(alice, name="a.txt", data=b"1")["id"]
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE assistant_files SET created_at = now() - interval '25 hours' WHERE id = %s",
            (old,),
        )
    new = files.add_file(alice, name="b.txt", data=b"22")["id"]
    assert stored(old, new) == 2


def test_the_limits_say_what_they_are(alice, monkeypatch) -> None:
    assert files.MAX_FILE_BYTES == 25 * 1024 * 1024 and files.MAX_MESSAGE_FILES == 20
    with pytest.raises(AssistantInvalid, match="empty"):
        files.add_file(alice, name="a.txt", data=b"")
    monkeypatch.setattr(files, "MAX_FILE_BYTES", 2 * 1024 * 1024)
    with pytest.raises(AssistantTooLarge, match="2 MB"):
        files.add_file(alice, name="a.txt", data=b"x" * (2 * 1024 * 1024 + 1))
    monkeypatch.setattr(files, "MAX_FILES", 2)
    project = store.create_project(alice, name="Move")["id"]
    for n in range(2):
        files.add_file(alice, name=f"{n}.txt", data=b"x", project_id=project)
    with pytest.raises(AssistantInvalid, match="2 files"):
        files.add_file(alice, name="3.txt", data=b"x", project_id=project)
    chat = store.create_chat(alice)["id"]
    sent = [files.add_file(alice, name=f"{n}.txt", data=b"x")["id"] for n in range(3)]
    with pytest.raises(AssistantInvalid, match="2 files"):
        files.attach(alice, chat, sent)
    monkeypatch.setattr(files, "MAX_STORED_BYTES", 1)
    with pytest.raises(AssistantInvalid, match="Delete"):
        files.add_file(alice, name="4.txt", data=b"x")
