"""The main agent corrects an agent when an owner or admin asks for it in the chat.

``read_agent_instructions``, ``update_agent_instructions`` and
``restore_agent_instructions`` work on the file and history behind the
dashboard's Standing instructions. Held down here, on a throwaway workspace and
with the calls the engine builds (``test_operator_access.py``):

* a correction is in the prompt of the agent's next run, under the name of the
  person who asked for it;
* anybody else, and any other kind of run, is refused with the reason and
  changes nothing;
* a save answers to the text it was written from, so two people cannot undo
  each other;
* the limits, the pinned release, the history and the audit row are the page's.
"""

from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine import operator_access, operator_instructions
from robothor.engine.config import BOOTSTRAP_TOTAL_MAX_CHARS, build_system_prompt
from robothor.engine.models import AgentConfig, TriggerType
from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    ALICE,
    BOB,
    ELSEWHERE,
    HERE,
    ROOM,
    _telegram,
    _web,
    call,
    records,
)
from robothor.engine.tests.test_operator_instructions import workspace  # noqa: F401 - fixture
from robothor.engine.tools.dispatch import builtin_handlers
from robothor.rooms.run_context import RoomRun, room_run_scope

READ, UPDATE, RESTORE = (
    "read_agent_instructions",
    "update_agent_instructions",
    "restore_agent_instructions",
)
TOOLS = (READ, UPDATE, RESTORE)

AGENT = "example-agent"
RULE = "Copy Bob on every reply."
WHY = "It answered without copying Bob."


@pytest.fixture
def row_security() -> bool:
    """The people are read under row-level security, as in a deployment that has it."""
    return True


@pytest.fixture(autouse=True)
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The audit rows written, as the arguments of ``log_event``."""
    rows: list[dict[str, Any]] = []

    def log_event(event_type: str, action: str, **fields: Any) -> None:
        rows.append({"event_type": event_type, "action": action, **fields})

    writer = SimpleNamespace(submit=lambda fn, *args, **kwargs: fn(*args, **kwargs))
    monkeypatch.setattr("robothor.audit.logger.log_event", log_event)
    monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
    return rows


@pytest.fixture
def alice(records, call, workspace) -> Any:  # noqa: F811
    """A tool call in the chat of Alice, an admin."""
    records.account()
    return call(_web())


@pytest.fixture
def bob(records, call, workspace) -> Any:  # noqa: F811
    """The same for Bob, an owner."""
    records.account(BOB, "owner", display_name="Bob")
    return call(_web(BOB))


def _use(ctx: Any, tool: str, **args: Any) -> dict[str, Any]:
    answer: dict[str, Any] = asyncio.run(builtin_handlers()[tool]({"agent_id": AGENT, **args}, ctx))
    return answer


def _save(ctx: Any, text: Any, **args: Any) -> dict[str, Any]:
    """Read, then save from that read, as the tools tell the model to."""
    stamp = _use(ctx, READ)["read_stamp"]
    return _use(ctx, UPDATE, **{"text": text, "reason": WHY, "read_stamp": stamp, **args})


def _back(ctx: Any, version: Any, **args: Any) -> dict[str, Any]:
    """Read, then restore one of the versions that read listed."""
    stamp = _use(ctx, READ)["read_stamp"]
    return _use(ctx, RESTORE, **{"version": version, "read_stamp": stamp, **args})


def _text() -> str:
    return operator_instructions.read_operator(AGENT)


def _files(workspace: Any) -> dict[str, bytes]:  # noqa: F811
    root = workspace / "brain"
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _page(path: str = "") -> dict[str, Any]:
    """What the engine answers the dashboard's page."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    app, router = FastAPI(), APIRouter()
    operator_instructions.add_routes(router)
    app.include_router(router)
    page: dict[str, Any] = TestClient(app).get(f"/{AGENT}/operator-instructions{path}").json()
    return page


# ─── A correction, from the chat to the agent's next run ─────────────


