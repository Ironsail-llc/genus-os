"""One person's files: whose they are, what is kept of them, and that they go.

Real Postgres as the application role, and real files.
"""

from __future__ import annotations

import io
import uuid

import pytest
from PIL import Image

from robothor.assistant import files, reading, store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound, AssistantTooLarge
from robothor.assistant.keys import assistant_session_key
from robothor.db.connection import tenant_scope
from robothor.engine import chat_store
from robothor.engine.documents import DocumentPart, create_document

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
        plain = name.startswith("notes.")  # the person's own text, whatever it is called
        assert kept["preview"]["format"] == ("text" if plain else "markdown")


def test_a_sum_nobody_has_worked_out_yet_says_when_it_will_be(alice) -> None:
    sheet = {
        "name": "Costs",
        "columns": [{"name": "Order"}, {"name": "Cost"}],
        "rows": [["A-1", 3], ["Total (not calculated)", {"formula": "=SUM(B2:B2)"}]],
    }
    data = create_document({"file_name": "x", "sheets": [sheet]}, "xlsx").data
    kept = files.add_file(alice, name="costs.xlsx", data=data)
    assert kept["preview"]["rows"] == [
        ["A-1", "3"],
        ["Total (not calculated)", "worked out when you open it"],
    ]
    assert "=SUM(B2:B2) (not calculated)" in reading.read_part(data, "costs.xlsx").text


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
        *[
            (name, name)
            for name in (
                "Letter to Mr. Jones about the contract renewal",
                "Letter to Mr. Jones about the contract renewal.docx",
                "v1.2-draft-without-any-known-ending",
                ".profile",
            )
        ],
    ],
)
def test_a_name_is_only_a_name(alice, given, kept) -> None:
    assert files.add_file(alice, name=given, data=b"words")["name"] == kept


@pytest.mark.parametrize("who", ["admin", "owner", "user", "viewer", "another company"])
def test_nobody_else_has_it(alice, ours, firms, who) -> None:
    project = store.create_project(alice, name="Move")["id"]
    chat = store.create_chat(alice, project_id=project)["id"]
    mine = files.add_file(alice, name="a.txt", data=b"words", project_id=project)["id"]
    assert files.open_file(alice, chat, mine).data == b"words"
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


#: Half of an emoji, as some PDFs have, and a zero byte: Postgres takes neither.
BROKEN = "one\ud83d two\x00 three"


@pytest.mark.parametrize("name", ["odd.pdf", "odd.xlsx"])
def test_letters_that_the_database_cannot_hold_do_not_lose_the_file(
    alice, monkeypatch, name
) -> None:
    def read(*_a, **_k) -> DocumentPart:
        text = f"## Sheet: A\n{BROKEN}" if name.endswith("xlsx") else BROKEN
        return DocumentPart(name.rpartition(".")[2], text)

    monkeypatch.setattr(reading, "read_document_isolated", read)
    kept = files.add_file(alice, name=name, data=b"x")
    shown = kept["preview"].get("text") or kept["preview"]["columns"][0]
    assert shown == "one\ufffd two three"
    chat = store.create_chat(alice)["id"]
    files.attach(alice, chat, [kept["id"]])
    files.keep_scans(alice, kept["id"], {1: BROKEN})
    assert files.open_file(alice, chat, kept["id"]).scans == {1: "one\ufffd two three"}


def test_a_row_in_brackets_is_a_row(alice) -> None:
    import openpyxl

    book = openpyxl.Workbook()
    for row in (["Title", None], ["Order", "Cost"], ["(refund)", -3], ["(hidden columns)", 4]):
        book.active.append(row)
    book.active.merge_cells("A1:B1")
    book.active.column_dimensions["D"].hidden = True
    book.active["D2"] = "secret"
    out = io.BytesIO()
    book.save(out)
    shown = files.add_file(alice, name="a.xlsx", data=out.getvalue())["preview"]
    firsts = [row[0] for row in (shown["columns"], *shown["rows"])]
    assert firsts == ["Title", "Order", "(refund)", "(hidden columns)"]


def test_a_wide_table_shows_its_first_columns(alice) -> None:
    line = ",".join(str(n) for n in range(300))
    shown = files.add_file(alice, name="wide.csv", data=f"{line}\n{line}\n".encode())["preview"]
    assert [len(row) for row in (shown["columns"], *shown["rows"])] == [50, 50]
    assert shown["more"] is True


def test_what_a_chat_or_a_project_holds_is_not_cleaned_away(alice, stored, db_conn) -> None:
    project = store.create_project(alice, name="Move")["id"]
    chat = store.create_chat(alice)["id"]
    always = files.add_file(alice, name="a.txt", data=b"1", project_id=project)["id"]
    sent = files.add_file(alice, name="b.txt", data=b"22")["id"]
    files.attach(alice, chat, [sent])
    made = files.add_made_file(alice, chat, name="c.txt", mime="", data=b"333")["id"]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE assistant_files SET created_at = now() - interval '400 days'")
    files.add_file(alice, name="d.txt", data=b"4")
    assert stored(always, sent, made) == 6


def test_a_projects_file_is_not_sent_and_a_message_has_a_limit(alice, monkeypatch) -> None:
    project = store.create_project(alice, name="Move")["id"]
    chat = store.create_chat(alice, project_id=project)["id"]
    always = files.add_file(alice, name="a.txt", data=b"1", project_id=project)["id"]
    with pytest.raises(AssistantInvalid, match="no longer there"):
        files.attach(alice, chat, [always])
    assert files.get_file(alice, always)["projectId"] == project
    sent = [files.add_file(alice, name=f"{n}.txt", data=b"x")["id"] for n in range(21)]
    with pytest.raises(AssistantInvalid, match="20 files"):
        files.attach(alice, chat, sent)
    assert len(files.attach(alice, chat, sent[:20])) == 20


def test_a_file_finished_after_a_stop_belongs_to_the_question(alice, ours) -> None:
    chat = store.create_chat(alice)["id"]
    key = assistant_session_key(chat)
    question = chat_store.save_message(key, "user", "Make a list", tenant_id=ours.tenant)
    chat_store.save_message(key, "assistant", "Stopped.", tenant_id=ours.tenant)
    made = files.add_made_file(alice, chat, name="a.txt", mime="", data=b"1")["id"]
    assert [f["id"] for f in files.files_made(alice, chat, question)] == [made]


@pytest.mark.parametrize("what", ["add_file", "add_made_file", "attach"])
def test_one_person_is_counted_one_at_a_time(ours, db_conn, what) -> None:
    """Two uploads at once would each see room for one more."""
    bob = ours.actor("admin")
    chat = store.create_chat(bob)["id"]

    def locks() -> int:
        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
            )
            return int(cur.fetchone()[0])

    before = locks()
    if what == "attach":
        files.attach(bob, chat, [])
    elif what == "add_file":
        files.add_file(bob, name="a.txt", data=b"1")
    else:
        files.add_made_file(bob, chat, name="a.txt", mime="", data=b"1")
    assert locks() == before + 1
