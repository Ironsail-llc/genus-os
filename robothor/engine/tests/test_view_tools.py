# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""The main agent's view tools (``view_*``).

They compose what the person sees and nothing else: they act as the verified
person on the run, return no records, cannot run a record's action, and keep a
view only through ``view_save``.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine.tools.constants import OPT_IN_TOOLS, READONLY_TOOLS, VIEW_TOOLS
from robothor.engine.tools.dispatch import ToolContext, builtin_handlers
from robothor.engine.tools.handlers import views as view_tools
from robothor.views.tests.conftest import firms, ours  # noqa: F401 - pytest fixtures
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture

NAMES = {"view_list", "view_read", "view_show", "view_update", "view_save"}
BLOCKS = [
    {
        "component": "render_data_table",
        "source": {"name": "tasks", "params": {"search": "North"}},
        "props": {"columns": ["title", "status"]},
    }
]


def _ctx(firm: Any, role: str = "member", **over: Any) -> ToolContext:
    fields: dict[str, Any] = {
        "agent_id": "main",
        "run_id": "run-1",
        "tenant_id": firm.tenant,
        "user_id": firm.people.get(role, ""),
        "user_role": role,
    }
    return ToolContext(**{**fields, **over})


def _call(tool: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return asyncio.run(view_tools.HANDLERS[tool](args, ctx))


# ─── the surface ─────────────────────────────────────────────────────────


def test_the_tools_are_registered_and_opt_in():
    from robothor.engine.tools.schemas import get_engine_schemas

    assert set(view_tools.HANDLERS) == NAMES == VIEW_TOOLS
    assert set(builtin_handlers()) >= NAMES
    assert set(get_engine_schemas()) >= NAMES
    assert OPT_IN_TOOLS >= NAMES
    assert {"view_list", "view_read"} == READONLY_TOOLS & NAMES


def test_the_schema_lists_the_real_sources_and_fields():
    from robothor.engine.tools.schemas import get_engine_schemas
    from robothor.views.sources import SOURCES, visible_columns

    text = json.dumps(get_engine_schemas()["view_show"])
    for source in SOURCES.values():
        assert source.name in text
        for field in visible_columns(source):
            assert field.key in text


def test_the_examples_in_the_schema_are_valid():
    from robothor.engine.tools.schemas import get_engine_schemas
    from robothor.rooms.access import Actor
    from robothor.views.spec import validate_spec

    shown = get_engine_schemas()["view_show"]["function"]["parameters"]["properties"]["blocks"]
    examples = re.findall(r"^\{.*\}$", shown["description"], re.MULTILINE)
    assert len(examples) >= 2
    actor = Actor("11111111-1111-4111-8111-111111111111", "member", "acme")
    for text in examples:
        assert validate_spec(actor, {"title": "x", "blocks": [json.loads(text)]})
    assert any('"company"' in text and '"filters"' in text for text in examples)


def test_no_agent_tool_can_run_a_record_action():
    """Not by name, and not by import: the engine never reaches ``run_action``."""
    from robothor.views.actions import ACTIONS

    handlers = builtin_handlers()
    assert not {a for a in ACTIONS if a in handlers or a.replace(".", "_") in NAMES}
    tree = ast.parse(inspect.getsource(view_tools))
    named = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    named |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert "run_action" not in named


def test_the_main_agent_has_them_and_a_worker_does_not():
    from robothor.engine.models import AgentConfig
    from robothor.engine.tools.registry import ToolRegistry

    registry = ToolRegistry()
    main = registry._get_filtered_names(AgentConfig(id="main", name="Main"))
    worker = registry._get_filtered_names(AgentConfig(id="worker", name="Worker"))
    assert set(main) >= NAMES
    assert not set(worker) & NAMES


# ─── who is asking ───────────────────────────────────────────────────────


@pytest.mark.parametrize("tool", sorted(NAMES))
@pytest.mark.parametrize(
    "over",
    [
        {"user_id": "", "user_role": ""},
        {"user_role": "service"},
        {"identity": SimpleNamespace(verified=False)},
    ],
)
def test_no_verified_person_no_views(tool, over):
    firm = SimpleNamespace(tenant="acme", people={"member": "11111111-1111-4111-8111-111111111111"})
    refused = _call(tool, {"title": "x", "blocks": BLOCKS, "view_id": "x"}, _ctx(firm, **over))
    assert "error" in refused


def test_an_unattended_workspace_run_cannot_draw(monkeypatch):
    from robothor.rooms import run_context

    monkeypatch.setattr(run_context, "current_room_run", lambda: SimpleNamespace(unattended=True))
    firm = SimpleNamespace(tenant="acme", people={"member": "11111111-1111-4111-8111-111111111111"})
    assert "error" in _call("view_show", {"title": "x", "blocks": BLOCKS}, _ctx(firm))


# ─── show, change, keep ──────────────────────────────────────────────────


@pytest.mark.integration
def test_show_then_change_then_save(ours):
    ctx = _ctx(ours)
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    assert shown["shown"] is True and shown["rev"] == 1
    assert _call("view_list", {}, ctx) == {"views": []}

    changed = _call(
        "view_update",
        {
            "view_id": shown["view_id"],
            "expected_rev": 1,
            "blocks": [{"id": "b1", "props": {"columns": ["title", "due_at"]}}],
        },
        ctx,
    )
    assert (changed["view_id"], changed["rev"]) == (shown["view_id"], 2)
    assert changed["blocks"][0]["source"]["params"]["search"] == "North"

    kept = _call("view_save", {"view_id": shown["view_id"], "title": "Kept"}, ctx)
    assert (kept["saved"], kept["visibility"]) == (True, "private")
    assert [v["title"] for v in _call("view_list", {}, ctx)["views"]] == ["Kept"]


@pytest.mark.integration
def test_a_draft_says_that_it_is_not_saved_and_what_saves_it(ours):
    ctx = _ctx(ours)
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    renamed = _call(
        "view_update", {"view_id": shown["view_id"], "expected_rev": 1, "title": "Kept"}, ctx
    )
    for result in (shown, renamed):
        assert result["saved"] is False
        assert "not saved" in result["note"] and "view_save" in result["note"]

    kept = _call("view_save", {"view_id": shown["view_id"], "visibility": "shared"}, ctx)
    assert kept["saved"] is True and "note" not in kept
    opened = _call("view_show", {"view_id": shown["view_id"]}, ctx)
    assert opened["saved"] is True and "note" not in opened

    # A viewer has no view_save to be sent to.
    theirs = _call("view_show", {"title": "Open", "blocks": BLOCKS}, _ctx(ours, "viewer"))
    assert theirs["saved"] is False
    assert "not saved" in theirs["note"] and "view_save" not in theirs["note"]


def test_asking_for_the_whole_company_is_the_yes_to_sharing():
    from robothor.engine.tools.schemas import get_engine_schemas

    about = get_engine_schemas()["view_save"]["function"]["description"]
    assert "for the whole company" in about and "is their yes" in about
    assert "confirm before sharing" not in about


@pytest.mark.integration
def test_no_result_carries_a_record(ours):
    ctx = _ctx(ours, "owner")
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    read = _call("view_read", {"view_id": shown["view_id"]}, ctx)
    for record in ("Alice", "North TODO", ours.alice, ours.tasks["TODO"]):
        assert record not in json.dumps([shown, read])


@pytest.mark.integration
def test_changing_a_saved_view_makes_a_draft_and_leaves_it(ours):
    ctx = _ctx(ours)
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    kept = _call("view_save", {"view_id": shown["view_id"]}, ctx)
    draft = _call(
        "view_update",
        {"view_id": kept["view_id"], "expected_rev": kept["rev"], "title": "New"},
        ctx,
    )
    assert draft["view_id"] != kept["view_id"] and draft["state"] == "draft"
    assert _call("view_read", {"view_id": kept["view_id"]}, ctx)["title"] == "Open"
    replaced = _call("view_save", {"view_id": draft["view_id"], "replaces": kept["view_id"]}, ctx)
    assert replaced["view_id"] == kept["view_id"]
    assert [v["title"] for v in _call("view_list", {}, ctx)["views"]] == ["New"]


@pytest.mark.integration
def test_refusals_say_what_to_fix(ours, firms):
    ctx = _ctx(ours)
    bad = [
        {"component": "render_data_table", "source": {"name": "tasks"}, "props": {"columns": ["x"]}}
    ]
    assert "title" in _call("view_show", {"title": "x", "blocks": bad}, ctx)["error"]
    runs = [{"component": "render_data_table", "source": {"name": "runs"}}]
    assert "error" in _call("view_show", {"title": "x", "blocks": runs}, ctx)
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    stale = _call(
        "view_update", {"view_id": shown["view_id"], "expected_rev": 9, "title": "y"}, ctx
    )
    assert stale["current_rev"] == 1
    other = _call("view_read", {"view_id": shown["view_id"]}, _ctx(ours, "owner"))
    assert other["not_found"] is True
    foreign = _call("view_read", {"view_id": shown["view_id"]}, _ctx(firms.theirs, "owner"))
    assert foreign["not_found"] is True
    viewer = _ctx(ours, "viewer")
    mine = _call("view_show", {"title": "Open", "blocks": BLOCKS}, viewer)
    assert "error" in _call("view_save", {"view_id": mine["view_id"]}, viewer)


@pytest.mark.integration
def test_a_view_is_drawn_from_the_words_a_model_uses(ours):
    ctx = _ctx(ours)
    loose = {
        "component": "task_board",
        "source": "tasks",
        "filters": {"status": ["To do", "In progress"]},
        "columns": ["title", "dueDate"],
        "group": "status",
    }
    shown = _call("view_show", {"view_id": "", "title": "Open", "blocks": [loose]}, ctx)
    [block] = shown["blocks"]
    assert block["component"] == "render_task_board"
    assert block["props"] == {"columns": ["title", "due_at"], "split": "status"}
    assert block["source"]["params"]["filters"][0]["value"] == ["TODO", "IN_PROGRESS"]
    change = {"id": "b1", "source": {"params": {"columns": ["title", "assignee"]}}}
    changed = _call(
        "view_update", {"view_id": shown["view_id"], "expected_rev": 1, "blocks": [change]}, ctx
    )
    assert changed["blocks"][0]["props"]["columns"] == ["title", "owner"]
    assert (
        changed["blocks"][0]["source"]["params"]["filters"] == block["source"]["params"]["filters"]
    )


@pytest.mark.integration
def test_a_change_without_a_rev_is_not_told_the_view_changed(ours):
    ctx = _ctx(ours)
    shown = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    refused = _call("view_update", {"view_id": shown["view_id"], "title": "New"}, ctx)
    assert "expected_rev" in refused["error"] and "changed" not in refused["error"]
    assert refused["current_rev"] == 1


@pytest.mark.integration
def test_a_filter_kept_from_before_is_said(ours):
    ctx = _ctx(ours)
    todo = {"field": "status", "op": "eq", "value": "TODO"}
    block = {"component": "render_data_table", "source": {"name": "tasks", "filters": [todo]}}
    shown = _call("view_show", {"title": "Open", "blocks": [block]}, ctx)

    def change(rev, filters):
        blocks = [{"id": "b1", "filters": filters}]
        args = {"view_id": shown["view_id"], "expected_rev": rev, "blocks": blocks}
        return _call("view_update", args, ctx)

    urgent = {"field": "priority", "op": "eq", "value": "urgent"}
    changed = change(1, [urgent])
    assert changed["blocks"][0]["source"]["params"]["filters"] == [todo, urgent]
    assert "status" in changed["note"] and "remove" in changed["note"]
    after = change(2, [{"field": "status", "remove": True}, urgent])
    assert "was kept" in changed["note"] and "was kept" not in after["note"]


@pytest.mark.integration
def test_blocks_are_drawn_whatever_view_id_comes_with_them(ours):
    """A made-up id, or one of another view: what was asked for is the blocks."""
    ctx = _ctx(ours)
    first = _call("view_show", {"title": "Open", "blocks": BLOCKS}, ctx)
    for view_id in ("", "open_tasks", first["view_id"]):
        shown = _call("view_show", {"view_id": view_id, "title": "New", "blocks": BLOCKS}, ctx)
        assert (shown["shown"], shown["title"]) == (True, "New")
        assert shown["view_id"] != first["view_id"]
    assert _call("view_show", {"view_id": first["view_id"], "blocks": []}, ctx)["title"] == "Open"


@pytest.mark.integration
def test_a_refusal_says_every_fault_and_shows_one_right_block(ours):
    bad = {
        "component": "render_data_table",
        "source": {
            "name": "people",
            "params": {"filters": [{"field": "shoe size", "op": "eq", "value": 9}], "limit": 0},
        },
        "props": {"columns": ["nope"]},
    }
    refused = _call("view_show", {"title": "x", "blocks": [bad]}, _ctx(ours))
    assert all(word in refused["error"] for word in ("shoe size", "limit", "nope", "job_title"))
    [right] = refused["examples"]
    assert (right["component"], right["source"]["name"]) == ("render_data_table", "people")
    assert _call("view_show", {"title": "x", "blocks": [right]}, _ctx(ours))["shown"] is True


# ─── reaching the screen ─────────────────────────────────────────────────


def _emitted(tool: str, result: Any, error: str | None = None):
    from robothor.engine.view_events import emit_view

    sent: list[dict[str, Any]] = []

    async def on_tool(event: dict[str, Any]) -> None:
        sent.append(event)

    asyncio.run(emit_view(tool, result, error, on_tool))
    return sent


def test_a_shown_view_is_announced_by_id_on_the_persons_own_stream():
    result = {"shown": True, "view_id": "v1", "rev": 2, "title": "Open", "blocks": []}
    event = {"event": "view", "view_id": "v1", "rev": 2, "title": "Open"}
    assert _emitted("view_show", result) == [event]
    assert _emitted("view_update", result) == [event]
    # Kept: the screen needs the new revision, or its next save is refused.
    assert _emitted("view_save", result) == [event]


def test_nothing_else_is_announced():
    result = {"shown": True, "view_id": "v1", "rev": 2, "title": "Open"}
    assert _emitted("view_read", result) == []
    assert _emitted("view_show", result, "failed") == []
    assert _emitted("view_show", {"error": "x"}) == []
    assert _emitted("mcp_tool", result) == []
