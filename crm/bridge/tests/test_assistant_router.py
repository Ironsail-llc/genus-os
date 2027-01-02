"""The private Assistant API end to end, as the application role with row-level security.

Two companies; every request is made with a real token through the real
middleware. The engine is a stand-in that says what it was sent.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from robothor.assistant.keys import assistant_session_key  # noqa: E402
from robothor.engine import chat_store  # noqa: E402
from robothor.views.tests.conftest import firms  # noqa: E402, F401 - pytest fixture
from tests.rls_app_role import app_role  # noqa: E402, F401 - pytest fixture

pytestmark = pytest.mark.integration

API = "/api/assistant"
WORD = "the-word-only-alice-knows"


@pytest.fixture
def audits(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "routers.assistant.audited",
        lambda _r, event, **details: rows.append({"event": event, **details}),
    )
    return rows


@pytest.fixture
def engine(monkeypatch) -> list[httpx.Request]:
    """Every request the engine was sent; it streams two events back."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "/changes/" in request.url.path:
            return httpx.Response(200, json={"kind": "changes", "status": "cancelled"})
        if request.url.path.endswith("/stop"):
            return httpx.Response(200, json={"stopped": True})
        if b"busy" in request.content:
            detail = {"error": "busy", "message": "Still answering.", "field": None}
            return httpx.Response(409, json={"detail": detail})
        if b"down" in request.content:
            raise httpx.ConnectError("refused")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=b'event: turn\ndata: {}\n\nevent: done\ndata: {"text": "hi"}\n\n',
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr("routers._engine_client._shared_client", lambda: client)
    return seen


@pytest.fixture
def as_role(firms, app_role, _controls_auth_key, audits, engine):  # noqa: F811
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    def client(role: str, firm: Any = None) -> Any:
        firm = firm or firms.ours
        made = TestClient(app)
        token = tokens.issue_access_token(firm.people[role], firm.tenant, role)
        made.headers.update({"Authorization": f"Bearer {token}"})
        return made

    return client


@pytest.fixture
def mine(as_role, firms) -> dict[str, str]:  # noqa: F811
    """A member's chat with words in it, a project and a prompt."""
    from robothor.db.connection import tenant_scope

    me = as_role("member")
    project = me.post(f"{API}/projects", json={"name": "Move"}).json()
    chat = me.post(f"{API}/chats", json={"projectId": project["id"]}).json()
    prompt = me.post(f"{API}/prompts", json={"title": "Weekly", "body": "Sum up"}).json()
    file = added(me, "plan.txt", WORD.encode()).json()
    with tenant_scope(firms.ours.tenant):
        chat_store.save_message(
            assistant_session_key(chat["id"]), "user", WORD, tenant_id=firms.ours.tenant
        )
    return {
        "chat": chat["id"],
        "project": project["id"],
        "prompt": prompt["id"],
        "file": file["id"],
        "change": str(uuid.uuid4()),
    }


def added(client: Any, name: str, data: bytes, **fields: str) -> httpx.Response:
    return client.post(f"{API}/files", files={"file": (name, data, "text/plain")}, data=fields)


def job(**over: Any) -> dict[str, Any]:
    return {"handoffId": str(uuid.uuid4()), "agentId": "shipping", "text": "Chase it", **over}


def routes(ids: dict[str, str]) -> list[tuple[str, str, dict[str, Any] | None]]:
    """Every route that names something by its id."""
    chat, project, prompt, file = (
        f"{API}/chats/{ids['chat']}",
        f"{API}/projects/{ids['project']}",
        f"{API}/prompts/{ids['prompt']}",
        f"{API}/files/{ids['file']}",
    )
    return [
        ("GET", file, None),
        ("GET", f"{file}?download=1", None),
        ("GET", f"{API}/files?projectId={ids['project']}", None),
        ("GET", f"{API}/files?chatId={ids['chat']}", None),
        ("DELETE", file, None),
        ("GET", chat, None),
        ("PATCH", chat, {"title": "Mine now"}),
        ("GET", f"{chat}/messages", None),
        ("POST", f"{chat}/messages", {"content": "hi"}),
        ("GET", f"{chat}/stream", None),
        ("POST", f"{chat}/stop", None),
        ("POST", f"{chat}/handoff", job(fileIds=[ids["file"]])),
        ("POST", f"{chat}/changes/{ids['change']}", {"decision": "cancel"}),
        ("DELETE", chat, None),
        ("GET", project, None),
        ("PATCH", project, {"name": "Mine now"}),
        ("DELETE", project, None),
        ("PATCH", prompt, {"title": "Mine now"}),
        ("DELETE", prompt, None),
        ("POST", f"{API}/chats", {"projectId": ids["project"]}),
    ]


