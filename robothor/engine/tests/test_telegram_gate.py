"""Somebody whose access ended cannot use the Telegram bot, by any way in.

Updates go through the bot's real dispatcher, as polling hands them over, so a
message, a command, a button and a reaction each meet whatever stands in front
of their handler. The people are rows in the real schema. Only Telegram's API
and the agent run are stand-ins.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import Chat, Update, User

from robothor.engine import telegram, users
from robothor.engine.channels import access, identities, inbound
from robothor.engine.chat import _sessions, get_shared_session
from robothor.engine.models import AgentRun, PlanState, RunStatus
from robothor.identity import resolvers
from robothor.identity.tests.test_disabled_accounts import people  # noqa: F401 - fixture
from robothor.settings import reset_settings

if TYPE_CHECKING:
    from robothor.identity.tests.test_disabled_accounts import People

pytestmark = pytest.mark.integration

GROUP = -1001


class Chatting:
    """The bot, what reached its runner, and what it sent back."""

    def __init__(self, bot: telegram.TelegramBot, session: AsyncMock) -> None:
        self.bot, self.session, self.serial = bot, session, 0
        self.runs: AsyncMock = bot.runner.execute  # type: ignore[assignment]

    async def send(self, native: str, chat: int | None = None, **event: Any) -> None:
        """One update from ``native``, in their private chat unless told otherwise."""
        self.serial += 1
        where = chat if chat is not None else int(native)
        kind = "private" if where > 0 else "supergroup"
        who = User(id=int(native), is_bot=False, first_name="Alice").model_dump()
        place = Chat(id=where, type=kind, title="Team", first_name="Alice").model_dump()
        base = {"message_id": self.serial, "date": datetime.now(UTC), "chat": place}
        if "data" in event:
            body = {
                "callback_query": {
                    "id": "1",
                    "from": who,
                    "chat_instance": "1",
                    "data": event["data"],
                    "message": {**base, "text": "a question"},
                }
            }
        elif "emoji" in event:
            body = {
                "message_reaction": {
                    **base,
                    "user": who,
                    "old_reaction": [],
                    "new_reaction": [{"type": "emoji", "emoji": event["emoji"]}],
                }
            }
        else:
            body = {"message": {**base, "from": who, **event}}
            if str(event.get("text", "")).startswith("/"):
                length = len(event["text"].split()[0])
                body["message"]["entities"] = [
                    {"type": "bot_command", "offset": 0, "length": length}
                ]
        update = Update.model_validate({"update_id": self.serial, **body})
        await self.bot.dp.feed_update(self.bot.bot, update)

    async def settled(self) -> int:
        """How many runs started, once nothing received is still on its way to one."""
        before = self.runs.await_count
        async with asyncio.timeout(20):
            while any(self.bot._drain_scheduled.values()) or (
                self.runs.await_count == before
                and any(not task.done() for task in self.bot._active_tasks.values())
            ):
                await asyncio.sleep(0.02)
        return int(self.runs.await_count)

    def said(self) -> list[str]:
        calls = [call.args[1] for call in self.session.await_args_list]
        return [c.text for c in calls if isinstance(c, (SendMessage, AnswerCallbackQuery))]


@pytest.fixture
def chatting(engine_config, people, monkeypatch) -> Any:  # noqa: F811
    _sessions.clear()
    access.reset_reply_budget()
    identities.reset_code_memo()
    for name in ("ROBOTHOR_TELEGRAM_ACCESS", "ROBOTHOR_TELEGRAM_ROLE_GATES"):
        monkeypatch.delenv(name, raising=False)
    reset_settings()
    session = AsyncMock(return_value=MagicMock(message_id=42))
    monkeypatch.setattr(telegram, "Bot", functools.partial(Bot, session=session))
    monkeypatch.setattr(telegram, "save_exchange_async", AsyncMock())
    config = engine_config
    object.__setattr__(config, "bot_token", "42:TEST")
    object.__setattr__(config, "tenant_id", people.tenant)
    runner = MagicMock()
    runner.execute = AsyncMock(
        return_value=AgentRun(id=str(uuid.uuid4()), status=RunStatus.COMPLETED, output_text="Done.")
    )
    yield Chatting(telegram.TelegramBot(config, runner), session)
    reset_settings()
    _sessions.clear()
    access.reset_reply_budget()


def somebody(people: People, status: str | None) -> tuple[str, str]:  # noqa: F811
    """``(telegram id, person)``, with an account of that status or none at all."""
    person = people.person()
    if status:
        people.account(status, person)
    return people.telegram(person)[0], person


def set_status(people: People, person: str, status: str) -> None:  # noqa: F811
    people.cur.execute(
        "UPDATE user_accounts SET status = %s WHERE person_id = %s", (status, person)
    )


# ── Messages and commands ────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["hello", "/plan tidy up", "/deep why is it slow"])
async def test_a_disabled_person_starts_no_run(chatting, people, text):  # noqa: F811
    native, _ = somebody(people, "disabled")
    await chatting.send(native, text=text)
    assert await chatting.settled() == 0
    assert chatting.said() == [access.ACCESS_ENDED_REPLY]


@pytest.mark.parametrize("operators_chat", [True, False])
async def test_nor_in_a_group_where_an_unknown_sender_would_get_one(
    chatting,
    people,  # noqa: F811
    operators_chat,
):
    """Being unknown there earns a role: refusing has to come before that."""
    if operators_chat:
        object.__setattr__(chatting.bot.config, "default_chat_id", str(GROUP))
    native, _ = somebody(people, "disabled")
    await chatting.send(native, GROUP, text="hello")
    assert await chatting.settled() == 0
    assert chatting.said() == []


@pytest.mark.parametrize("status", ["active", "invited", None])
async def test_everybody_else_runs_as_before(chatting, people, status):  # noqa: F811
    """``None`` is somebody paired who never had a sign-in account."""
    native, _ = somebody(people, status)
    await chatting.send(native, text="hello")
    assert await chatting.settled() == 1


async def test_disabling_and_enabling_count_from_the_next_message(chatting, people):  # noqa: F811
    native, person = somebody(people, "active")
    await chatting.send(native, text="one")
    assert await chatting.settled() == 1
    set_status(people, person, "disabled")
    await chatting.send(native, text="two")
    assert await chatting.settled() == 1
    set_status(people, person, "active")
    await chatting.send(native, text="three")
    assert await chatting.settled() == 2


# ── Into a run that is already going ─────────────────────────────────────────


async def test_a_disabled_person_cannot_reach_their_own_live_run(chatting, people):  # noqa: F811
    native, person = somebody(people, "active")
    going = asyncio.Event()

    async def run(**_: Any) -> AgentRun:
        await going.wait()
        return AgentRun(id=str(uuid.uuid4()), status=RunStatus.COMPLETED, output_text="Done.")

    chatting.runs.side_effect = run
    await chatting.send(native, text="start")
    assert await chatting.settled() == 1
    inbox, _owner = chatting.bot._live_inboxes()[native]
    task = chatting.bot._active_tasks[native]

    set_status(people, person, "disabled")
    await chatting.send(native, text="and do this too")
    assert inbox.close() == []
    await chatting.send(native, text="/stop")
    assert task.cancelling() == 0
    going.set()
    with contextlib.suppress(Exception):
        await task
    assert await chatting.settled() == 1


# ── Every other way in ───────────────────────────────────────────────────────

BUTTONS = ["plan:approve:p", "model:m", "perm:allow:1", "ask:1:0", "runctl:stop:1", "dp:approve:1"]
WAYS_IN: list[tuple[str, dict[str, Any]]] = [
    *(
        (f"cmd_{name}", {"text": f"/{name} now"})
        for name in ("goal", "steer", "stop", "agents", "restart", "clear", "export", "status")
    ),
    *(
        (handler, {"data": data})
        for handler, data in zip(
            [
                "on_plan_decision",
                "on_model_select",
                "on_permission_decision",
                "on_ask_answer",
                "on_runctl_callback",
                "on_delphi_proposal_decision",
            ],
            BUTTONS,
            strict=True,
        )
    ),
    (
        "handle_file",
        {
            "sticker": {
                "file_id": "f",
                "file_unique_id": "u",
                "type": "regular",
                "width": 1,
                "height": 1,
                "is_animated": False,
                "is_video": False,
            }
        },
    ),
    ("handle_voice", {"voice": {"file_id": "f", "file_unique_id": "u", "duration": 1}}),
    ("on_message_reaction", {"emoji": "👍"}),
]


@pytest.mark.parametrize(("handler", "event"), WAYS_IN, ids=[w[0] for w in WAYS_IN])
async def test_no_handler_sees_a_disabled_person(
    chatting,
    people,  # noqa: F811
    monkeypatch,
    handler,
    event,
):
    """The active person is the control: the same update does reach the handler."""
    seen = AsyncMock()

    async def spy(self: Any, event: Any) -> None:
        await seen()

    monkeypatch.setattr(telegram.TelegramBot, handler, spy)
    chatting.bot = telegram.TelegramBot(chatting.bot.config, chatting.bot.runner)
    native, person = somebody(people, "active")
    await chatting.send(native, **event)
    assert seen.await_count == 1
    set_status(people, person, "disabled")
    await chatting.send(native, **event)
    assert seen.await_count == 1


async def test_a_refused_button_says_so_to_the_person_who_pressed_it(
    chatting,
    people,  # noqa: F811
):
    native, _ = somebody(people, "disabled")
    await chatting.send(native, GROUP, data="plan:approve:p")
    assert chatting.said() == [access.ACCESS_ENDED_REPLY]


@pytest.mark.parametrize("author_status", ["disabled", "active"])
async def test_the_owner_cannot_approve_a_plan_whose_author_was_disabled(
    chatting,
    people,  # noqa: F811
    author_status,
):
    """An approved plan runs as its author, whoever pressed the button."""
    author, _ = somebody(people, author_status)
    owner, _ = somebody(people, "active")
    people.cur.execute(
        "UPDATE tenant_users SET role = 'owner' WHERE telegram_user_id = %s", (owner,)
    )
    session = get_shared_session(chatting.bot._session_key(str(GROUP)))
    session.active_plan = PlanState(
        plan_id="p",
        plan_text="Tidy up",
        original_message="tidy up",
        created_at=datetime.now(UTC).isoformat(),
        creator_sender_info={"telegram_user_id": author, "tenant_id": people.tenant},
    )
    started = chatting.bot._execute_approved_plan = AsyncMock()
    await chatting.send(owner, GROUP, data="plan:approve:p")
    await asyncio.sleep(0)
    assert started.await_count == (1 if author_status == "active" else 0)


@pytest.fixture
def waiting_plan(chatting, people) -> Any:  # noqa: F811
    """``(owner, author's person, session, started)``: Alice's plan, in a group."""
    author, person = somebody(people, "active")
    owner, _ = somebody(people, "active")
    people.cur.execute(
        "UPDATE tenant_users SET role = 'owner' WHERE telegram_user_id = %s", (owner,)
    )
    session = get_shared_session(chatting.bot._session_key(str(GROUP)))
    session.active_plan = PlanState(
        plan_id="p",
        plan_text="Tidy up",
        original_message="tidy up",
        created_at=datetime.now(UTC).isoformat(),
        creator_sender_info={"telegram_user_id": author, "tenant_id": people.tenant},
    )
    started = chatting.bot._execute_approved_plan = AsyncMock()
    return owner, author, session, started


async def test_an_author_who_cannot_be_read_is_not_called_disabled(
    chatting, waiting_plan, monkeypatch
):
    owner, author, session, started = waiting_plan
    real = resolvers._read_access_ended

    def read(channel: str, identifier: str, tenant_id: str) -> str:
        if identifier == author:
            raise ConnectionError("no database")
        return real(channel, identifier, tenant_id)

    monkeypatch.setattr(resolvers, "_read_access_ended", read)
    await chatting.send(owner, GROUP, data="plan:approve:p")
    assert chatting.said() == ["The plan author's account can't be checked right now. Try again."]
    assert started.await_count == 0
    assert session.active_plan.status == "pending"


@pytest.mark.parametrize("meanwhile", ["approved", "replaced"])
async def test_checking_the_author_holds_nothing_up(chatting, waiting_plan, monkeypatch, meanwhile):
    """The read is off the event loop, so the plan may change while it goes on."""
    owner, author, session, started = waiting_plan
    real = resolvers._read_access_ended
    reading, go_on = threading.Event(), threading.Event()

    def read(channel: str, identifier: str, tenant_id: str) -> str:
        if identifier == author:
            reading.set()
            assert go_on.wait(5), "the read held up the event loop"
            return ""
        return real(channel, identifier, tenant_id)

    monkeypatch.setattr(resolvers, "_read_access_ended", read)
    pressed = asyncio.create_task(chatting.send(owner, GROUP, data="plan:approve:p"))
    assert await asyncio.to_thread(reading.wait, 5)
    if meanwhile == "approved":
        session.active_plan.status = "approved"
    else:
        session.active_plan = dataclasses.replace(session.active_plan, plan_id="q")
    go_on.set()
    await pressed
    assert started.await_count == 0
    assert chatting.said() == [
        "Plan is already being executed" if meanwhile == "approved" else "Plan no longer active"
    ]


# ── An account that cannot be read ───────────────────────────────────────────


async def test_a_database_fault_locks_nobody_out(chatting, people, monkeypatch):  # noqa: F811
    """Except somebody last read as disabled, who stays out until it is read again."""
    alice, _ = somebody(people, "active")
    bob, _ = somebody(people, "disabled")
    for native in (alice, bob):
        await chatting.send(native, text="hello")
    assert await chatting.settled() == 1

    monkeypatch.setattr(
        resolvers, "get_connection", MagicMock(side_effect=ConnectionError("no database"))
    )
    for native in (alice, bob):
        await chatting.send(native, text="still there?")
    assert await chatting.settled() == 2


async def test_two_quick_taps_start_the_plan_once(chatting, waiting_plan, monkeypatch):
    owner, author, _, started = waiting_plan
    real, both = resolvers._read_access_ended, threading.Barrier(2)

    def read(channel: str, identifier: str, tenant_id: str) -> str:
        if identifier == author:
            both.wait(5)
            return ""
        return real(channel, identifier, tenant_id)

    monkeypatch.setattr(resolvers, "_read_access_ended", read)
    async with asyncio.TaskGroup() as taps:
        for _ in range(2):
            taps.create_task(chatting.send(owner, GROUP, data="plan:approve:p"))
    await asyncio.sleep(0)
    assert started.await_count == 1
    assert sorted(chatting.said()) == ["Executing plan...", "Plan is already being executed"]


def take_the_database_away(monkeypatch: pytest.MonkeyPatch) -> None:
    down = MagicMock(side_effect=ConnectionError("no database"))
    monkeypatch.setattr(resolvers, "get_connection", down)
    monkeypatch.setattr(users, "get_connection", down)


@pytest.mark.parametrize("operators_chat", [True, False])
async def test_a_known_person_keeps_the_bot_in_a_group_through_a_fault(
    chatting,
    people,  # noqa: F811
    monkeypatch,
    operators_chat,
):
    """``/stop`` included. Bob is known as well, and was last read as disabled."""
    if operators_chat:
        object.__setattr__(chatting.bot.config, "default_chat_id", str(GROUP))
    stop = AsyncMock()

    async def cmd_stop(self: Any, message: Any) -> None:
        await stop(str(message.from_user.id))

    monkeypatch.setattr(telegram.TelegramBot, "cmd_stop", cmd_stop)
    chatting.bot = telegram.TelegramBot(chatting.bot.config, chatting.bot.runner)
    alice, _ = somebody(people, "active")
    bob, person = somebody(people, "active")
    for native in (alice, bob):
        await chatting.send(native, GROUP, text="hello")
        await chatting.settled()
    set_status(people, person, "disabled")
    await chatting.send(bob, GROUP, text="hello")
    runs = await chatting.settled()

    take_the_database_away(monkeypatch)
    for native in (alice, bob):
        await chatting.send(native, GROUP, text="/stop")
    assert [call.args for call in stop.await_args_list] == [(alice,)]
    await chatting.send(alice, GROUP, text="and again")
    assert await chatting.settled() == runs + 1


async def test_somebody_enabled_again_is_let_in_during_a_later_fault(
    chatting,
    people,  # noqa: F811
    monkeypatch,
):
    """Being shut out is remembered only until an account is read as in use."""
    native, person = somebody(people, "disabled")
    await chatting.send(native, text="one")
    set_status(people, person, "active")
    await chatting.send(native, text="two")
    assert await chatting.settled() == 1
    take_the_database_away(monkeypatch)
    await chatting.send(native, text="three")
    assert await chatting.settled() == 2


async def test_a_slow_check_holds_up_nobody_else(chatting, people, monkeypatch):  # noqa: F811
    alice, _ = somebody(people, "active")
    bob, _ = somebody(people, "active")
    real, go_on = access.ended, asyncio.Event()

    async def slow(channel: str, native: str, **kwargs: Any) -> Any:
        if native == alice:
            await go_on.wait()
        return await real(channel, native, **kwargs)

    monkeypatch.setattr(access, "ended", slow)
    waiting = asyncio.create_task(chatting.send(alice, text="hello"))
    await asyncio.sleep(0)
    async with asyncio.timeout(10):
        await chatting.send(bob, text="hello")
    assert await chatting.settled() == 1
    assert not waiting.done()
    go_on.set()
    await waiting
    assert await chatting.settled() == 2


async def test_messages_keep_their_order_past_a_slow_check(
    chatting,
    people,  # noqa: F811
    monkeypatch,
):
    """Telegram splits a long message, and polling handles the parts at once."""
    native, _ = somebody(people, "active")
    real, pauses = access.ended, [0.1, 0.0, 0.0]

    async def slow(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(pauses.pop(0))
        return await real(*args, **kwargs)

    monkeypatch.setattr(access, "ended", slow)
    async with asyncio.TaskGroup() as group:
        for part in ("first", "second", "third"):
            group.create_task(chatting.send(native, text=part))
    assert await chatting.settled() == 1
    assert chatting.runs.await_args.kwargs["message"] == "first\nsecond\nthird"


# ── The shared gate: Slack and every plugin channel ──────────────────────────


@pytest.mark.parametrize("channel", ["slack", "example-channel"])
@pytest.mark.parametrize("mode", ["open", "allowlist", "pairing"])
async def test_the_shared_gate_refuses_a_disabled_person_in_every_mode(
    people,  # noqa: F811
    channel,
    mode,
):
    access.reset_reply_budget()
    resolvers.clear_cache()

    async def decide(native: str, surface: str = access.DIRECT_SURFACE) -> Any:
        return await access.evaluate(
            channel,
            native,
            tenant_id=people.tenant,
            mode=mode,
            surface=surface,
            allowlist=lambda: True,
        )

    native = people.paired(channel, people.account("disabled"))
    decision = await decide(native)
    assert (decision.allowed, decision.pairing_code) == (False, None)
    assert decision.refusal == access.ACCESS_ENDED_REPLY
    assert (await decide(native, access.GROUP_SURFACE)) == access.AccessDecision(allowed=False)
    stranger = await decide("U0STRANGER")
    assert stranger.allowed is (mode != "pairing")


@pytest.fixture
def slack(people, monkeypatch) -> Any:  # noqa: F811
    """``slack(mode)``: a paired viewer writes in a room; the roles of the runs so far."""
    access.reset_reply_budget()
    resolvers.clear_cache()
    account = people.account("active")
    native = people.paired("slack", account)
    people.cur.execute(
        "UPDATE user_channel_identities SET role = 'viewer' WHERE native_id = %s", (native,)
    )
    runner = MagicMock()
    runner.execute = AsyncMock(return_value=MagicMock(output_text=""))

    async def write(mode: str) -> list[str]:
        await inbound.handle_message(
            channel="slack",
            native_id=native,
            text="hello",
            runner=runner,
            tenant_id=people.tenant,
            session_key="slack:C1",
            surface=access.GROUP_SURFACE,
            mode=mode,
            allowlist=lambda: True,
        )
        return [call.kwargs["user_role"] for call in runner.execute.await_args_list]

    write.status = lambda status: people.cur.execute(  # type: ignore[attr-defined]
        "UPDATE user_accounts SET status = %s WHERE id = %s", (status, account)
    )
    write.revoke = lambda: people.cur.execute(  # type: ignore[attr-defined]
        "UPDATE user_channel_identities SET revoked_at = NOW() WHERE native_id = %s", (native,)
    )
    write.pair_again = lambda: people.cur.execute(  # type: ignore[attr-defined]
        "INSERT INTO user_channel_identities (tenant_id, user_id, channel, native_id, role, "
        "paired_by) VALUES (%s, %s, 'slack', %s, 'viewer', 'cli:test')",
        (people.tenant, account, native),
    )
    yield write
    resolvers.clear_cache()


@pytest.mark.parametrize("mode", ["open", "allowlist"])
async def test_disabling_never_widens_what_a_run_may_do(slack, mode):
    """An unknown sender runs as ``user``, which may do what a ``viewer`` may not."""
    assert await slack(mode) == ["viewer"]
    slack.status("disabled")
    assert await slack(mode) == ["viewer"]
    slack.status("active")
    assert await slack(mode) == ["viewer", "viewer"]


@pytest.mark.parametrize("mode", ["open", "allowlist"])
async def test_nor_does_revoking(slack, mode):
    """Until they are paired again: the live pairing counts, not the ended one."""
    assert await slack(mode) == ["viewer"]
    slack.revoke()
    resolvers.clear_cache()
    assert await slack(mode) == ["viewer"]
    slack.pair_again()
    assert await slack(mode) == ["viewer", "viewer"]


@pytest.mark.parametrize("channel", ["slack", "example-channel"])
@pytest.mark.parametrize("mode", ["open", "allowlist", "pairing"])
async def test_somebody_revoked_is_offered_a_code_only_under_pairing(
    people,  # noqa: F811
    channel,
    mode,
):
    """By the mode the channel decided on, not the one its settings name."""
    access.reset_reply_budget()
    identities.reset_code_memo()
    resolvers.clear_cache()
    native = people.paired(channel, people.account("active"))
    people.cur.execute(
        "UPDATE user_channel_identities SET revoked_at = NOW() WHERE native_id = %s", (native,)
    )
    decision = await access.evaluate(
        channel, native, tenant_id=people.tenant, mode=mode, allowlist=lambda: True
    )
    assert decision.allowed is False
    assert bool(decision.pairing_code) is (mode == "pairing")
    assert (decision.refusal == access.ACCESS_ENDED_REPLY) is (mode != "pairing")


@pytest.mark.parametrize("mode", ["open", "allowlist"])
async def test_nor_does_a_database_fault(slack, mode, monkeypatch):
    slack.status("disabled")
    with monkeypatch.context() as fault:
        fault.setattr(
            resolvers, "get_connection", MagicMock(side_effect=ConnectionError("no database"))
        )
        assert await slack(mode) == []
    slack.status("active")
    assert await slack(mode) == ["viewer"]


async def test_an_unreadable_sender_is_not_a_stranger_in_a_telegram_group(
    chatting,
    people,  # noqa: F811
    monkeypatch,
):
    """Where a stranger gets a role. Their private chat stays open to them."""
    native, _ = somebody(people, "disabled")
    fault = MagicMock(side_effect=ConnectionError("no database"))
    monkeypatch.setattr(resolvers, "get_connection", fault)
    monkeypatch.setattr(users, "get_connection", fault)
    await chatting.send(native, GROUP, text="hello")
    assert await chatting.settled() == 0


# ── Revoking a Telegram pairing ──────────────────────────────────────────────

CLI = "cli:test"


def pair(people: People, native: str) -> dict[str, Any]:  # noqa: F811
    code = identities.mint_code(channel="telegram", native_id=native, tenant_id=people.tenant)
    return identities.approve_pairing(
        code,
        actor=CLI,
        channel="telegram",
        tenant_id=people.tenant,
        user_id=people.account("active"),
    )


@pytest.mark.parametrize("text", ["hello", "/plan tidy up"])
@pytest.mark.parametrize("chat", [None, GROUP])
async def test_a_revoked_person_starts_no_run(chatting, people, text, chat):  # noqa: F811
    """In a group as well, where a stranger's role is wider than a viewer's."""
    native = str(uuid.uuid4().int)[:12]
    bound = pair(people, native)
    await chatting.send(native, chat, text="hello")
    assert await chatting.settled() == 1
    assert identities.revoke(bound["id"], tenant_id=people.tenant, actor=CLI)
    await chatting.send(native, chat, text=text)
    assert await chatting.settled() == 1


async def test_a_revoked_person_can_be_paired_again(chatting, people, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ROBOTHOR_TELEGRAM_ACCESS", "pairing")
    reset_settings()
    native = str(uuid.uuid4().int)[:12]
    identities.revoke(pair(people, native)["id"], tenant_id=people.tenant, actor=CLI)
    await chatting.send(native, text="hello")
    assert await chatting.settled() == 0
    code = chatting.said()[-1].rsplit(" ", 1)[-1]
    assert len(code) == access.PAIRING_CODE_LENGTH
    identities.approve_pairing(
        code,
        actor=CLI,
        channel="telegram",
        tenant_id=people.tenant,
        user_id=people.account("active"),
    )
    await chatting.send(native, text="hello again")
    assert await chatting.settled() == 1


async def test_revoking_leaves_a_row_that_was_since_given_to_somebody_else(
    chatting,
    people,  # noqa: F811
):
    native = str(uuid.uuid4().int)[:12]
    bound = pair(people, native)
    people.cur.execute(
        "UPDATE tenant_users SET user_id = 'somebody-else' WHERE telegram_user_id = %s", (native,)
    )
    assert identities.revoke(bound["id"], tenant_id=people.tenant, actor=CLI)
    await chatting.send(native, text="hello")
    assert await chatting.settled() == 1


# ── Strangers in a private chat ──────────────────────────────────────────────


@pytest.mark.parametrize("text", ["/plan tidy up", "/deep why is it slow"])
@pytest.mark.parametrize("fault", [False, True])
async def test_a_plan_is_no_way_in_for_somebody_unknown(
    chatting,
    people,  # noqa: F811
    monkeypatch,
    text,
    fault,
):
    """Plain messages were refused; these two ran, as ``user``. A disabled person
    whose records cannot be read is let past the gate here, and is unknown too."""
    native = somebody(people, "disabled")[0] if fault else "700000001"
    if fault:
        down = MagicMock(side_effect=ConnectionError("no database"))
        monkeypatch.setattr(resolvers, "get_connection", down)
        monkeypatch.setattr(users, "get_connection", down)
    await chatting.send(native, text=text)
    assert await chatting.settled() == 0
    assert "not open for self-registration" in chatting.said()[-1]
