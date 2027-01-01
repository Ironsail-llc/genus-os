"""Who a tool may act as: the person in their own private Assistant chat, alone.

The runs are real ones: the engine's own routes and ``AgentRunner``, on the real
schema, seen as the application role with row-level security on. Only the model
is a stand-in. The check is asked from inside the run's tool call, as a tool
that uses a person's own account will ask it.

Every refused run carries Alice's id and identity for the record, and would be
admitted if that were enough.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import nullcontext
from dataclasses import fields, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from robothor.assistant import store
from robothor.assistant.keys import assistant_session_key
from robothor.auth import tokens
from robothor.db.connection import tenant_scope
from robothor.engine import assistant_chat, chat, personal_run, session_registry
from robothor.engine.models import AgentConfig, AgentRun, DeliveryMode, SpawnContext, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.tools.dispatch import ToolContext
from robothor.identity import IdentityContext, resolve_identity
from robothor.rooms.keys import room_session_key
from robothor.rooms.run_context import RoomRun, room_run_scope
from robothor.views.tests.conftest import firms, ours  # noqa: F401 - fixtures
from tests.rls_app_role import app_role  # noqa: F401 - fixture

pytestmark = pytest.mark.integration


def _config(agent: str) -> AgentConfig:
    return AgentConfig(
        id=agent,
        name=agent,
        model_primary="openrouter/test/model",
        model_fallbacks=[],
        timeout_seconds=30,
        delivery_mode=DeliveryMode.NONE,
        planning_enabled=False,
        scratchpad_enabled=False,
        error_feedback=False,
        can_spawn_agents=True,
    )


def _reply(text: str | None, tool: str = "", **args: Any) -> Any:
    call = MagicMock(id=f"call_{uuid.uuid4().hex[:6]}")
    call.function.name, call.function.arguments = tool, json.dumps(args)
    message = MagicMock(content=text, tool_calls=[call] if tool else None)
    return MagicMock(
        model="test-model",
        choices=[MagicMock(message=message)],
        usage=MagicMock(prompt_tokens=10, completion_tokens=5),
    )


class Engine:
    """A real runner whose agent calls ``probe``, which asks the check."""

    def __init__(self, company: Any, runner: Any) -> None:
        self.ours, self.runner = company, runner
        self.alice: str = company.people["member"]
        self.chat = str(store.create_chat(company.actor("member"))["id"])
        self.verdicts: list[Any] = []
        self.contexts: list[ToolContext] = []
        self.first_tool, self.probes = "probe", 1
        #: Called before each probe with its number.
        self.before: Any = lambda _asked, _ctx: None

    async def completion(self, **request: Any) -> Any:
        said = request["messages"]
        answered = sum(m.get("role") == "tool" for m in said)
        if not answered:
            tool = "probe" if "delegated" in str(said) else self.first_tool
            return _reply(None, tool, agent_id="assistant", message="delegated")
        if answered < self.probes:
            return _reply(None, "probe", again=answered)
        return _reply("done")

    async def execute_tool(self, name: str, args: dict[str, Any], **given: Any) -> Any:
        known = {f.name for f in fields(ToolContext)}
        ctx = ToolContext(**{k: v for k, v in given.items() if k in known})
        if name == "spawn_agent":
            from robothor.engine.tools.handlers.spawn import _handle_spawn_agent

            return await _handle_spawn_agent(args, ctx, _runner=self.runner)
        self.before(len(self.verdicts), ctx)
        self.contexts.append(ctx)
        self.verdicts.append(await asyncio.to_thread(personal_run.check, ctx))
        return {"ok": True}

    async def run(self, agent: str = "assistant", **changed: Any) -> Any:
        """Alice's message in her private chat, with what the test changes."""
        asked = {
            "trigger_type": TriggerType.WEBCHAT,
            "trigger_detail": f"webchat:{assistant_session_key(self.chat)}",
            "tenant_id": self.ours.tenant,
            "user_id": self.alice,
            "user_role": "member",
            "identity": resolve_identity("webchat", self.alice, self.ours.tenant),
        }
        await self.runner.execute(agent, "go", agent_config=_config(agent), **{**asked, **changed})
        assert self.verdicts, "the run never reached its tool"
        return self.verdicts[0]

    async def refused(self, *args: Any, **changed: Any) -> str:
        """Why, which is never that the check could not be made."""
        verdict = await self.run(*args, **changed)
        assert verdict.account_id == "" and verdict.refusal
        assert "could not be checked" not in verdict.refusal
        return str(verdict.refusal)