def test_every_route_with_an_id_is_listed_here(mine) -> None:
    import re

    from bridge_service import app

    named = {
        (method.upper(), re.sub(r"\{\w+\}", "ID", path))
        for path, item in app.openapi()["paths"].items()
        if path.startswith(API) and "{" in path
        for method in item
    }
    ids = "|".join(mine.values())
    assert named == {
        (method, re.sub(ids, "ID", path))
        for method, path, _ in routes(mine)
        if "-" in path and "?" not in path
    }


@pytest.mark.parametrize("who", ["admin", "owner", "user", "another company's owner"])
def test_nobody_else_can_tell_it_is_there(as_role, firms, engine, mine, who) -> None:  # noqa: F811
    other = as_role("owner", firms.theirs) if "company" in who else as_role(who)
    missing = {name: str(uuid.uuid4()) for name in mine}
    for (method, path, body), (_, nowhere, nobody) in zip(
        routes(mine), routes(missing), strict=True
    ):
        found = other.request(method, path, json=body)
        never = other.request(method, nowhere, json=nobody)
        assert found.status_code == 404, (method, path)
        assert (found.status_code, found.content) == (never.status_code, never.content), path
        assert found.json()["detail"]["error"] == "not_found"
    assert engine == [], "the engine is not even asked"
    assert other.get(f"{API}/chats").json() == {"chats": [], "hasMore": False}
    assert other.get(f"{API}/projects").json() == {"projects": []}
    assert other.get(f"{API}/prompts").json() == {"prompts": []}
    assert other.get(f"{API}/search", params={"q": WORD}).json() == {"results": []}
    assert as_role("member").get(f"{API}/chats/{mine['chat']}").status_code == 200


def test_a_viewer_may_not_write_and_sees_nothing_of_others(as_role, mine) -> None:
    viewer = as_role("viewer")
    for method, path, body in routes(mine):
        assert viewer.request(method, path, json=body).status_code == (
            404 if method == "GET" else 403
        ), (method, path)
    assert viewer.get(f"{API}/chats").json()["chats"] == []


def test_a_service_finds_nothing_whatever_it_may_do(firms, as_role, mine, monkeypatch) -> None:  # noqa: F811
    """An agent's token, with every scope and an open capability manifest."""
    from robothor.auth import tokens

    monkeypatch.setattr("middleware.check_endpoint_access", lambda *a, **k: True)
    token = tokens.issue_service_token(
        "email-classifier",
        firms.ours.tenant,
        agent_id="email-classifier",  # one the middleware knows, so the route itself answers
        scopes=("bridge:read", "bridge:write"),
    )
    agent = as_role("member")
    agent.headers["Authorization"] = f"Bearer {token}"
    for method, path, body in [*routes(mine), ("GET", f"{API}/chats", None)]:
        refused = agent.request(method, path, json=body)
        assert refused.status_code == 404, (method, path)
        assert refused.json()["detail"]["error"] == "not_found"


def test_nobody_signed_in_is_401(mine) -> None:
    from bridge_service import app
    from fastapi.testclient import TestClient

    for method, path, body in routes(mine):
        assert TestClient(app).request(method, path, json=body).status_code == 401, path