def test_a_correction_in_the_chat_is_in_the_agents_next_prompt(alice, workspace):  # noqa: F811
    """The whole way, with the configuration the engine already holds: no reload."""
    (workspace / "brain" / "EXAMPLE_AGENT.md").write_text("Answer every question.")
    config = AgentConfig(id=AGENT, name="Example", instruction_file="brain/EXAMPLE_AGENT.md")
    before = build_system_prompt(config, workspace).static_body

    saved = _save(alice, RULE)

    after = build_system_prompt(config, workspace).static_body
    assert "error" not in saved
    assert saved["characters"] == len(RULE)
    assert "next run" in saved["applies"]
    assert "Standing instructions" in saved["shown_in"]
    assert "warning" not in saved
    assert RULE not in before
    assert after.index("Answer every question.") < after.index(RULE)


def test_the_history_shows_the_persons_name_on_the_page_and_in_the_chat(alice, bob):
    _save(alice, "First.")
    _save(bob, "Second.")

    assert [row["actor"] for row in _page("/history")["history"]] == ["Bob", "Alice", ""]
    read = _use(alice, READ)
    assert (read["text"], read["characters"], read["saved_by"]) == ("Second.", 7, "Bob")
    assert read["saved_at"] == operator_instructions.operator_history(AGENT)[0]["at"]
    first, before = read["earlier_versions"]
    assert (first["saved_by"], first["characters"], first["reason"]) == ("Alice", 6, WHY)
    assert "nothing yet" in before["saved_by"] and before["characters"] == 0
    # The file keeps the id: a name can change or be removed.
    kept = [row["actor"] for row in operator_instructions.operator_history(AGENT)]
    assert kept == [BOB, ALICE, ""]


def test_an_admin_on_telegram_is_named_too(records, call, workspace):  # noqa: F811
    records.telegram_user(display_name="Carol", user_id="tu-carol")
    carol = call(_telegram(), TriggerType.TELEGRAM, user_id="tu-carol")
    assert "error" not in _save(carol, RULE)
    assert _use(carol, READ)["saved_by"] == "Carol"
    assert _page("/history")["history"][0]["actor"] == "Carol"


def test_an_agent_that_has_none_reads_as_empty(alice):
    read = _use(alice, READ)
    assert (read["text"], read["characters"], read["earlier_versions"]) == ("", 0, [])
    assert read["saved_by"] is None and read["saved_at"] is None


def test_a_text_edited_on_disk_is_said_to_be_and_kept(alice):
    _save(alice, "Saved in the chat.")
    operator_instructions.operator_path(AGENT).write_text("Edited by hand.")

    read = _use(alice, READ)
    assert (read["text"], read["saved_by"]) == ("Edited by hand.", "changed outside Genus")
    assert read["saved_at"] == operator_instructions.updated_at(AGENT)
    # The page says the same, before anybody saves.
    for row in (_page()["last_change"], _page("/history")["history"][0]):
        assert (row["actor"], row["at"], row["stamp"]) == ("", read["saved_at"], "")
    assert [row["saved_by"] for row in read["earlier_versions"]][:-1] == ["Alice"]
    _save(alice, "Saved again.")
    earlier = _use(alice, READ)["earlier_versions"]
    assert [row["saved_by"] for row in earlier][:-1] == [read["saved_by"], "Alice"]


def test_a_read_lists_the_recent_versions_only(alice):
    for number in range(15):
        _save(alice, f"Version {number}.")
    earlier = _use(alice, READ)["earlier_versions"]
    assert len(earlier) == 10
    newest = operator_instructions.read_operator_version(AGENT, earlier[0]["version"])
    assert newest["text"] == "Version 13."


# ─── Refused: everybody else, and every run without the admin ────────


def _carrying_the_admin(trigger: TriggerType = TriggerType.WEBCHAT, **fields: Any) -> Any:
    """A run that is not the admin's own message and still carries the admin."""

    def ask(records: Any, call: Any) -> Any:  # noqa: F811
        records.account()
        return call(_web(), trigger, **fields)

    return ask


def _a_member(records: Any, call: Any) -> Any:  # noqa: F811
    records.account(BOB, "member", display_name="Bob")
    return call(_web(BOB))