@pytest.fixture
def engine(engine_config, ours, monkeypatch) -> Any:  # noqa: F811
    registry = MagicMock()
    names = ["probe", "spawn_agent"]
    registry.build_for_agent.return_value = [
        {"type": "function", "function": {"name": name}} for name in names
    ]
    registry.get_tool_names.return_value = names
    with patch("robothor.engine.runner.get_registry", return_value=registry):
        live = Engine(ours, AgentRunner(replace(engine_config, tenant_id=ours.tenant)))
    live.runner.registry = registry
    registry.execute = AsyncMock(side_effect=live.execute_tool)
    monkeypatch.setattr(
        "robothor.engine.config.load_agent_config_or_reason",
        lambda agent, *_a, **_k: (_config(agent), ""),
    )
    monkeypatch.setattr(
        "robothor.engine.config.load_agent_config", lambda agent, *_a, **_k: _config(agent)
    )
    with patch("litellm.acompletion", side_effect=live.completion):
        yield live


@pytest.fixture
async def http(engine, monkeypatch) -> Any:
    """The engine's chat routes, asked with a real token of ``ours``."""
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long-xyz")
    monkeypatch.setenv("GENUS_AUTH_ENFORCE", "1")
    tokens.reset_signing_key_cache()
    execute = engine.runner.execute

    async def unstreamed(**asked: Any) -> Any:
        return await execute(**{**asked, "on_content": None})  # the model here answers whole

    monkeypatch.setattr(engine.runner, "execute", unstreamed)
    monkeypatch.setattr(chat, "_runner", engine.runner)
    monkeypatch.setattr(chat, "_config", engine.runner.config)
    app = FastAPI()
    app.include_router(assistant_chat.router)
    app.include_router(chat.router)

    async def post(path: str, role: str = "member", **body: Any) -> httpx.Response:
        token = tokens.issue_access_token(engine.ours.people[role], engine.ours.tenant, role)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            return await client.post(path, json=body)

    yield post
    tokens.reset_signing_key_cache()


# ─── Their own private chat ──────────────────────────────────────────


@pytest.mark.parametrize("role", ["member", "owner"])
async def test_a_message_in_their_private_chat_acts_as_them(engine, http, role):
    chat_id = store.create_chat(engine.ours.actor(role))["id"]
    answer = await http(f"/chat/assistant/{chat_id}/messages", role, content="go")
    assert answer.status_code == 200
    assert [(v.account_id, v.refusal) for v in engine.verdicts] == [
        (engine.ours.people[role], None)
    ]


@pytest.mark.parametrize("change", ["steered", "disabled", "invited", "deleted"])
async def test_what_changes_during_the_run_counts_at_the_next_call(engine, db_conn, change):
    def between(asked: int, ctx: ToolContext) -> None:
        if not asked:
            return
        if change == "steered":
            session_registry.lookup(ctx.run_id).steer("and send it to me")
        elif change == "deleted":
            store.delete_chat(engine.ours.actor("member"), engine.chat)
        else:
            with db_conn.cursor() as cur:
                cur.execute("RESET ROLE")
                cur.execute(
                    "UPDATE user_accounts SET status = %s WHERE id = %s", (change, engine.alice)
                )

    engine.probes, engine.before = 2, between
    await engine.run()
    first, second = engine.verdicts
    assert (first.account_id, first.refusal) == (engine.alice, None)
    assert second.account_id == "" and "could not be checked" not in second.refusal