def test_a_persons_own_chats(as_role, mine) -> None:
    me = as_role("member")
    chat = f"{API}/chats/{mine['chat']}"
    first = me.get(chat).json()
    assert first["title"] == WORD and first["projectId"] == mine["project"]
    assert set(first) == {
        "id", "title", "projectId", "archived", "lastMessageAt", "createdAt", "updatedAt",
    }  # fmt: skip
    page = me.get(f"{chat}/messages").json()
    assert [(m["role"], m["content"]) for m in page["messages"]] == [("user", WORD)]
    assert page["hasMore"] is False
    assert me.get(f"{chat}/messages", params={"before": page["messages"][0]["id"]}).json() == {
        "messages": [],
        "hasMore": False,
    }
    (hit,) = me.get(f"{API}/search", params={"q": "only-alice"}).json()["results"]
    assert hit["chat"]["id"] == mine["chat"] and "only-alice" in hit["snippet"]

    assert me.patch(chat, json={"title": "Mine", "archived": True}).json()["archived"] is True
    assert me.get(f"{API}/chats").json()["chats"] == []
    assert len(me.get(f"{API}/chats", params={"archived": True}).json()["chats"]) == 1
    project = {"projectId": mine["project"], "archived": True}
    assert len(me.get(f"{API}/chats", params=project).json()["chats"]) == 1

    assert me.delete(chat).status_code == 204
    assert me.get(chat).status_code == 404
    assert me.get(f"{API}/search", params={"q": "only-alice"}).json() == {"results": []}


def test_an_instance_may_have_a_line_under_the_message_box(as_role, monkeypatch) -> None:
    from robothor.settings import reset_settings

    monkeypatch.setenv("GENUS_ASSISTANT_NOTE", "  Check what it says.\n Ask Bob if unsure. ")
    reset_settings()
    try:
        me = as_role("member")
        said = me.get(f"{API}/preferences").json()
        assert said["note"] == "Check what it says. Ask Bob if unsure."
        assert me.patch(f"{API}/preferences", json={"confirmChanges": True}).json() == said
        assert me.patch(f"{API}/preferences", json={"note": "Mine"}).status_code == 422
    finally:
        monkeypatch.undo()
        reset_settings()


def test_projects_prompts_and_preferences(as_role, mine) -> None:
    me = as_role("member")
    project = f"{API}/projects/{mine['project']}"
    changed = me.patch(project, json={"instructions": "The budget is 900"}).json()
    assert (changed["name"], changed["instructions"]) == ("Move", "The budget is 900")
    assert me.get(project).json() == changed
    assert me.get(f"{API}/projects").json() == {"projects": [changed]}
    assert me.delete(project).status_code == 204
    assert me.get(f"{API}/chats/{mine['chat']}").json()["projectId"] is None

    prompt = me.patch(f"{API}/prompts/{mine['prompt']}", json={"body": "Be brief"}).json()
    assert (prompt["title"], prompt["body"]) == ("Weekly", "Be brief")
    assert me.get(f"{API}/prompts").json() == {"prompts": [prompt]}
    assert me.delete(f"{API}/prompts/{mine['prompt']}").status_code == 204

    preferences = f"{API}/preferences"
    assert me.get(preferences).json() == {"instructions": "", "confirmChanges": True, "note": ""}
    said = me.patch(preferences, json={"instructions": "In French", "confirmChanges": False})
    assert said.json() == {"instructions": "In French", "confirmChanges": False, "note": ""}
    assert as_role("owner").get(preferences).json()["instructions"] == ""


def test_a_message_and_its_answer_go_through_as_the_person(as_role, engine, mine) -> None:
    me = as_role("member")
    chat = f"{API}/chats/{mine['chat']}"
    answer = me.post(f"{chat}/messages", json={"content": "Plan my week"})
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/event-stream")
    assert answer.text.startswith("event: turn\n") and answer.text.endswith("\n\n")
    (sent,) = engine
    assert sent.url.path == f"/chat/assistant/{mine['chat']}/messages"
    assert sent.headers["authorization"] == me.headers["authorization"], "never the bridge's own"
    assert b"Plan my week" in sent.content
    assert "event: done" in me.get(f"{chat}/stream").text
    assert me.post(f"{chat}/stop").json() == {"stopped": True}


