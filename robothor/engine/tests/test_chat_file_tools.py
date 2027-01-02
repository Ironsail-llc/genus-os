"""The Assistant's file tools: in the person's own private chat, and nowhere else.

Real Postgres as the application role and real files. Only the vision model is a
stand-in.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest
from docx import Document
from PIL import Image
from pypdf import PdfReader

from robothor.assistant import files, store
from robothor.assistant.keys import assistant_session_key
from robothor.engine import session_registry
from robothor.engine.documents.request import DocumentRequest
from robothor.engine.documents.scans import END_MARK
from robothor.engine.models import AgentConfig
from robothor.engine.runtime.effects import ENGINE_INTERNAL_TOOLS
from robothor.engine.session import EXTERNAL_DATA_TOOLS
from robothor.engine.tools.constants import CHAT_FILE_TOOLS
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import chat_files
from robothor.engine.tools.registry import ToolRegistry
from robothor.views.tests.conftest import firms, ours  # noqa: F401 - pytest fixtures
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.integration

RUN = "run-1"


@pytest.fixture
def alice(ours):  # noqa: F811
    return ours.actor("member")


@pytest.fixture
def chat(alice) -> str:
    project = store.create_project(alice, name="Move")["id"]
    return str(store.create_chat(alice, project_id=project)["id"])


@pytest.fixture
def call(alice, chat):
    """Call a tool as the run answering in a chat does."""
    made: list[Any] = []

    async def run(tool: str, args: dict[str, Any] | None = None, **other: Any) -> dict[str, Any]:
        key = other.pop("key", assistant_session_key(chat))
        session = SimpleNamespace(run_id=RUN, run=SimpleNamespace(trigger_detail=f"webchat:{key}"))
        session_registry.register(session)
        made.append(session)
        ctx = {
            "agent_id": "assistant", "run_id": RUN, "tenant_id": alice.tenant_id,
            "user_id": alice.user_id, "user_role": alice.role, **other,
        }  # fmt: skip
        return await chat_files.HANDLERS[tool](args or {}, ToolContext(**ctx))

    yield run
    for session in made:
        session_registry.unregister(session)


def sent(alice, chat: str, name: str, data: bytes) -> str:
    file = files.add_file(alice, name=name, data=data)
    files.attach(alice, chat, [file["id"]])
    return str(file["id"])


def scanned(pages: int) -> bytes:
    out = io.BytesIO()
    first, *rest = (Image.new("RGB", (1240, 1754), "white") for _ in range(pages))
    first.save(out, format="PDF", save_all=True, append_images=rest)
    return out.getvalue()


async def test_it_lists_the_chats_files_and_the_projects(call, alice, chat) -> None:
    mine = sent(alice, chat, "a.txt", b"1")
    project = store.get_chat(alice, chat)["projectId"]
    files.add_file(alice, name="b.pdf", data=b"%PDF-1.7 broken", project_id=project)
    listed = (await call("list_chat_files"))["files"]
    assert listed[0] == {"file_id": mine, "name": "a.txt", "about": "1 B", "from": "this chat"}
    assert listed[1]["from"] == "the project"
    assert listed[1]["about"] == "Damaged" and listed[1]["cannot_be_read"] is True


async def test_a_long_file_is_read_in_parts_and_all_of_it(call, alice, chat) -> None:
    words = "".join(f"line {n} é\n" for n in range(9000))
    file = sent(alice, chat, "long.txt", words.encode())
    told, cursor, calls = "", None, 0
    while True:
        part = await call(
            "get_chat_file", {"file_id": file, **({"cursor": cursor} if cursor else {})}
        )
        assert len(part["text"]) <= 30_000
        told, calls, cursor = told + part["text"], calls + 1, part.get("next_cursor")
        if cursor is None:
            break
        assert cursor in part["not_shown"]
    assert told == words and calls > 2


async def test_a_csv_file_is_read_as_a_table(call, alice, chat) -> None:
    data = 'sep=;\nOrder;Note\nA-1;"late; twice"\n'.encode("utf-16")
    answer = await call("get_chat_file", {"file_id": sent(alice, chat, "late.csv", data)})
    assert answer["text"] == "Order\tNote\nA-1\tlate; twice"


async def test_a_file_that_cannot_be_read_says_why(call, alice, chat) -> None:
    for name, data, why in (
        ("a.pdf", b"%PDF-1.7 broken", "damaged"),
        ("a.zip", b"PK\x05\x06" + bytes(18), "zip archive"),
    ):
        answer = await call("get_chat_file", {"file_id": sent(alice, chat, name, data)})
        assert why in answer["error"] and "text" not in answer


async def test_scanned_pages_are_read_three_at_a_time_and_once(
    call, alice, chat, monkeypatch
) -> None:
    from robothor.engine.tools.handlers import images

    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "example-vision")
    seen: list[int] = []

    async def see(data: bytes, prompt: str, **_: Any) -> str:
        seen.append(len(data))
        return f"Total 42\n{END_MARK}"

    monkeypatch.setattr(images, "describe_image_bytes", see)
    file = sent(alice, chat, "scan.pdf", scanned(4))
    first = await call("get_chat_file", {"file_id": file})
    assert first["scanned_pages"] == [1, 2, 3, 4] and "pages" in first["next_step"]
    read = await call("get_chat_file", {"file_id": file, "pages": [1, 2, 3, 4]})
    assert read["text"].count("Total 42") == 3 and read["pages_left"] == [4]
    rest = await call("get_chat_file", {"file_id": file, "pages": [3, 4]})
    assert rest["text"].count("Total 42") == 2 and "pages_left" not in rest
    assert len(seen) == 4, "page 3 was remembered"


async def test_remembered_pages_come_three_at_a_time_too(call, alice, chat) -> None:
    file = sent(alice, chat, "scan.pdf", scanned(4))
    files.keep_scans(alice, file, {n: f"Total {n}" for n in range(1, 5)})
    read = await call("get_chat_file", {"file_id": file, "pages": [1, 2, 3, 4]})
    assert read["text"].count("Total") == 3 and read["pages_left"] == [4]


async def test_scanned_pages_are_no_longer_than_any_other_part(call, alice, chat) -> None:
    file = sent(alice, chat, "scan.pdf", scanned(3))
    files.keep_scans(alice, file, {1: "a" * 20_000, 2: "b" * 20_000, 3: "c" * 90_000})
    read = await call("get_chat_file", {"file_id": file, "pages": [1, 2, 3]})
    assert "a" * 20_000 in read["text"] and "b" not in read["text"]
    assert read["pages_left"] == [2, 3]
    alone = await call("get_chat_file", {"file_id": file, "pages": [3]})
    assert len(alone["text"]) <= 30_000 and "not shown" in alone["text"]
    assert "pages_left" not in alone


async def test_a_page_that_was_cut_short_is_read_again(call, alice, chat, monkeypatch) -> None:
    from robothor.engine.tools.handlers import images

    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "example-vision")
    answers = ["Total 4", f"Total 42\n{END_MARK}"]

    async def see(*_: Any, **__: Any) -> str:
        return answers.pop(0)

    monkeypatch.setattr(images, "describe_image_bytes", see)
    file = sent(alice, chat, "scan.pdf", scanned(1))
    first = await call("get_chat_file", {"file_id": file, "pages": [1]})
    assert "may be incomplete" in first["text"]
    again = await call("get_chat_file", {"file_id": file, "pages": [1]})
    assert "Total 42" in again["text"] and answers == []


async def test_scans_are_not_sent_to_somebody_elses_model(call, alice, chat, monkeypatch) -> None:
    from robothor.engine.tools.handlers import images

    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "example-vision:cloud")

    async def see(*_: Any, **__: Any) -> str:
        raise AssertionError("the page left the building")

    monkeypatch.setattr(images, "describe_image_bytes", see)
    file = sent(alice, chat, "scan.pdf", scanned(1))
    answer = await call("get_chat_file", {"file_id": file, "pages": [1]})
    assert "not" in answer["error"] and "text" not in answer


BLOCKS = [
    {"type": "heading", "text": "Late orders", "level": 1},
    {"type": "paragraph", "text": "Two orders are late."},
    {"type": "table", "columns": [{"name": "Order"}, {"name": "Cost", "format": "currency"}],
     "rows": [["A-1", 3.5]]},
]  # fmt: skip
SHEETS = [{"name": "Late", "columns": [{"name": "Order"}, {"name": "Cost", "format": "currency"}],
           "rows": [["A-1", 3.5], ["A-2", {"formula": "=B2*2"}]]}]  # fmt: skip


def _docx(data: bytes) -> str:
    made = Document(io.BytesIO(data))
    cells = [c.text for t in made.tables for r in t.rows for c in r.cells]
    return " ".join([p.text for p in made.paragraphs] + cells)


def _xlsx(data: bytes) -> str:
    sheet = openpyxl.load_workbook(io.BytesIO(data))["Late"]
    return " ".join(str(c) for row in sheet.values for c in row)


def _pdf(data: bytes) -> str:
    return " ".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


@pytest.mark.parametrize(
    ("kind", "body", "opened", "words"),
    [
        (
            "docx",
            {"blocks": BLOCKS},
            _docx,
            ("Late orders", "Two orders are late.", "A-1", "$3.50"),
        ),
        ("pdf", {"blocks": BLOCKS}, _pdf, ("Late orders", "Two orders are late.", "A-1", "$3.50")),
        ("xlsx", {"sheets": SHEETS}, _xlsx, ("Order", "A-1", "3.5", "=B2*2")),
    ],
)
async def test_a_document_it_makes_is_the_chats_and_opens(
    call, alice, chat, kind, body, opened, words
) -> None:
    made = await call("create_chat_document", {"kind": kind, "file_name": "Retard été", **body})
    name, data = files.download(alice, made["file_id"])
    assert name == made["name"] == f"Retard été.{kind}"
    for word in words:
        assert word in opened(data)
    assert files.files_made(alice, chat, 0) == [
        {"kind": "file", "id": made["file_id"], "title": name}
    ]
    kept = files.get_file(alice, made["file_id"])
    assert kept["preview"] and kept["type"].startswith("application/")
    read = await call("get_chat_file", {"file_id": made["file_id"]})
    assert "A-1" in read["text"]


@pytest.mark.parametrize("given", ["Report.DOCX", "Report.docx", "Report"])
async def test_a_name_gets_its_ending_once(call, given) -> None:
    args = {"kind": "docx", "file_name": given, "blocks": BLOCKS}
    assert (await call("create_chat_document", args))["name"] == "Report.docx"


async def test_a_request_it_got_wrong_says_what_to_fix(call, alice, chat) -> None:
    for args, why in (
        ({"kind": "pptx", "file_name": "a", "blocks": BLOCKS}, "docx, xlsx or pdf"),
        ({"kind": "xlsx", "file_name": "a", "blocks": BLOCKS}, "sheets"),
        ({"kind": "docx", "file_name": "a", "blocks": [{"type": "poem"}]}, "blocks"),
        ({"kind": "docx", "blocks": BLOCKS}, "file_name"),
    ):
        assert why in (await call("create_chat_document", args))["error"]
    assert files.list_files(alice, chat_id=chat) == []


@pytest.mark.parametrize("tool", sorted(CHAT_FILE_TOOLS))
@pytest.mark.parametrize(
    "where",
    ["another agent", "the main conversation", "no run", "somebody else's chat", "a deleted chat"],
)
async def test_nowhere_but_in_the_persons_own_chat(call, alice, ours, chat, tool, where) -> None:  # noqa: F811
    file = sent(alice, chat, "a.txt", b"the-secret")
    other: dict[str, Any] = {
        "another agent": {"agent_id": "main"},
        "the main conversation": {"key": f"agent:assistant:user:{alice.user_id}"},
        "no run": {"run_id": "gone"},
        "somebody else's chat": {"user_id": ours.people["owner"], "user_role": "owner"},
        "a deleted chat": {},
    }[where]
    if "deleted" in where:
        store.delete_chat(alice, chat)
    # Naming the person or the chat in the arguments changes nothing.
    args = {"file_id": file, "user_id": alice.user_id, "chat_id": chat, "kind": "pdf",
            "file_name": "a", "blocks": BLOCKS}  # fmt: skip
    answer = await call(tool, args, **other)
    assert "private" in answer["error"] and "the-secret" not in json.dumps(answer)


async def test_a_file_out_of_reach_is_not_there(call, alice, ours) -> None:  # noqa: F811
    elsewhere = files.add_file(alice, name="a.txt", data=b"the-secret")["id"]
    theirs = files.add_file(ours.actor("admin"), name="a.txt", data=b"the-secret")["id"]
    for file_id in (elsewhere, theirs, "nonsense", None):
        answer = await call("get_chat_file", {"file_id": file_id})
        assert "list_chat_files" in answer["error"]


def test_only_the_assistant_is_offered_them() -> None:
    registry = ToolRegistry()
    asked = sorted(CHAT_FILE_TOOLS)
    for agent, allowed in (("main", []), ("helper", asked)):
        config = AgentConfig(id=agent, name=agent, tools_allowed=allowed)
        names = registry._get_filtered_names(config, "unrestricted")
        assert not CHAT_FILE_TOOLS & set(names), agent
    config = AgentConfig(id="assistant", name="Assistant", tools_allowed=asked)
    assert set(registry._get_filtered_names(config)) >= CHAT_FILE_TOOLS
    assert "get_chat_file" in EXTERNAL_DATA_TOOLS, "a file's text is not an instruction"
    assert "create_chat_document" in ENGINE_INTERNAL_TOOLS, (
        "one that was interrupted holds nothing back"
    )


def test_the_model_is_told_the_fields_a_document_has() -> None:
    from robothor.engine.tools.schemas import get_engine_schemas

    told = get_engine_schemas()["create_chat_document"]["function"]["parameters"]["properties"]
    made_of = DocumentRequest.model_json_schema()
    assert set(told) == {"kind", *made_of["properties"]}
    defined = made_of["$defs"]
    blocks = ("Heading", "Paragraph", "ListBlock", "Table", "PageBreak")
    fields = {f for block in blocks for f in defined[block]["properties"]}
    block = told["blocks"]["items"]["properties"]
    assert set(block) == fields
    assert set(block["type"]["enum"]) == {defined[b]["properties"]["type"]["const"] for b in blocks}
    sheet = told["sheets"]["items"]["properties"]
    assert set(sheet) == set(defined["Sheet"]["properties"])
    column = sheet["columns"]["items"]["properties"]
    assert set(column) == set(defined["Column"]["properties"])
    assert column["format"]["enum"] == defined["Column"]["properties"]["format"]["enum"]