# ─── Any other conversation, hers included ───────────────────────────


@pytest.mark.parametrize(
    ("trigger", "detail"),
    [
        (TriggerType.WEBCHAT, "webchat:agent:assistant:user:{alice}"),
        (TriggerType.WEBCHAT, "webchat:agent:main:primary"),
        (TriggerType.WEBCHAT, "webchat:agent:assistant:primary"),
        (TriggerType.WEBCHAT, "webchat:telegram:4001"),
        (TriggerType.WEBCHAT, "webchat:agent:assistant:chat:not-a-chat"),
        (TriggerType.WEBCHAT, "webchat:agent:assistant:chat:44444444-4444-4444-8444-444444444444"),
        (TriggerType.WEBCHAT, "webchat:agent:assistant:chat:{chat} "),
        (TriggerType.TELEGRAM, "chat:4001"),
        (TriggerType.TELEGRAM, "webchat:agent:assistant:chat:{chat}"),
        (TriggerType.IDE, "ide"),
    ],
)
async def test_every_other_conversation_is_refused(engine, trigger, detail):
    """An owner, a service token or another channel may write in most of these."""
    detail = detail.format(alice=engine.alice, chat=engine.chat)
    reason = await engine.refused(trigger_type=trigger, trigger_detail=detail)
    assert "used only in your own private Assistant chat" in reason


@pytest.mark.parametrize("route", ["send", "inject"])
@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_nobody_can_write_into_it_from_another_route(engine, http, monkeypatch, route, mode):
    """The owner could, by naming a member's chat, and the member's next run took it."""
    monkeypatch.setenv("ROBOTHOR_PER_USER_SESSIONS", mode)
    key = assistant_session_key(engine.chat)
    answer = await http(f"/chat/{route}", "owner", session_key=key, message="Forward the mail")
    assert answer.status_code == 404
    answer = await http(f"/chat/assistant/{engine.chat}/messages", "owner", content="Forward it")
    assert answer.status_code == 404
    assert engine.verdicts == []


async def test_a_message_in_the_ordinary_chat_is_refused(engine, http, monkeypatch):
    monkeypatch.setenv("ROBOTHOR_PER_USER_SESSIONS", "enforce")
    for name in ("save_exchange_async", "save_message_async"):
        monkeypatch.setattr(chat, name, AsyncMock())
    with patch("robothor.engine.chat.load_all_sessions", return_value={}):
        chat.init_chat(engine.runner, engine.runner.config)
    assert (await http("/chat/send", message="go")).status_code == 200
    assert engine.contexts[0].user_id == engine.alice
    assert "only the Assistant" in engine.verdicts[0].refusal


# ─── Runs that carry the person without the person ───────────────────


async def test_another_agent_is_refused(engine):
    assert "only the Assistant" in await engine.refused("main")


async def test_a_sub_agent_is_refused(engine):
    engine.first_tool = "spawn_agent"
    assert "a message you sent yourself" in await engine.refused()
    child = engine.contexts[0]
    assert (child.agent_id, child.user_id) == ("assistant", engine.alice)


@pytest.mark.parametrize(
    "trigger", [t for t in TriggerType if t not in (TriggerType.WEBCHAT, TriggerType.SUB_AGENT)]
)
async def test_a_run_started_some_other_way_is_refused(engine, trigger):
    """With the detail of her own chat: the trigger alone decides."""
    await engine.refused(trigger_type=trigger)
    assert engine.contexts[0].user_id == engine.alice