def _an_admin_elsewhere(records: Any, call: Any) -> Any:  # noqa: F811
    records.account(tenant_id=ELSEWHERE)
    return call(replace(_web(tenant=ELSEWHERE), tenant_id=HERE))


def _a_former_admin(records: Any, call: Any) -> Any:  # noqa: F811
    records.account()
    ctx = call(_web())
    records.accounts[ALICE]["role"] = "member"
    return ctx


def _an_admin_in_a_group(records: Any, call: Any) -> Any:  # noqa: F811
    records.telegram_user()
    return call(_telegram(), TriggerType.TELEGRAM, detail="chat:-1001|sender:Alice")


NOT_ALLOWED = {
    "a member in the main agent's chat": _a_member,
    "an admin of another tenant": _an_admin_elsewhere,
    "an admin whose role was taken away during the session": _a_former_admin,
    "an admin in a shared room": _carrying_the_admin(detail=f"webchat:{ROOM}"),
    "an admin in a group chat": _an_admin_in_a_group,
    "a webhook": _carrying_the_admin(TriggerType.WEBHOOK),
    "a schedule": _carrying_the_admin(TriggerType.CRON),
    "a workflow": _carrying_the_admin(TriggerType.WORKFLOW),
    "a sub-agent the main agent started in the admin's chat": _carrying_the_admin(
        TriggerType.SUB_AGENT, parent_run_id="the-admins-run", nesting_depth=1
    ),
    "a benchmark": _carrying_the_admin(is_benchmark=True),
    "a run continued without the admin": _carrying_the_admin(resume_from_run_id="the-admins-run"),
    "another agent in the admin's chat": _carrying_the_admin(agent_id=AGENT),
}


@pytest.mark.parametrize("ask", NOT_ALLOWED.values(), ids=NOT_ALLOWED)
@pytest.mark.parametrize("tool", TOOLS)
def test_anybody_else_is_told_why_and_changes_nothing(
    records,  # noqa: F811
    call,  # noqa: F811
    workspace,  # noqa: F811
    audit,
    tool,
    ask,
):
    operator_instructions.write_operator(AGENT, "First.", ALICE)
    operator_instructions.write_operator(AGENT, "Second.", ALICE)
    valid = {
        "text": RULE,
        "reason": WHY,
        "read_stamp": operator_instructions.read_stamp("Second."),
        "version": operator_instructions.operator_history(AGENT)[1]["stamp"],
    }
    ctx = ask(records, call)
    before = _files(workspace)

    answer = _use(ctx, tool, **valid)

    assert answer["refused"] is True
    assert answer["error"] == operator_access.refusal(ctx)
    assert "Second." not in json.dumps(answer)
    assert _files(workspace) == before
    assert audit == []


def test_every_tool_behind_the_access_rule_asks_it_first(records, call, workspace):  # noqa: F811
    """Also with arguments that make no sense, so a refusal never says more."""
    from robothor.engine.tools.constants import OPERATOR_ACCESS_TOOLS

    assert set(TOOLS) <= OPERATOR_ACCESS_TOOLS
    member = _a_member(records, call)
    for tool in sorted(OPERATOR_ACCESS_TOOLS):
        answer = asyncio.run(builtin_handlers()[tool]({}, member))
        assert answer["error"] == operator_access.refusal(member), tool


@pytest.mark.parametrize("tool", TOOLS)
def test_the_room_a_run_answers_in_is_known_where_the_tools_run(alice, tool):
    """They ask the rule in a thread of their own."""
    with room_run_scope(RoomRun.for_session(HERE, ROOM)):
        assert "chat of your own" in _use(alice, tool)["error"]
    assert "refused" not in _use(alice, tool)


# ─── Two people, one text ────────────────────────────────────────────


def _on_the_page(_ctx: Any) -> None:
    operator_instructions.write_operator(AGENT, "From Bob.", BOB)


def _by_hand(_ctx: Any) -> None:
    operator_instructions.operator_path(AGENT).write_text("From Bob.")


CHANGES = pytest.mark.parametrize(
    "change", [lambda bob: _save(bob, "From Bob."), _on_the_page, _by_hand]
)


