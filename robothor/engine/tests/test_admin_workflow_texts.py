"""``/api/admin/workflows/{id}/text``: read, edit and restore, for an owner or admin only."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import pytest

from robothor.engine.tests import test_admin_workflows as bench
from robothor.engine.tests.test_admin_workflows import (
    ALICE,
    AS_ALICE,
    BASE,
    BOB,
    CAROL,
    PARENT,
    _bridge,
    _call,
    _own,
    _row,
)
from robothor.engine.tests.test_offloop_sync_calls import SlowProbe, warm_executor
from robothor.engine.tests.test_workflow_texts import BROKEN_AGENT
from robothor.engine.text_history import TextHistory
from robothor.engine.workflow import WorkflowEngine
from robothor.engine.workflow_texts import WorkflowTexts

accounts, waiting, app = bench.accounts, bench.waiting, bench.app  # its fixtures

REPORT = f"{BASE}/nightly-report/text"
STAMP = "20260101T000000.000000Z"


async def _read(app: Any, path: str = REPORT) -> dict[str, Any]:
    answer = await _call(app, "GET", path)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _change(app: Any, method: str, path: str = REPORT, **body: Any) -> dict[str, Any]:
    body = {**AS_ALICE, "read_stamp": (await _read(app))["read_stamp"], **body}
    answer = await _call(app, method, path, body)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def test_an_edit_its_history_and_the_way_back(app):
    before = await _read(app)
    assert (before["edited"], before["last_change"]) == (False, None)
    assert (await _read(app, f"{REPORT}/history")) == {
        "workflow_id": "nightly-report",
        "history": [],
    }

    edited = before["text"].replace("0 6 * * *", "15 9 * * *")
    saved = await _change(app, "PUT", text=edited)
    assert saved == await _read(app)
    assert (saved["text"], saved["edited"], saved["shipped_text"]) == (edited, True, before["text"])
    assert saved["last_change"]["actor"] == "Alice", "a name, not an account"
    assert (await _row(app, "nightly-report"))["schedule"]["cron"] == "15 9 * * *"
    assert "T09:15:00" in (await _row(app, "nightly-report"))["schedule"]["next_run"]

    newest, first = (await _read(app, f"{REPORT}/history"))["history"]
    assert newest == saved["last_change"]
    assert (first["actor"], first["shipped"], first["in_force"]) == ("", True, False)
    version = await _read(app, f"{REPORT}/history/{newest['stamp']}")
    assert version == {
        **{key: newest[key] for key in ("stamp", "actor", "at", "reason", "shipped")},
        "text": edited,
    }

    restored = await _change(app, "POST", f"{REPORT}/restore", version=first["stamp"])
    assert (restored["text"], restored["edited"]) == (before["text"], False)
    await _change(app, "PUT", text=edited)
    shipped = await _change(app, "DELETE")
    assert (shipped["text"], shipped["edited"]) == (before["text"], False)
    assert (shipped["last_change"]["actor"], shipped["last_change"]["shipped"]) == ("Alice", True)
    assert (await _row(app, "nightly-report"))["schedule"]["cron"] == "0 6 * * *"


async def test_a_text_that_cannot_be_used_is_refused_with_the_line(app):
    before = await _read(app)
    for text, line in (
        (before["text"].replace("steps:", "steps"), 2),
        (before["text"].replace("nightly", "daily"), None),
    ):
        body = {**AS_ALICE, "read_stamp": before["read_stamp"], "text": text}
        answer = await _call(app, "PUT", REPORT, body)
        assert answer.status_code == 422, answer.text
        [said] = answer.json()["detail"]
        assert said["line"] == line
        assert said["msg"]
        assert set(said) == {"msg", "line"}
    assert await _read(app) == before


async def test_a_change_of_a_text_somebody_changed_meanwhile_is_refused(app):
    opened = (await _read(app))["read_stamp"]
    edited = (await _read(app))["text"].replace("0 6 * * *", "15 9 * * *")
    first = await _change(app, "PUT", text=edited)
    late: list[tuple[str, str, dict[str, Any]]] = [
        ("PUT", REPORT, {"text": edited.replace("15 9", "30 9")}),
        ("DELETE", REPORT, {}),
        ("POST", f"{REPORT}/restore", {"version": first["last_change"]["stamp"]}),
    ]
    for method, path, body in late:
        for stamp in (opened, ""):
            answer = await _call(app, method, path, {**AS_ALICE, **body, "read_stamp": stamp})
            assert answer.status_code == 409, answer.text
            assert "read it again" in answer.json()["detail"]
        answer = await _call(app, method, path, {**AS_ALICE, **body})
        assert answer.status_code == 422, "it must say from which"
    assert await _read(app) == first


@pytest.mark.parametrize("mode", ["observe", "enforce"])
async def test_a_broken_manifest_of_an_agent_does_not_take_the_editor_away(app, monkeypatch, mode):
    monkeypatch.setenv("ROBOTHOR_MANIFEST_SCHEMA_MODE", mode)
    (app.engine.config.manifest_dir / "example-agent.yaml").write_text(BROKEN_AGENT)
    ask = "steps:\n- {id: ask, type: agent, agent_id: example-agent, message: go}\n"
    before = (await _read(app))["text"]

    saved = await _change(app, "PUT", text=before.replace("steps:\n", ask))

    [problem] = saved["problems"]
    assert "'example-agent'" in problem
    assert "does not load" in problem
    assert await _read(app) == saved
    version = saved["last_change"]["stamp"]
    assert (await _change(app, "DELETE"))["problems"] == []
    restored = await _change(app, "POST", f"{REPORT}/restore", version=version)
    assert (restored["text"], restored["problems"]) == (saved["text"], [problem])


# ─── The list ────────────────────────────────────────────────────────


async def test_the_list_says_which_workflows_have_an_edit_without_reading_a_file(app, monkeypatch):
    edited = (await _read(app))["text"].replace("0 6 * * *", "15 9 * * *")
    saved = await _change(app, "PUT", text=edited)

    def read(*args: Any) -> Any:
        raise AssertionError("the list is read often")

    monkeypatch.setattr(WorkflowTexts, "_saved", read)
    monkeypatch.setattr(TextHistory, "_kept", read)
    monkeypatch.setattr(TextHistory, "_stamps", read)
    assert (await _row(app, "nightly-report"))["text"] == {
        "edited": {
            "by": ALICE,
            "by_name": "Alice",
            "at": saved["last_change"]["at"],
            "reason": "",
        },
        "newer_shipped": False,
        "error": None,
        "locked": "",
    }
    assert (await _row(app, "order-flow"))["text"] == {
        "edited": None,
        "newer_shipped": False,
        "error": None,
        "locked": "",
    }


async def test_the_list_says_that_an_update_brought_another_text(app):
    text = (await _read(app))["text"]
    await _change(app, "PUT", text=text.replace("0 6 * * *", "15 9 * * *"))
    shipped = app.engine.config.workspace / "docs" / "workflows"
    (shipped / "nightly-report.yaml").write_text(text.replace("0 6 * * *", "0 5 * * *"))
    app.engine.load_workflows(shipped)
    assert (await _row(app, "nightly-report"))["text"]["newer_shipped"] is True
    assert (await _read(app))["newer_shipped"] is True


async def test_a_text_that_no_longer_loads_is_offered_for_an_edit_not_for_a_resume(app):
    text = (await _read(app))["text"]
    await _change(app, "PUT", text=text.replace("0 6 * * *", "15 9 * * *"))
    workspace = app.engine.config.workspace
    (workspace / "brain" / "workflows" / "nightly-report.yaml").write_text(
        text.replace("steps:", "steps")
    )
    app.engine.load_workflows(workspace / "docs" / "workflows")
    row = await _row(app, "nightly-report")
    assert row["text"]["error"] == (await _read(app))["error"]
    assert row["text"]["error"]["line"] == 2
    assert row["text"]["error"]["msg"] in row["paused"]["reason"]
    answer = await _call(app, "POST", f"{BASE}/nightly-report/resume", AS_ALICE)
    assert answer.status_code == 409
    assert "does not load" in answer.json()["detail"]
    await app.engine.edits.note_events("nightly-report")  # one arrived meanwhile

    await _change(app, "PUT", text=text.replace("0 6 * * *", "30 9 * * *"))
    row = await _row(app, "nightly-report")
    assert (row["paused"], row["text"]["error"]) == (None, None)
    assert row["resumed"] is None, "nobody resumed it"


async def test_the_list_of_another_replica_shows_the_edit(app, monkeypatch):
    monkeypatch.setattr("robothor.engine.workflow_texts._ha", lambda: True)
    monkeypatch.setattr("robothor.engine.workflow_edits._ha", lambda: True)
    text = (await _read(app))["text"].replace("0 6 * * *", "15 9 * * *")
    other = WorkflowEngine(app.engine.config, runner=MagicMock())
    other.load_workflows(app.engine.config.workspace / "docs" / "workflows")
    await other.texts.save("nightly-report", text, ALICE)
    row = await _row(app, "nightly-report")
    assert row["text"]["edited"]["by"] == ALICE
    assert row["schedule"]["cron"] == "15 9 * * *"


async def test_a_workflow_the_deployment_sets_says_that_it_cannot_be_changed(app):
    app.engine.texts.shipped.pop("order-flow")  # as one of a pinned release has none
    path = f"{BASE}/order-flow/text"
    document = await _read(app, path)
    assert "deployment" in document["locked"]
    assert (await _row(app, "order-flow"))["text"]["locked"] == document["locked"]
    body = {**AS_ALICE, "read_stamp": document["read_stamp"], "text": "id: order-flow\n"}
    answer = await _call(app, "PUT", path, body)
    assert (answer.status_code, answer.json()["detail"]) == (422, document["locked"])


# ─── Who may ─────────────────────────────────────────────────────────

CHANGES: list[tuple[str, str, dict[str, Any]]] = [
    ("PUT", "text", {"text": "id: nightly-report\n"}),
    ("DELETE", "text", {}),
    ("POST", "text/restore", {"version": STAMP}),
]
READS = ("text", "text/history", f"text/history/{STAMP}")


@pytest.mark.parametrize(("method", "action", "body"), CHANGES)
async def test_a_member_s_edit_sent_straight_to_the_engine(app, method, action, body):
    path = f"{BASE}/nightly-report/{action}"
    body = {**body, "read_stamp": (await _read(app))["read_stamp"]}
    for headers, named in (
        ({}, AS_ALICE),  # nobody signed in
        (_own(BOB, "member"), AS_ALICE),  # their own token, naming the owner
        (_bridge(), {"requested_by": BOB}),  # named by the bridge
        (_bridge(), {}),
    ):
        answer = await _call(app, method, path, {**named, **body}, headers)
        assert answer.status_code in (400, 401, 403), answer.text
    assert not (app.engine.config.workspace / "brain").exists()


@pytest.mark.parametrize("action", READS)
async def test_a_member_does_not_read_a_text(app, action):
    for headers in ({}, _own(BOB, "member")):
        answer = await _call(app, "GET", f"{BASE}/nightly-report/{action}", headers=headers)
        assert answer.status_code in (401, 403)


async def test_an_admin_of_the_parent_tenant_who_switched_in(app):
    text = (await _read(app))["text"].replace("0 6 * * *", "15 9 * * *")
    body = {"requested_by": CAROL, "acting_from": PARENT}
    saved = await _change(app, "PUT", text=text, **body)
    assert saved["last_change"]["actor"] == CAROL, "no account of this tenant's"


# ─── What is not there ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "action", "body"), [*CHANGES, *(("GET", action, None) for action in READS)]
)
async def test_a_workflow_that_is_not_there(app, method, action, body):
    for name in ("another-flow", "..", "../../brain/x", ".history", "a\x00b", "a" * 300):
        path = f"{BASE}/{quote(name, safe='')}/{action}"
        sent = None if body is None else {**AS_ALICE, "read_stamp": "", **body}
        answer = await _call(app, method, path, sent)
        assert answer.status_code in (404, 405, 422), (name, answer.status_code, answer.text)
    assert not (app.engine.config.workspace / "brain").exists()


async def test_a_version_that_is_not_there(app):
    for stamp, status in ((STAMP, 404), ("latest", 422), ("../../x", 404)):
        answer = await _call(app, "GET", f"{REPORT}/history/{quote(stamp, safe='')}")
        assert answer.status_code == status, (stamp, answer.text)


async def test_an_engine_that_runs_no_workflows(app, monkeypatch):
    from fastapi import FastAPI

    from robothor.engine import admin_workflows

    bare = FastAPI()
    admin_workflows.register(bare, workflow_engine=None)
    monkeypatch.setattr(admin_workflows, "_requester", lambda *asked: AsyncMock(role="owner"))
    monkeypatch.setattr(admin_workflows, "request_context", lambda request: None)
    for method, action, body in [*CHANGES, *(("GET", action, None) for action in READS)]:
        path = f"{BASE}/nightly-report/{action}"
        answer = await _call(
            bare, method, path, None if body is None else {**body, "read_stamp": ""}
        )
        assert answer.status_code == 503, answer.text


# ─── The event loop ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "work",
    [
        "robothor.engine.manifest_store.write_atomically",
        "robothor.engine.workflow_texts.parse_workflow",
        "robothor.engine.config.load_agent_config",
        "robothor.engine.workflow_control.named",
    ],
)
async def test_the_work_on_files_and_names_is_off_the_event_loop(app, monkeypatch, work):
    ask = "steps:\n- {id: ask, type: agent, agent_id: example-agent, message: go}\n"
    text = (await _read(app))["text"].replace("steps:\n", ask)
    await warm_executor()
    module, _, name = work.rpartition(".")
    real = getattr(__import__(module, fromlist=[name]), name)
    probe = SlowProbe(asyncio.get_running_loop(), real)
    monkeypatch.setattr(work, lambda *a, **kw: (probe(*a, **kw), real(*a, **kw))[1])
    saved = await _change(app, "PUT", text=text)
    assert "example-agent" in saved["problems"][0]
    await probe.settle()
    probe.assert_loop_free()