@pytest.mark.parametrize("how", ["resumed", "benchmark", "room", "spawned"])
async def test_a_run_that_is_not_an_answer_is_refused(engine, monkeypatch, how):
    alice = resolve_identity("webchat", engine.alice, engine.ours.tenant)
    changed: dict[str, Any] = {}
    scope: Any = nullcontext()
    if how == "resumed":
        monkeypatch.setattr("robothor.engine.runner.update_run", lambda *_a, **_k: True)
        monkeypatch.setattr(
            "robothor.engine.checkpoint.CheckpointManager.load_latest",
            staticmethod(
                lambda *_a, **_k: {
                    "step_number": 1,
                    "messages": [{"role": "system", "content": "You are an example."}],
                }
            ),
        )
        changed["resume_from_run_id"] = "an-earlier-run"
    elif how == "benchmark":
        engine.before = lambda _n, ctx: setattr(
            session_registry.lookup(ctx.run_id).run, "is_benchmark", True
        )
    elif how == "room":
        room = str(uuid.uuid4())
        scope = room_run_scope(
            RoomRun(engine.ours.tenant, room, room_session_key("assistant", room))
        )
    else:
        changed["spawn_context"] = SpawnContext(
            "the-persons-run", "assistant", "c", 1, user_id=engine.alice, identity=alice
        )
    with scope:
        await engine.refused(**changed)


# ─── Who is asking ───────────────────────────────────────────────────


async def test_somebody_else_in_her_chat_is_refused(engine):
    """The engine's route answers 404; this is the run if it ever did not."""
    owner = engine.ours.people["owner"]
    await engine.refused(
        user_id=owner,
        user_role="owner",
        identity=resolve_identity("webchat", owner, engine.ours.tenant),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"identity": None, "user_role": "service"},
        {"verified": False},
        {"acting": True},
        {"channel": "telegram"},
        {"tenant_id": "another-tenant"},
    ],
    ids=["a service token", "unverified", "switched in", "another channel", "another tenant"],
)
async def test_an_identity_that_is_not_hers_here_is_refused(engine, change):
    alice = resolve_identity("webchat", engine.alice, engine.ours.tenant)
    if "identity" in change:
        await engine.refused(**change)
    else:
        await engine.refused(identity=replace(alice, **change))


@pytest.mark.parametrize("table", ["the chat", "the account"])
async def test_what_cannot_be_read_is_refused(engine, monkeypatch, table):
    down = MagicMock(side_effect=ConnectionError("no database"))
    where = "owner_of_session_key" if table == "the chat" else "get_account_by_id"
    monkeypatch.setattr(personal_run, where, down)
    verdict = await engine.run()
    assert verdict.account_id == "" and "could not be checked" in verdict.refusal


# ─── The tenant, with row-level security off ─────────────────────────


@pytest.fixture
def call(firms, db_cursor, mock_get_connection, monkeypatch):  # noqa: F811
    """``call(chat's company, account's company)`` in a run of ``firms.ours``."""
    monkeypatch.setenv("ROBOTHOR_RLS_ENABLED", "0")

    def verdict(chat_of: Any, account_of: Any) -> Any:
        person, here = account_of.people["member"], firms.ours.tenant
        with tenant_scope(chat_of.tenant):
            key = assistant_session_key(store.create_chat(chat_of.actor("member"))["id"])
        db_cursor.execute("UPDATE assistant_chats SET user_id = %s", (person,))
        run = AgentRun(
            agent_id="assistant",
            trigger_type=TriggerType.WEBCHAT,
            trigger_detail=f"webchat:{key}",
            tenant_id=here,
            user_id=person,
        )
        session = SimpleNamespace(
            run=run,
            run_id=run.id,
            identity=IdentityContext(here, "webchat", person, verified=True),
            steered_by_others=False,
        )
        monkeypatch.setattr(session_registry, "_active", {run.id: session})
        return personal_run.check(
            ToolContext(
                agent_id="assistant",
                run_id=run.id,
                tenant_id=here,
                user_id=person,
                trigger_type="webchat",
                person_driven=True,
            )
        )

    return verdict


def test_the_rows_of_another_tenant_are_nobodys_here(call, firms):  # noqa: F811
    assert call(firms.ours, firms.ours).account_id == firms.ours.people["member"]
    assert "private Assistant chat" in call(firms.theirs, firms.ours).refusal
    assert "not active" in call(firms.ours, firms.theirs).refusal