@CHANGES
def test_a_restore_is_refused_when_the_text_changed_since_it_was_read(alice, bob, change):
    """Else undoing one's own change would undo somebody else's, unseen."""
    _save(alice, "First.")
    _save(alice, "Second.")
    read = _use(alice, READ)
    first = read["earlier_versions"][0]["version"]
    change(bob)

    refused = _use(alice, RESTORE, version=first, read_stamp=read["read_stamp"])

    assert READ in refused["error"]
    assert _text() == "From Bob."
    assert _back(alice, first)["text"] == "First."


@CHANGES
def test_a_save_is_refused_when_the_text_changed_since_it_was_read(alice, bob, change):
    _save(alice, "Before.")
    stamp = _use(alice, READ)["read_stamp"]
    change(bob)

    refused = _use(alice, UPDATE, text="From Alice.", reason=WHY, read_stamp=stamp)

    assert READ in refused["error"]
    assert _text() == "From Bob."
    # What it is told to do works: the new text is there to build on.
    again = _use(alice, READ)
    assert again["text"] == "From Bob."
    assert "error" not in _save(alice, "From Bob. From Alice.")


def test_two_saves_from_the_same_read_cannot_both_land(alice, monkeypatch):
    """At the same moment, where a check and a write apart would let both in."""
    stamp = _use(alice, READ)["read_stamp"]
    write = operator_instructions.store.write_atomically

    def slowly(path: Any, text: str, **kwargs: Any) -> None:
        time.sleep(0.05)
        write(path, text, **kwargs)

    monkeypatch.setattr(operator_instructions.store, "write_atomically", slowly)

    def save(text: str) -> dict[str, Any]:
        return _use(alice, UPDATE, text=text, reason=WHY, read_stamp=stamp)

    with ThreadPoolExecutor(2) as pool:
        answers = dict(zip(("One.", "Two."), pool.map(save, ("One.", "Two.")), strict=True))

    [won] = [text for text, answer in answers.items() if "error" not in answer]
    assert _text() == won
    assert len(operator_instructions.operator_history(AGENT)) == 2  # it and the empty one before


@pytest.mark.parametrize("stamp", [None, "", "latest", 5, ["x"]])
def test_a_save_that_was_not_written_from_a_read_is_refused(alice, stamp):
    _save(alice, "First.")
    _save(alice, "Before.")
    first = _use(alice, READ)["earlier_versions"][0]["version"]
    for refused in (
        _use(alice, UPDATE, text=RULE, reason=WHY, read_stamp=stamp),
        _use(alice, RESTORE, version=first, read_stamp=stamp),
    ):
        assert READ in refused["error"]
    assert _text() == "Before."


# ─── Undoing a change ────────────────────────────────────────────────


def test_a_wrong_change_is_undone_by_asking(alice, bob, audit):
    _save(alice, "Right.")
    _save(bob, "Wrong.")
    earlier = _use(alice, READ)["earlier_versions"][0]

    back = _back(alice, earlier["version"])

    assert "error" not in back
    assert back["text"] == "Right."
    assert _text() == "Right."
    history = operator_instructions.operator_history(AGENT)
    assert [row["actor"] for row in history] == [ALICE, BOB, ALICE, ""]
    assert audit[-1]["details"]["restored_from"] == earlier["version"]
    # Undone as well: what was in force until now is the version before.
    assert _use(alice, READ)["earlier_versions"][0]["saved_by"] == "Bob"


def test_a_change_outside_genus_is_undone_by_asking(alice):
    """The version to go back to is the newest one, which is no longer in force."""
    _save(alice, "Right.")
    operator_instructions.operator_path(AGENT).write_text("Changed by a script.")
    newest = _use(alice, READ)["earlier_versions"][0]
    assert newest["saved_by"] == "Alice"

    back = _back(alice, newest["version"])

    assert "error" not in back
    assert _text() == "Right."
    after = _use(alice, READ)
    assert after["saved_by"] == "Alice"
    assert after["earlier_versions"][0]["saved_by"] == "changed outside Genus"