def test_a_decision_goes_through_as_the_person(as_role, engine, mine) -> None:
    me = as_role("member")
    path = f"{API}/chats/{mine['chat']}/changes/{mine['change']}"
    body = {"decision": "approve", "itemIds": [str(uuid.uuid4())]}
    assert me.post(path, json=body).json()["kind"] == "changes"
    (sent,) = engine
    assert sent.url.path == f"/chat/assistant/{mine['chat']}/changes/{mine['change']}"
    assert sent.headers["authorization"] == me.headers["authorization"]
    assert json.loads(sent.content) == body
    assert me.post(path.replace(mine["change"], "nope"), json=body).status_code == 404


def test_what_was_done_under_a_persons_name_is_read_by_them_alone(as_role, firms, mine) -> None:  # noqa: F811
    from robothor.assistant import actions
    from robothor.connections.service import Account

    member = firms.ours.people["member"]
    asked = actions.Asked(firms.ours.tenant, member, mine["chat"], "a-run")
    account = Account("alice@example.com", None)
    looked = actions.begin(asked, "notes", "Notes", account, "list_notes", "", {}, reads=True)
    actions.finish(firms.ours.tenant, looked, "done", "")
    (deed,) = as_role("member").get(f"{API}/activity").json()["activity"]
    assert set(deed) == {"id", "at", "text"} and deed["text"] == "Looked something up in Notes"
    for role in ("owner", "admin", "user", "viewer"):
        assert as_role(role).get(f"{API}/activity").json() == {"activity": []}
    assert as_role("owner", firms.theirs).get(f"{API}/activity").json() == {"activity": []}


def test_what_the_engine_refuses_is_refused_the_same(as_role, mine) -> None:
    me = as_role("member")
    path = f"{API}/chats/{mine['chat']}/messages"
    busy = me.post(path, json={"content": "busy"})
    assert (busy.status_code, busy.json()["detail"]["error"]) == (409, "busy")
    down = me.post(path, json={"content": "down"})
    assert (down.status_code, down.json()["detail"]["error"]) == (502, "engine_unavailable")


def test_deleting_a_chat_stops_its_answer_first(as_role, engine, mine) -> None:
    assert as_role("member").delete(f"{API}/chats/{mine['chat']}").status_code == 204
    assert [r.url.path for r in engine] == [f"/chat/assistant/{mine['chat']}/stop"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "chats", {"title": 3}),
        ("POST", "chats", {"user_id": str(uuid.uuid4())}),
        ("POST", "projects", {"name": " "}),
        ("POST", "prompts", {"title": "x"}),
        ("PATCH", "preferences", {"confirmChanges": "yes"}),
        ("GET", "search?q=", None),
        ("GET", "chats?limit=many", None),
    ],
)
def test_what_is_not_in_the_contract_is_422_in_the_one_shape(as_role, method, path, body) -> None:
    refused = as_role("member").request(method, f"{API}/{path}", json=body)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["error"] == "invalid_request"
    assert refused.json()["detail"]["message"]


def test_the_audit_log_has_ids_and_no_words(as_role, audits, mine) -> None:
    me = as_role("member")
    me.patch(f"{API}/chats/{mine['chat']}", json={"title": WORD})
    me.patch(f"{API}/preferences", json={"instructions": WORD})
    me.get(f"{API}/search", params={"q": WORD})
    me.delete(f"{API}/chats/{mine['chat']}")
    assert mine["chat"] in str(audits)
    assert {"assistant.chat.update", "assistant.chat.delete"} <= {a["event"] for a in audits}
    assert WORD not in str(audits)