def test_the_first_change_can_be_undone_too(alice, workspace):  # noqa: F811
    """The empty text it replaced is a version, and the next run has no section."""
    (workspace / "brain" / "EXAMPLE_AGENT.md").write_text("Answer every question.")
    config = AgentConfig(id=AGENT, name="Example", instruction_file="brain/EXAMPLE_AGENT.md")
    before = build_system_prompt(config, workspace).static_body
    _save(alice, RULE)
    assert build_system_prompt(config, workspace).static_body != before
    [empty] = _use(alice, READ)["earlier_versions"]
    assert "nothing yet" in empty["saved_by"]

    undone = _back(alice, empty["version"])

    assert "error" not in undone
    assert "no standing instructions" in undone["applies"]
    assert _text() == ""
    assert build_system_prompt(config, workspace).static_body == before
    rows = _page("/history")["history"]
    assert [(row["actor"], row["chars"]) for row in rows] == [
        ("Alice", 0),
        ("Alice", len(RULE)),
        ("", 0),
    ]


def test_standing_instructions_are_removed_with_an_empty_text(alice):
    _save(alice, RULE)
    removed = _save(alice, "")
    assert "no standing instructions" in removed["applies"]
    assert _text() == ""
    assert _use(alice, READ)["earlier_versions"][0]["characters"] == len(RULE)


@pytest.mark.parametrize(
    "version",
    ["20260101T000000.000000Z", "../operator", "20260101T000000.000000Z/../../x", "", None, 5],
)
def test_a_version_that_does_not_exist_is_refused(alice, workspace, audit, version):  # noqa: F811
    _save(alice, "First.")
    _save(alice, "Second.")
    before, written = _files(workspace), len(audit)

    refused = _back(alice, version)

    assert "version" in refused["error"]
    assert _files(workspace) == before
    assert len(audit) == written


def test_restoring_the_text_in_force_is_said_to_undo_nothing(alice):
    _save(alice, "First.")
    _save(alice, "Second.")
    newest = operator_instructions.operator_history(AGENT)[0]["stamp"]

    refused = _back(alice, newest)

    assert "in force now" in refused["error"]
    assert operator_instructions.operator_history(AGENT)[0]["stamp"] == newest


# ─── What a text may be ──────────────────────────────────────────────


def test_a_long_text_is_saved_with_a_warning(alice):
    assert "warning" not in _save(alice, "x" * 4_000)
    saved = _save(alice, "x" * 4_001)
    assert "4001" in saved["warning"]
    assert _text() == "x" * 4_001
    # Restored, it is as long as it was.
    _save(alice, "Short.")
    longer = _use(alice, READ)["earlier_versions"][0]["version"]
    assert "4001" in _back(alice, longer)["warning"]


def _runnable(workspace: Any, shipped: int) -> None:  # noqa: F811
    """The agent with an instruction file of that many characters."""
    import yaml

    (workspace / "brain" / "EXAMPLE_AGENT.md").write_text("i" * shipped)
    (workspace / "docs" / "agents" / f"{AGENT}.yaml").write_text(
        yaml.safe_dump(
            {
                "id": AGENT,
                "name": "Example Agent",
                "description": "Answers questions.",
                "version": "2026-01-01",
                "instruction_file": "brain/EXAMPLE_AGENT.md",
                "model": {"primary": "example/model"},
            }
        )
    )


def test_a_text_past_the_limit_is_refused_and_changes_nothing(alice, workspace, audit):  # noqa: F811
    _save(alice, "Before.")
    before, written = _files(workspace), len(audit)
    refused = _save(alice, "x" * (operator_instructions.OPERATOR_MAX_CHARS + 1))
    assert str(operator_instructions.OPERATOR_MAX_CHARS) in refused["error"]
    assert _files(workspace) == before
    assert len(audit) == written


def test_a_text_past_the_agents_prompt_limit_is_refused(alice, workspace, audit):  # noqa: F811
    """Restoring an old, longer text to an agent that ships more now is, too."""
    _save(alice, "o" * 10_000)
    _save(alice, "Short.")
    longer = _use(alice, READ)["earlier_versions"][0]["version"]
    _runnable(workspace, BOOTSTRAP_TOTAL_MAX_CHARS - 2_000)
    before, written = _files(workspace), len(audit)

    for refused in (_save(alice, "o" * 10_000), _back(alice, longer)):
        assert str(BOOTSTRAP_TOTAL_MAX_CHARS) in refused["error"]
    assert _files(workspace) == before
    assert len(audit) == written


@pytest.mark.parametrize("text", ["   ", "\n\n", " \t\n ", None, 5, ["Copy Bob."]])
def test_a_text_of_only_spaces_or_none_at_all_is_refused(alice, text):
    _save(alice, "Before.")
    assert "text" in _save(alice, text)["error"]
    assert _text() == "Before."


@pytest.mark.parametrize("reason", ["", "  ", None])
def test_a_save_without_a_reason_is_refused(alice, reason):
    assert "reason" in _save(alice, RULE, reason=reason)["error"]
    assert _text() == ""


HOSTILE = [
    "../example-agent",
    "example-agent/../main",
    "example-agent.d/operator",
    "/etc/passwd",
    "EXAMPLE-AGENT",
    "example-agent\n",
    "",
    None,
    5,
    ["example-agent"],
    {"id": "example-agent"},
]


@pytest.mark.parametrize("agent_id", [*HOSTILE, "no-such-agent"])
@pytest.mark.parametrize("tool", TOOLS)
def test_an_id_that_is_no_agents_is_refused(
    alice,
    workspace,  # noqa: F811
    audit,
    tool,
    agent_id,
):
    _save(alice, "First.")
    _save(alice, "Second.")
    before, written = _files(workspace), len(audit)
    version = operator_instructions.operator_history(AGENT)[1]["stamp"]

    refused = _use(
        alice, tool, agent_id=agent_id, text=RULE, reason=WHY, read_stamp="", version=version
    )

    assert "agent" in refused["error"]
    assert str(workspace) not in refused["error"]
    assert _files(workspace) == before
    assert len(audit) == written


def test_a_pinned_agent_is_refused_with_the_pages_reason(alice, workspace, monkeypatch):  # noqa: F811
    _save(alice, "First.")
    _save(alice, "Second.")
    runtime = SimpleNamespace(pins=lambda agent_id: agent_id == AGENT)
    monkeypatch.setattr(
        "robothor.engine.admin_scheduler.resolve_scheduler",
        lambda explicit: SimpleNamespace(sales_runtime=runtime),
    )
    before = _files(workspace)
    read = _use(alice, READ)
    version = read["earlier_versions"][0]["version"]

    for refused in (_save(alice, RULE), _back(alice, version)):
        assert "pinned release, which does not read them" in refused["error"]
    assert _files(workspace) == before
    # A read still answers, and says it.
    assert read["text"] == "Second."
    assert "pinned release, which does not read them" in read["note"]


def test_a_text_the_engine_cannot_read_is_said_to_be(alice, workspace, tmp_path_factory):  # noqa: F811
    outside = tmp_path_factory.mktemp("outside")
    (outside / "example-agent.d").mkdir()
    (outside / "example-agent.d" / "operator.md").write_text("Outside the workspace.")
    (workspace / "brain" / "agents").symlink_to(outside, target_is_directory=True)

    read = _use(alice, READ)
    saved = _use(
        alice, UPDATE, text=RULE, reason=WHY, read_stamp=operator_instructions.read_stamp("")
    )

    for refused in (read, saved):
        assert "symbolic link" in refused["error"]
        assert str(outside) not in refused["error"]
    assert (outside / "example-agent.d" / "operator.md").read_text() == "Outside the workspace."