def test_an_admin_reads_that_a_private_run_happened_and_no_more(
    as_role,
    firms,  # noqa: F811
    mine,
    db_conn,
) -> None:
    run = str(uuid.uuid4())
    key = assistant_session_key(mine["chat"])
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, trigger_detail, "
            "status, task_text, output_text, error_message) "
            "VALUES (%s, %s, 'assistant', 'webchat', %s, 'failed', %s, %s, %s)",
            (run, firms.ours.tenant, f"webchat:{key}", WORD, WORD, WORD),
        )
        cur.execute(
            "INSERT INTO agent_run_steps (id, run_id, step_number, step_type, tool_name, "
            "tool_input, tool_output) VALUES (%s, %s, 1, 'tool_call', 'search_records', %s, %s)",
            (str(uuid.uuid4()), run, f'{{"q": "{WORD}"}}', f'{{"found": "{WORD}"}}'),
        )
    for role in ("admin", "owner"):
        listed = as_role(role).get("/api/runs", params={"agent": "assistant"})
        detail = as_role(role).get(f"/api/runs/{run}")
        assert listed.status_code == detail.status_code == 200
        assert WORD not in listed.text + detail.text
        assert "search_records" in detail.text
        assert detail.json()["run"]["private"] is True
    assert as_role("member").get(f"/api/runs/{run}").status_code == 403


def test_the_access_log_does_not_say_what_was_searched_for(caplog) -> None:
    import copy
    import logging
    import logging.config

    import routers.assistant  # noqa: F401 - what installs it
    from uvicorn.config import LOGGING_CONFIG

    logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))  # as uvicorn.run does, after import
    log = logging.getLogger("uvicorn.access")
    log.addHandler(caplog.handler)
    line = '%s - "%s %s HTTP/%s" %d'
    try:
        log.info(line, "1.2.3.4", "GET", f"{API}/search?q={WORD}", "1.1", 200)
        log.info(line, "1.2.3.4", "GET", "/api/runs?status=failed", "1.1", 200)
    finally:
        log.removeHandler(caplog.handler)
    assert WORD not in caplog.text
    assert f"{API}/search" in caplog.text and "/api/runs?status=failed" in caplog.text


def test_a_file_is_added_listed_opened_saved_and_deleted(as_role, mine, audits) -> None:
    me = as_role("member")
    data = bytes(range(256)) * 9000  # more than one read, and no text
    made = added(me, "Plan \u00e9t\u00e9.bin", data, projectId=mine["project"])
    assert made.status_code == 201, made.text
    file = made.json()
    assert (file["name"], file["size"], file["type"]) == (
        "Plan \u00e9t\u00e9.bin",
        len(data),
        "text/plain",
    )
    assert (file["state"], file["projectId"]) == ("failed", mine["project"])
    listed = me.get(f"{API}/files", params={"projectId": mine["project"]})
    assert listed.json() == {"files": [{**file, "preview": None}]}
    path = f"{API}/files/{file['id']}"
    assert me.get(path).json() == file
    saved = me.get(path, params={"download": "1"})
    assert saved.content == data
    assert saved.headers["content-disposition"] == (
        "attachment; filename*=utf-8''Plan%20%C3%A9t%C3%A9.bin"
    )
    assert saved.headers["content-type"] == "application/octet-stream"
    assert saved.headers["x-content-type-options"] == "nosniff"
    assert saved.headers["cache-control"] == "no-store"
    assert me.delete(path).status_code == 204
    assert me.get(path).status_code == 404
    events = [a for a in audits if a["event"].startswith("assistant.file")]
    assert [(a["event"], a["action"]) for a in events][-2:] == [
        ("assistant.file.add", file["id"]),
        ("assistant.file.delete", file["id"]),
    ]
    assert "Plan" not in str(audits)


def test_a_file_shows_how_it_starts(as_role, mine) -> None:
    file = as_role("member").get(f"{API}/files/{mine['file']}").json()
    assert file["preview"] == {
        "kind": "text", "format": "text", "text": WORD, "more": False,
    }  # fmt: skip


def test_the_files_being_kept_at_once_fit_the_memory_of_the_bridge() -> None:
    """A container out of memory is killed whole, with everybody's requests in it."""
    import yaml
    from routers import assistant

    from robothor.assistant import files
    from robothor.engine.documents import isolated

    chart = Path(__file__).resolve().parents[3] / "helm/genus-os/values.yaml"
    allowed = yaml.safe_load(chart.read_text())["bridge"]["resources"]["limits"]["memory"]
    assert allowed == "2Gi"
    itself = 400 * 1024 * 1024
    # While a file is read there are four copies of it here, and the reader.
    one = 4 * files.MAX_FILE_BYTES + isolated.MAX_MEMORY_BYTES
    assert itself + assistant.KEPT_AT_ONCE * one <= 2 * 1024**3
    # A library that starts a thread a processor takes address space for each.
    assert isolated.child_env()["OPENBLAS_NUM_THREADS"] == "1"


def test_a_file_that_is_too_large_or_not_a_file_is_refused(as_role, monkeypatch) -> None:
    from robothor.assistant import files

    monkeypatch.setattr(files, "MAX_FILE_BYTES", 2 * 1024 * 1024)
    me = as_role("member")
    for size in (2 * 1024 * 1024 + 1, 9 * 1024 * 1024):  # just over, and far over
        refused = added(me, "big.txt", b"x" * size)
        assert refused.status_code == 413
        assert refused.json()["detail"] == {
            "error": "too_large", "message": "A file can be 2 MB at most.", "field": None,
        }  # fmt: skip
    for answer in (
        me.post(f"{API}/files", json={"file": "x"}),
        me.post(f"{API}/files", data={"file": "only words"}),
        me.post(f"{API}/files", files=[("file", ("a", b"1")), ("file", ("b", b"2"))]),
        me.post(f"{API}/files", content=b"x", headers={"Content-Type": "multipart/form-data"}),
        me.get(f"{API}/files"),
        added(me, "empty.txt", b""),
    ):
        assert answer.status_code == 422, answer.text
        assert answer.json()["detail"]["error"] == "invalid_request"


def test_a_message_takes_its_files_along(as_role, engine, mine) -> None:
    import json

    chat = f"{API}/chats/{mine['chat']}/messages"
    body = {"content": "Sum this up", "fileIds": [mine["file"]]}
    assert as_role("member").post(chat, json=body).status_code == 200
    assert json.loads(engine[-1].content) == body


# ─── handing a job to an agent ───────────────────────────────────────────


@pytest.fixture
def fleet(monkeypatch) -> dict[str, Any]:
    """The company's agents as its engine lists them, and the events sent."""
    from types import SimpleNamespace

    seen: dict[str, Any] = {"down": False, "asked": [], "events": [], "bus": "1-0"}
    names = {"shipping": "Shipping agent", "assistant": "Assistant", "books": ""}

    def scan(tenant: str) -> Any:
        seen["asked"].append(tenant)
        manifests = [{"id": i, "name": n} for i, n in names.items()]
        return SimpleNamespace(manifests=manifests, dir_readable=not seen["down"])

    def publish(event_type: str, payload: dict[str, Any], **_: Any) -> str | None:
        seen["events"].append((event_type, payload))
        return seen["bus"]

    monkeypatch.setattr("routers._manifest_backend.engine_scan_from_worker_thread", scan)
    monkeypatch.setattr("robothor.events.bus.publish", publish)
    return seen


def started(fleet: dict[str, Any]) -> list[str]:
    return [p["assigned_to_agent"] for e, p in fleet["events"] if e == "task.assigned"]


def test_the_agents_a_person_may_hand_a_job_to(as_role, fleet, firms) -> None:  # noqa: F811
    listed = as_role("member").get(f"{API}/agents")
    assert listed.json() == {
        "agents": [{"id": "books", "name": "books"}, {"id": "shipping", "name": "Shipping agent"}]
    }
    assert fleet["asked"] == [firms.ours.tenant]
    assert as_role("viewer").get(f"{API}/agents").json() == {"agents": []}
    fleet["down"] = True
    refused = as_role("member").get(f"{API}/agents")
    assert refused.status_code == 502
    assert refused.json()["detail"]["error"] == "agents_unavailable"