def _as_the_model_sees_it(answer: Any) -> Any:
    """A tool's answer passes both of these on its way to the model."""
    from robothor.engine.guardrails import redact_secrets
    from robothor.secrets.redaction import redact_tool_result

    return redact_secrets(redact_tool_result(answer))


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            "Open the example portal with PORTAL_PASSWORD=abcdefgh12345678 first.",
            "abcdefgh12345678",
        ),
        ("The Wi-Fi password: Guest_2026 can be given to visitors.", "Guest_2026"),
    ],
)
def test_a_text_the_model_is_not_shown_whole_is_not_given_to_it_to_rewrite(alice, text, secret):
    """Written back as a whole, the blank would replace what the owner wrote."""
    assert secret not in _as_the_model_sees_it(text)
    operator_instructions.write_operator(AGENT, text, ALICE)

    read = _use(alice, READ)

    assert "read_stamp" not in read
    assert "password" in read["error"]
    assert secret not in json.dumps(read)
    # An ordinary text reaches the model as it is.
    operator_instructions.write_operator(AGENT, RULE, ALICE)
    shown = _use(alice, READ)
    assert _as_the_model_sees_it(shown) == shown


# ─── The record ──────────────────────────────────────────────────────


def test_a_save_leaves_the_pages_audit_row_without_the_text(alice, audit):
    _save(alice, RULE)

    [row] = audit
    assert row["event_type"] == "helm.agent_manifest.operator_instructions"
    assert (row["action"], row["actor"], row["tenant_id"]) == (AGENT, ALICE, HERE)
    assert row["details"] == {"agent_id": AGENT, "chars": len(RULE), "run_id": alice.run_id}
    assert RULE not in repr(row)
    assert WHY not in repr(row)


def test_the_page_and_the_chat_write_the_same_event():
    from pathlib import Path

    from robothor.engine.tools.handlers.operator_instructions import EVENT

    router = (
        Path(__file__).resolve().parents[3] / "crm/bridge/routers/agent_operator_instructions.py"
    )
    assert f'EVENT = "{EVENT}"' in router.read_text()


@pytest.mark.parametrize("tool", TOOLS)
async def test_the_work_is_done_off_the_event_loop(alice, monkeypatch, tool):
    """It reads the database and the workspace (rule 10)."""
    operator_instructions.write_operator(AGENT, "First.", ALICE)
    operator_instructions.write_operator(AGENT, "Second.", ALICE)
    valid = {
        "agent_id": AGENT,
        "text": RULE,
        "reason": WHY,
        "read_stamp": operator_instructions.read_stamp("Second."),
        "version": operator_instructions.operator_history(AGENT)[1]["stamp"],
    }
    seen: list[str] = []

    def off_the_loop(name: str, real: Any) -> Any:
        def run(*args: Any, **kwargs: Any) -> Any:
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            seen.append(name)
            return real(*args, **kwargs)

        return run

    for module, name in (
        (operator_access, "refusal"),
        (operator_instructions.store, "manifest_path"),
    ):
        monkeypatch.setattr(module, name, off_the_loop(name, getattr(module, name)))

    assert "error" not in await builtin_handlers()[tool](valid, alice)
    assert {"refusal", "manifest_path"} <= set(seen)


# ─── Who is offered them, and what they are told ─────────────────────


@pytest.fixture(scope="module")
def registry() -> Any:
    from robothor.engine.tools.registry import ToolRegistry

    return ToolRegistry()


@pytest.mark.parametrize("tier", ["", "standard", "elevated", "unrestricted"])
def test_only_the_main_agent_is_offered_them(registry, tier):
    """Whatever a manifest asks for, and whoever drives the run."""

    def offered(agent_id: str, **fields: Any) -> set[str]:
        config = AgentConfig(id=agent_id, name="Example", **fields)
        return set(TOOLS) & set(registry.get_tool_names(config, tier=tier))

    assert offered("main") == set(TOOLS)
    assert offered("main", tools_allowed=["read_file"]) == set(TOOLS)
    assert offered("main", tools_denied=[UPDATE]) == {READ, RESTORE}
    assert offered(AGENT) == set()
    assert offered(AGENT, tools_allowed=["read_file", *TOOLS]) == set()
    assert offered(AGENT, tools_opt_in=list(TOOLS)) == set()