def test_a_job_goes_to_the_agent_once_with_the_files_that_were_ticked(
    as_role, fleet, mine, audits
) -> None:
    me = as_role("member")
    chat = f"{API}/chats/{mine['chat']}"
    kept = added(me, "order.csv", b"id", projectId=mine["project"]).json()
    body = job(fileIds=[kept["id"]])
    sent = me.post(f"{chat}/handoff", json=body)
    assert sent.status_code == 201, sent.text
    item = sent.json()
    assert item == {
        "kind": "handoff",
        "id": body["handoffId"],
        "title": "For Shipping agent",
        "agentId": "shipping",
        "text": "Chase it",
        "files": [{"id": kept["id"], "name": "order.csv"}],
        "status": "sent",
        "taskId": item["taskId"],
    }
    assert me.post(f"{chat}/handoff", json=body).json() == item
    assert started(fleet) == ["shipping"]
    assert me.get(f"{chat}/messages").json()["messages"][-1]["items"] == [item]
    rows = [a for a in audits if a["event"] == "assistant.chat.handoff"]
    assert rows and item["taskId"] in str(rows[0]) and "Chase" not in str(rows)
    assert "order.csv" not in str(rows)


@pytest.mark.parametrize("agent", ["assistant", "nobody", "", "../books"])
def test_an_agent_the_person_may_not_use_is_refused(as_role, fleet, mine, agent) -> None:
    refused = as_role("member").post(f"{API}/chats/{mine['chat']}/handoff", json=job(agentId=agent))
    assert refused.status_code == 403
    assert refused.json()["detail"]["error"] == "forbidden"
    assert fleet["events"] == []


@pytest.mark.parametrize("whose", ["not in this chat", "gone"])
def test_a_job_with_a_file_that_is_not_there_is_not_sent(as_role, fleet, mine, whose) -> None:
    me = as_role("member")
    if whose == "gone":
        me.delete(f"{API}/files/{mine['file']}")
    refused = me.post(f"{API}/chats/{mine['chat']}/handoff", json=job(fileIds=[mine["file"]]))
    assert refused.status_code == 404
    assert fleet["events"] == []


def test_a_job_that_cannot_go_says_so(as_role, fleet, mine) -> None:
    me, path = as_role("member"), f"{API}/chats/{mine['chat']}/handoff"
    for body in (job(text=" "), job(handoffId="mine"), {"agentId": "shipping", "text": "x"}):
        assert me.post(path, json=body).status_code == 422
    fleet["bus"] = None
    body = job()
    refused = me.post(path, json=body)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (503, "unavailable")
    fleet["bus"] = "1-0"
    assert me.post(path, json=body).status_code == 201
    fleet["down"] = True
    assert me.post(path, json=job()).status_code == 502


def test_an_upload_never_touches_the_disk(as_role, mine, monkeypatch) -> None:
    import tempfile

    def spilled(_self: Any) -> None:
        raise AssertionError("written to a temporary file")

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", spilled)
    assert added(as_role("member"), "big.txt", b"x" * (3 * 1024 * 1024)).status_code == 201


async def test_two_uploads_are_kept_at_a_time(as_role, monkeypatch) -> None:
    """Keeping one takes ten times its size in memory."""
    import asyncio
    import threading
    import time

    from bridge_service import app

    from robothor.assistant import files

    now, most, lock = 0, 0, threading.Lock()

    def slowly(_person: Any, **_kept: Any) -> dict[str, Any]:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.2)
        with lock:
            now -= 1
        return {"id": "x"}

    monkeypatch.setattr(files, "add_file", slowly)
    headers = {"Authorization": as_role("member").headers["Authorization"]}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", headers=headers) as me:
        sent = [me.post(f"{API}/files", files={"file": ("a.txt", b"1")}) for _ in range(5)]
        assert [r.status_code for r in await asyncio.gather(*sent)] == [201] * 5
    assert most == 2