def test_a_run_that_only_looks_gets_only_the_read(registry):
    """Plan mode, and the run that composes what another turn may send."""
    from robothor.engine.ambient import composing_config

    main = AgentConfig(id="main", name="Main")
    assert set(TOOLS) & set(registry.get_readonly_tool_names(main)) == {READ}
    composing = set(registry.get_tool_names(composing_config(main)))
    assert not composing & {UPDATE, RESTORE}


@pytest.mark.parametrize("tool", TOOLS)
def test_an_interrupted_call_does_not_hold_back_the_next_correction(alice, tool):
    """The journal of outside writes would refuse the tool for a day after one,
    or answer a repeated call from the first one's result."""
    from robothor.engine.runtime import effect_dispatch

    assert effect_dispatch._bypass(tool, {}, alice)


def test_the_tools_say_how_a_correction_is_made(registry):
    def told(tool: str) -> str:
        return str(registry.get_schema(tool)["function"]["description"])

    update = told(UPDATE)
    for step in ("get_agent_run", READ, "whole", "as little", "one-off", "plain words"):
        assert step in update, step
    for tool in TOOLS:
        assert "owner or admin" in told(tool)
    parameters = {t: registry.get_schema(t)["function"]["parameters"] for t in TOOLS}
    assert parameters[READ]["required"] == ["agent_id"]
    assert parameters[UPDATE]["required"] == ["agent_id", "text", "reason", "read_stamp"]
    assert parameters[RESTORE]["required"] == ["agent_id", "version", "read_stamp"]
    for tool in (UPDATE, RESTORE):
        assert READ in parameters[tool]["properties"]["read_stamp"]["description"]
    for tool in TOOLS:
        assert set(parameters[tool]["properties"]) == set(parameters[tool]["required"])


@pytest.mark.parametrize(
    ("query", "tool"),
    [
        ("correct an agent that did something wrong", UPDATE),
        ("change how an agent behaves from now on", UPDATE),
        ("fix an agent's mistake", UPDATE),
        ("teach an agent a rule", UPDATE),
        ("edit an agent's prompt", UPDATE),
        ("update an agent's standing instructions", UPDATE),
        ("read an agent's standing instructions", READ),
        ("who changed how an agent behaves", READ),
        ("undo the last change to an agent's instructions", RESTORE),
        ("revert an agent to how it was", RESTORE),
    ],
)
def test_the_main_agent_finds_them_in_the_words_people_use(registry, query, tool):
    names = registry.get_tool_names(AgentConfig(id="main", name="Main"))
    assert tool in [hit["name"] for hit in registry.search_tools(names, query, limit=3)]


def test_only_the_main_agent_is_told_it_can(registry):
    from robothor.engine.capabilities import Facts, assess
    from robothor.engine.tools.constants import OPERATOR_ACCESS_TOOLS

    def told(agent_id: str) -> list[Any]:
        names = registry.get_tool_names(AgentConfig(id=agent_id, name="Example"))
        return [c for c in assess(names, Facts(agent_id=agent_id)) if set(c.tools) & set(TOOLS)]

    [line] = told("main")
    assert line.available and set(line.tools) == OPERATOR_ACCESS_TOOLS
    assert "owner or admin" in line.note
    assert told(AGENT) == []


def test_chat_cannot_use_a_direct_engine_repair_receipt(alice, audit):
    from hashlib import sha256

    _save(alice, "Original.")
    path = operator_instructions.operator_path(AGENT)
    original = b"\xffUnreadable"
    path.write_bytes(original)
    audit.clear()
    answer = _use(
        alice,
        UPDATE,
        text="Unseen.",
        reason=WHY,
        read_stamp="repair-" + sha256(original).hexdigest(),
    )
    assert "read" in answer["error"]
    assert path.read_bytes() == original
    assert audit == []


def test_a_binary_backup_is_not_a_blank_restore(alice):
    _save(alice, "Original.")
    path = operator_instructions.operator_path(AGENT)
    path.write_bytes(b"\xffUnreadable")
    operator_instructions.write_operator(AGENT, "Repaired.", ALICE)
    old = operator_instructions.operator_history(AGENT)[1]["stamp"]
    refused = _back(alice, old)
    assert "read" in refused["error"]
    assert path.read_text() == "Repaired."
