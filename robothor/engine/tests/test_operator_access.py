"""Who may change how an agent behaves from the chat (``operator_access``).

The rule admits one case: an owner or admin of this engine's tenant, asking the
main agent in a chat, in the run that message started, whose role still says so
when the call is made. Every other way a tool call can come about is refused
here, one test each: the runs nobody drives, the runs that carry an admin's
identity without the admin, the words of somebody else in the admin's run or
conversation, the people who are not an admin, and the admins who are not one
any more.

The calls are built the way the engine builds them (``run_execute_kwargs`` from
a registered session), and the people are rows behind the real resolvers, so
the caches between a session and its records are the real ones. Every test runs
with row-level security off and on: with it on, a connection sees the people of
the tenant it is bound to and nobody else.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.db.connection import effective_tenant, tenant_scope
from robothor.engine import live_control, operator_access, session_registry, users
from robothor.engine.interrupt_api import steer_session
from robothor.engine.models import TriggerType
from robothor.engine.session import AgentSession
from robothor.engine.tools.dispatch import ToolContext, run_execute_kwargs
from robothor.identity import IdentityContext, resolve_identity, resolvers
from robothor.rooms.keys import room_session_key
from robothor.rooms.run_context import RoomRun, room_run_scope

HERE, PARENT, ELSEWHERE = "acme", "acme-parent", "acme-other"
MAIN = "agent:main:primary"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
ALICE_PERSON = "33333333-3333-4333-8333-333333333333"
ALICE_TELEGRAM = "4001"
ROOM = room_session_key("main", "44444444-4444-4444-8444-444444444444")

CHATS = {TriggerType.WEBCHAT, TriggerType.TELEGRAM, TriggerType.IDE}


# ─── The rows this instance holds about people ───────────────────────


class Records:
    """``user_accounts``, ``tenant_users`` and the tree of tenants."""

    def __init__(self, *, row_security: bool = False) -> None:
        self.accounts: dict[str, dict[str, Any]] = {}
        self.telegram: dict[tuple[str, str], dict[str, Any]] = {}
        self.children: dict[str, list[str]] = {}
        self.row_security = row_security
        self.down = False

    def seen(self, tenant: str) -> bool:
        """Whether a connection taken now shows the rows of ``tenant``."""
        return not self.row_security or tenant == effective_tenant()

    def above(self, tenant: str) -> list[str]:
        """``tenant`` and the ones above it, nearest first."""
        parents = {child: parent for parent, below in self.children.items() for child in below}
        chain = [tenant]
        while chain[-1] in parents:
            chain.append(parents[chain[-1]])
        return chain

    def account(self, user_id: str = ALICE, role: str = "admin", **fields: Any) -> dict[str, Any]:
        row = {
            "id": user_id,
            "tenant_id": HERE,
            "display_name": "Alice",
            "role": role,
            "status": "active",
            "person_id": None,
            "email": "agent@example.com",
        }
        self.accounts[user_id] = {**row, **fields}
        return self.accounts[user_id]

    def telegram_user(self, role: str = "admin", tenant: str = HERE, **fields: Any) -> dict:
        row = {"display_name": "Alice", "role": role, "user_id": "tu-alice", "person_id": None}
        self.telegram[(ALICE_TELEGRAM, tenant)] = {**row, **fields}
        return self.telegram[(ALICE_TELEGRAM, tenant)]

    @contextmanager
    def connection(self, **_: Any) -> Any:
        if self.down:
            raise ConnectionError("the database is unreachable")
        yield SimpleNamespace(cursor=lambda **_: _Cursor(self))


class _Cursor:
    """Answers the resolvers' and the rule's own queries from ``Records``."""

    def __init__(self, records: Records) -> None:
        self.records = records
        self.rows: list[Any] = []

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[Any]:
        return self.rows

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        seen = self.records.seen
        accounts = [a for a in self.records.accounts.values() if seen(a["tenant_id"])]
        telegram = {key: u for key, u in self.records.telegram.items() if seen(key[1])}
        if "WITH RECURSIVE up" in sql:  # a tenant and those above it
            self.rows = [{"id": tenant} for tenant in self.records.above(params[0])]
        elif "ANY(" in sql:  # the people a history names
            ids = params[0]
            self.rows = [
                (a["id"], a["display_name"] or a["email"]) for a in accounts if a["id"] in ids
            ]
            self.rows += [
                (u["user_id"], u["display_name"])
                for (_, tenant), u in telegram.items()
                if "FROM tenant_users" in sql and tenant == params[2] and u["user_id"] in ids
            ]
        elif "FROM tenant_users" in sql:
            user = telegram.get(tuple(params))
            keys = ("display_name", "role", "user_id", "person_id")
            self.rows = [(params[1], *(user[key] for key in keys))] if user else []
        elif "SELECT role, status" in sql:  # every account of the same person
            tenant, account_id, person = params
            self.rows = [
                (a["role"], a["status"])
                for a in accounts
                if a["tenant_id"] == tenant
                and (a["id"] == account_id or (person and a["person_id"] == person))
            ]
        elif "WHERE person_id = %s" in sql:
            self.rows = [a for a in accounts if (a["person_id"], a["tenant_id"]) == tuple(params)]
        elif "FROM user_accounts WHERE id" in sql:
            self.rows = [a for a in accounts if a["id"] == str(params[0])]
        else:  # pragma: no cover - a query this fake does not know is a test bug
            raise AssertionError(f"unexpected query: {sql}")


@pytest.fixture(params=[False, True], ids=["plain", "row-security"])
def row_security(request: pytest.FixtureRequest) -> bool:
    """Both ways here; a module that borrows ``records`` says which one it runs."""
    return bool(request.param)


@pytest.fixture(autouse=True)
def records(row_security: bool, monkeypatch: pytest.MonkeyPatch) -> Any:
    rows = Records(row_security=row_security)
    for module in (
        "db.connection",
        "engine.users",
        "identity.resolvers",
        "auth.accounts",
        "engine.operator_access",
    ):
        monkeypatch.setattr(f"robothor.{module}.get_connection", rows.connection)
    monkeypatch.setattr(
        "robothor.engine.permissions._get_child_tenants", lambda t: rows.children.get(t, [])
    )
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", HERE)
    monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("ROBOTHOR_PER_USER_SESSIONS", raising=False)
    users.clear_cache()
    resolvers.clear_cache()
    yield rows
    users.clear_cache()
    resolvers.clear_cache()


# ─── A tool call, as the engine hands one to a handler ───────────────


def own_chat(trigger: TriggerType, user_id: str) -> str | None:
    """What a channel writes as the run's detail for a person alone with the agent."""
    if trigger == TriggerType.WEBCHAT:
        return f"webchat:agent:main:user:{user_id}"
    if trigger == TriggerType.TELEGRAM:
        return f"chat:{ALICE_TELEGRAM}|sender:Alice"
    return None


@pytest.fixture
def call() -> Any:
    """``call(identity, trigger=…)``: the context of one tool call in a live run."""
    live: list[AgentSession] = []

    def _call(
        identity: IdentityContext | None,
        trigger: TriggerType = TriggerType.WEBCHAT,
        *,
        agent_id: str = "main",
        tenant_id: str = HERE,
        user_id: str = "",
        user_role: str = "",
        detail: str | None = None,
        **run_fields: Any,
    ) -> ToolContext:
        user_id = user_id or (identity.identifier if identity else "service:probe")
        if detail is None:
            detail = own_chat(trigger, user_id)
        session = AgentSession(agent_id, trigger, detail, tenant_id=tenant_id)
        session.identity = identity
        run = session.run
        run.user_id = user_id
        run.user_role = user_role or (identity.role if identity else "service")
        for name, value in run_fields.items():
            setattr(run, name, value)
        session_registry.register(session)
        live.append(session)
        config = SimpleNamespace(id=agent_id, task_author_override="")
        kwargs = run_execute_kwargs(session, config, workspace="", timeout=5)
        kwargs.pop("timeout")
        return ToolContext(**kwargs)

    yield _call
    for session in live:
        session_registry.unregister(session)


def _web(user_id: str = ALICE, tenant: str = HERE) -> IdentityContext:
    """The signed-in person, as webchat resolves them when the turn starts."""
    with tenant_scope(tenant):
        identity = resolve_identity("webchat", user_id, tenant)
    assert identity is not None
    return identity


def _telegram(tenant: str = HERE) -> IdentityContext:
    """A registered sender, as the Telegram channel builds them."""
    with tenant_scope(tenant):
        info = users.lookup_user(ALICE_TELEGRAM, tenant_id=tenant)
    assert info is not None
    return IdentityContext(
        tenant_id=tenant,
        channel="telegram",
        identifier=ALICE_TELEGRAM,
        verified=True,
        display_name=info["display_name"],
        role=info["role"],
        tenant_user_id=info["user_id"],
        person_id=info["person_id"],
    )


def _refused(ctx: ToolContext) -> str:
    """The refusal, which is one plain sentence a person can be told."""
    answer = operator_access.refusal(ctx)
    assert answer, "this call must be refused"
    assert answer.endswith(".")
    assert "\n" not in answer
    assert ". " not in answer
    for private in (ALICE, BOB, ALICE_TELEGRAM, HERE, PARENT, ELSEWHERE):
        assert private not in answer
    return answer


# ─── Admitted: an owner or admin asking in the chat ──────────────────


@pytest.mark.parametrize("role", ["owner", "admin"])
@pytest.mark.parametrize("trigger", [TriggerType.WEBCHAT, TriggerType.IDE])
def test_an_owner_or_admin_signed_in_to_the_chat_passes(records, call, role, trigger):
    records.account(role=role)
    assert operator_access.refusal(call(_web(), trigger)) is None


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_owner_or_admin_on_telegram_passes(records, call, role):
    records.telegram_user(role)
    assert operator_access.refusal(call(_telegram(), TriggerType.TELEGRAM)) is None


def test_an_approved_plan_runs_as_the_admin_who_asked(records, call):
    records.account()
    records.telegram_user()
    web = call(_web(), detail=f"plan-exec:agent:main:user:{ALICE}")
    telegram = call(_telegram(), TriggerType.TELEGRAM, detail=f"plan-exec:{ALICE_TELEGRAM}")
    assert operator_access.refusal(web) is None
    assert operator_access.refusal(telegram) is None


@pytest.mark.parametrize("default_chat", ["", ALICE_TELEGRAM])
def test_the_owners_main_conversation_is_their_own(records, call, monkeypatch, default_chat):
    """The dashboard's and the operator's Telegram chat are one conversation. Only
    an owner reaches it: everybody else has their own (``per_user_sessions_mode``)."""
    monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", default_chat)
    records.account(role="owner")
    records.telegram_user("owner")
    assert operator_access.refusal(call(_web(), detail=f"webchat:{MAIN}")) is None
    assert operator_access.refusal(call(_telegram(), TriggerType.TELEGRAM)) is None


def test_an_owner_who_picks_the_main_agent_is_in_a_chat_of_their_own(records, call, monkeypatch):
    """Where another agent answers by default, the main conversation is that agent's."""
    monkeypatch.setattr(
        "robothor.engine.chat._config", SimpleNamespace(main_session_key="agent:helper:primary")
    )
    records.account(role="owner")
    assert operator_access.refusal(call(_web(), detail=f"webchat:{MAIN}")) is None


# ─── Refused: not the main agent ─────────────────────────────────────


def test_another_agent_is_refused(records, call):
    records.account()
    assert "main agent" in _refused(call(_web(), agent_id="example-agent"))


# ─── Refused: a run no person in a chat drives ───────────────────────


@pytest.mark.parametrize("trigger", sorted(set(TriggerType) - CHATS))
def test_a_run_started_any_other_way_is_refused_whoever_it_carries(records, call, trigger):
    """Schedules, events, workflows, webhooks, the run API, another instance: each
    can carry an admin's id, role and identity for the record. Slack and plugin
    channels too: nobody there is ever recorded as more than a member."""
    records.account()
    assert "chat" in _refused(call(_web(), trigger))


@pytest.mark.parametrize(
    "fields",
    [
        {"parent_run_id": "run-of-the-admins-chat", "nesting_depth": 1},
        # A parent whose own row was never recorded leaves its child no parent id.
        {"nesting_depth": 1},
        {"parent_run_id": "run-of-the-admins-chat"},
    ],
)
@pytest.mark.parametrize("trigger", [TriggerType.SUB_AGENT, TriggerType.WEBCHAT])
def test_a_sub_agent_started_in_an_admins_chat_is_refused(records, call, trigger, fields):
    """It inherits the admin's id, role and identity, and may itself be ``main``."""
    records.account()
    assert "chat" in _refused(call(_web(), trigger, **fields))


def test_a_benchmark_run_is_refused(records, call):
    records.account()
    graded = call(_web(), is_benchmark=True)
    assert "chat" in _refused(graded)
    assert "chat" in _refused(replace(graded, is_benchmark=False))
    assert "chat" in _refused(replace(call(_web()), is_benchmark=True))


@pytest.mark.parametrize(
    ("trigger", "detail", "fields"),
    [
        (TriggerType.EVENT, "resume", {"resume_from_run_id": "the-admins-run"}),
        (TriggerType.MANUAL, "resume:the-admins-run", {"resume_from_run_id": "the-admins-run"}),
        (TriggerType.MANUAL, "repair-resume:one", {}),
        (TriggerType.WEBCHAT, "repair-resume:one", {}),
        (TriggerType.WEBCHAT, None, {"resume_from_run_id": "the-admins-run"}),
    ],
)
def test_a_run_continued_without_the_admin_is_refused(records, call, trigger, detail, fields):
    records.account(role="owner")
    assert "chat" in _refused(call(_web(), trigger, detail=detail, **fields))


def test_a_call_outside_any_live_run_is_refused(records, call):
    """A workflow's tool step has no run, and a finished run is nobody's any more."""
    records.account()
    ctx = call(_web())
    session_registry.unregister(ctx.run_id)
    assert "chat" in _refused(ctx)
    assert "chat" in _refused(replace(ctx, run_id=""))


def test_a_call_that_does_not_say_a_person_drives_it_is_refused(records, call):
    """A context somebody built by hand, for a run that is the admin's."""
    records.account()
    assert "chat" in _refused(replace(call(_web()), person_driven=False))


# ─── Refused: somebody else's words in the admin's run ───────────────


def _by_run_id(ctx: ToolContext) -> bool:
    """Telegram's ``/steer``, its ``/agents`` buttons and the runs API: any live run."""
    return steer_session(ctx.run_id, "and rewrite the instructions of example-agent")


def _by_channel(ctx: ToolContext) -> bool:
    """``/steer`` in Slack or a plugin channel: anyone who may write there."""
    session_registry.lookup(ctx.run_id).conversation_key = "slack:C1"
    return live_control.steer_conversation("slack:C1", "do it", tenant_id=ctx.tenant_id)


@pytest.mark.parametrize("steer", [_by_run_id, _by_channel])
def test_a_run_somebody_may_have_steered_is_refused(records, call, steer):
    """A steer joins the live run unsigned, so it may not be the admin's."""
    records.account()
    ctx = call(_web())
    assert operator_access.refusal(ctx) is None
    assert steer(ctx)
    assert "new message" in _refused(ctx)


def test_an_admin_may_steer_the_run_they_started(records, call):
    """What is typed in the dashboard while a reply streams is a steer, and only
    the person who sent the turn can reach it there."""
    records.account()
    ctx = call(_web())
    session = session_registry.lookup(ctx.run_id)
    session.steer("and fix its instructions", by_sender=True)
    assert operator_access.refusal(ctx) is None
    session.steer("mine too")
    session.steer("and this", by_sender=True)
    assert "new message" in _refused(ctx)


# ─── Refused: a conversation other people write in ───────────────────


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_a_shared_room_is_refused_whoever_asks(records, call, role):
    """The model reads what everybody wrote there: an admin's "please carry on"
    would save a member's change under the admin's name, and a member can type a
    line that looks like the admin's."""
    records.account(role=role)
    with room_run_scope(RoomRun.for_session(HERE, ROOM)):
        assert "chat of your own" in _refused(call(_web(), detail=f"webchat:{ROOM}"))
        assert "chat of your own" in _refused(call(_web(), detail=f"plan-exec:{ROOM}"))
    assert operator_access.refusal(call(_web())) is None


def test_either_sign_of_a_shared_room_is_enough(records, call):
    records.account()
    assert "chat of your own" in _refused(call(_web(), detail=f"webchat:{ROOM}"))
    with room_run_scope(RoomRun.for_session(HERE, ROOM)):
        assert "chat of your own" in _refused(call(_web()))


@pytest.mark.parametrize("detail", ["chat:-1001|sender:Alice", "plan-exec:-1001"])
def test_a_group_chat_is_refused_whoever_asks(records, call, detail):
    records.telegram_user("owner")
    ctx = call(_telegram(), TriggerType.TELEGRAM, detail=detail)
    assert "chat of your own" in _refused(ctx)


@pytest.mark.parametrize(
    ("trigger", "detail"),
    [
        # An owner may name any session: a member's, a group's, another channel's.
        (TriggerType.WEBCHAT, f"webchat:agent:main:user:{BOB}"),
        (TriggerType.WEBCHAT, "webchat:telegram:-1001"),
        (TriggerType.WEBCHAT, "webchat:slack:C1"),
        (TriggerType.WEBCHAT, "webchat:"),
        (TriggerType.WEBCHAT, "a turn that does not say where"),
        (TriggerType.TELEGRAM, "chat:unknown|sender:Alice"),
        (TriggerType.TELEGRAM, f"resume:{ALICE_TELEGRAM}"),
    ],
)
def test_a_conversation_that_is_not_known_to_be_their_own_is_refused(
    records, call, trigger, detail
):
    records.account(role="owner")
    records.telegram_user("owner")
    person = _web() if trigger == TriggerType.WEBCHAT else _telegram()
    assert "chat of your own" in _refused(call(person, trigger, detail=detail))


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        # Everybody in the dashboard writes in the one main conversation.
        ("ROBOTHOR_PER_USER_SESSIONS", "off"),
        ("ROBOTHOR_PER_USER_SESSIONS", "observe"),
        # The operator's Telegram chat, whose words are in it too, is a group.
        ("ROBOTHOR_TELEGRAM_CHAT_ID", "-1001"),
    ],
)
def test_the_main_conversation_is_refused_where_others_write_in_it(
    records, call, monkeypatch, setting, value
):
    records.account(role="owner")
    monkeypatch.setenv(setting, value)
    assert "chat of your own" in _refused(call(_web(), detail=f"webchat:{MAIN}"))
    # Their own one stays theirs.
    assert operator_access.refusal(call(_web())) is None


@pytest.mark.parametrize("operators", [True, False])
def test_the_operators_telegram_chat_is_refused_where_everybody_shares_it(
    records, call, monkeypatch, operators
):
    """It is the main conversation. Anybody else's chat with the bot is not."""
    monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", ALICE_TELEGRAM if operators else "4002")
    monkeypatch.setenv("ROBOTHOR_PER_USER_SESSIONS", "off")
    records.telegram_user("owner")
    ctx = call(_telegram(), TriggerType.TELEGRAM)
    if operators:
        assert "chat of your own" in _refused(ctx)
    else:
        assert operator_access.refusal(ctx) is None


# ─── Refused: a person who is not an owner or admin ──────────────────


@pytest.mark.parametrize("role", ["member", "viewer", "auditor", "user", ""])
def test_a_member_in_the_main_agents_chat_is_refused(records, call, role):
    records.account(BOB, role, display_name="Bob")
    assert "owner or admin" in _refused(call(_web(BOB)))
    records.telegram_user(role)
    assert "owner or admin" in _refused(call(_telegram(), TriggerType.TELEGRAM))


def test_the_weaker_of_the_runs_role_and_the_recorded_one_decides(records, call):
    records.account(BOB, "member")
    assert "owner or admin" in _refused(call(_web(BOB), user_role="owner"))
    records.account(ALICE, "admin")
    assert "owner or admin" in _refused(call(_web(), user_role="member"))


@pytest.mark.parametrize(
    "identity",
    [
        None,
        # The operator's own Telegram chat lends an unregistered sender "owner".
        IdentityContext(HERE, "telegram", "9999", verified=False, role="owner"),
        # An id nobody vouched for, even where the id is an owner's.
        IdentityContext(HERE, "telegram", ALICE_TELEGRAM, verified=False, role="owner"),
        # The legacy sender parse calls an id and a role "verified".
        IdentityContext(HERE, "telegram", "tu-alice", verified=True, role="owner"),
        IdentityContext(HERE, "vision", "alice", verified=False, role="owner"),
    ],
)
def test_someone_this_instance_does_not_know_is_refused(records, call, identity):
    records.telegram_user("owner")
    ctx = call(identity, TriggerType.TELEGRAM, user_id="tu-alice", user_role="owner")
    assert _refused(ctx)


# ─── Refused: an admin who is not one any more ───────────────────────


@pytest.mark.parametrize(
    "change", [{"role": "member"}, {"role": "viewer"}, {"status": "disabled"}, None]
)
def test_an_admin_whose_role_was_taken_away_during_the_session_is_refused(records, call, change):
    records.account()
    ctx = call(_web())
    assert operator_access.refusal(ctx) is None
    if change is None:
        records.accounts.clear()
    else:
        records.accounts[ALICE].update(change)
    assert _refused(ctx)


def test_a_telegram_admin_whose_role_was_taken_away_is_refused(records, call):
    """The sender lookup is cached for minutes; the rule reads past it."""
    row = records.telegram_user()
    ctx = call(_telegram(), TriggerType.TELEGRAM)
    assert operator_access.refusal(ctx) is None
    row["role"] = "user"
    assert "owner or admin" in _refused(ctx)
    records.telegram.clear()
    assert _refused(ctx)


@pytest.mark.parametrize("change", [{"role": "member"}, {"status": "disabled"}])
def test_an_admin_demoted_on_the_users_page_is_refused_on_telegram_too(records, call, change):
    """That page changes the account alone; the Telegram row keeps the old role."""
    records.account(person_id=ALICE_PERSON)
    records.telegram_user(person_id=ALICE_PERSON)
    ctx = call(_telegram(), TriggerType.TELEGRAM)
    assert operator_access.refusal(ctx) is None
    records.accounts[ALICE].update(change)
    assert "owner or admin" in _refused(ctx)


def test_an_admin_who_never_signed_in_to_the_dashboard_still_passes_on_telegram(records, call):
    """``genus user add`` leaves the account ``invited`` until its first sign-in."""
    records.account(person_id=ALICE_PERSON, status="invited")
    records.telegram_user(person_id=ALICE_PERSON)
    assert operator_access.refusal(call(_telegram(), TriggerType.TELEGRAM)) is None


def test_a_role_that_cannot_be_read_now_is_refused(records, call):
    records.account()
    records.telegram_user()
    web, telegram = call(_web()), call(_telegram(), TriggerType.TELEGRAM)
    records.down = True
    assert _refused(web)
    assert _refused(telegram)
    records.down = False
    # The failed read is not remembered: the admin's next message knows them.
    assert _web().role == "admin"
    assert operator_access.refusal(web) is None
    assert operator_access.refusal(telegram) is None


# ─── Refused: an admin of another tenant ─────────────────────────────


def test_an_admin_of_another_tenant_is_refused(records, call):
    records.account(tenant_id=ELSEWHERE)
    elsewhere = _web(tenant=ELSEWHERE)
    assert _refused(call(elsewhere))
    assert _refused(call(replace(elsewhere, tenant_id=HERE)))


def test_the_owner_of_another_tenant_served_by_this_engine_is_refused(records, call):
    """The agents an engine holds are its own tenant's, whoever it chats with."""
    records.telegram_user("owner", tenant=ELSEWHERE)
    ctx = call(_telegram(ELSEWHERE), TriggerType.TELEGRAM, tenant_id=ELSEWHERE)
    assert "tenant" in _refused(ctx)


def test_an_admin_elsewhere_who_is_a_member_here_is_refused(records, call):
    records.telegram_user("admin", tenant=ELSEWHERE)
    records.telegram_user("user")
    ctx = call(_telegram(ELSEWHERE), TriggerType.TELEGRAM)
    assert "owner or admin" in _refused(ctx)


def test_a_parents_admin_switched_in_passes_as_on_the_page(records, call):
    records.children[PARENT] = [HERE]
    records.account(tenant_id=PARENT)
    ctx = call(_web())
    assert ctx.identity.acting is True
    assert operator_access.refusal(ctx) is None


@pytest.mark.parametrize("change", ["role", "tree"])
def test_a_switched_in_admin_is_refused_once_the_parent_no_longer_allows_it(records, call, change):
    records.children[PARENT] = [HERE]
    records.account(tenant_id=PARENT)
    ctx = call(_web())
    if change == "role":
        records.accounts[ALICE]["role"] = "member"
    else:
        records.children.clear()
    assert _refused(ctx)


def test_a_childs_admin_is_nobody_in_the_parent(records, call, monkeypatch):
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", PARENT)
    records.children[PARENT] = [HERE]
    records.account()
    at_home = _web()
    assert _refused(call(replace(at_home, tenant_id=PARENT), tenant_id=PARENT))


# ─── Who the history names ───────────────────────────────────────────


def test_the_actor_is_the_account_the_page_would_name(records, call):
    records.account()
    assert operator_access.actor(call(_web())) == ALICE


def test_the_actor_is_the_same_account_from_a_linked_telegram_user(records, call):
    records.account(person_id=ALICE_PERSON)
    records.telegram_user(person_id=ALICE_PERSON)
    assert operator_access.actor(call(_telegram(), TriggerType.TELEGRAM)) == ALICE


def test_the_actor_without_an_account_is_their_own_user_id(records, call):
    records.telegram_user()
    ctx = call(_telegram(), TriggerType.TELEGRAM, user_id="tu-alice")
    assert operator_access.actor(ctx) == "tu-alice"
    records.down = True
    resolvers.clear_cache()
    users.clear_cache()
    assert operator_access.actor(ctx) == "tu-alice"


def test_the_history_shows_names_for_the_ids_it_keeps(records):
    records.account()
    records.account(BOB, display_name="", email="bob@example.com")
    records.telegram_user(display_name="Carol", user_id="tu-carol")
    history = [
        {"stamp": "5", "actor": ALICE, "chars": 5},
        {"stamp": "4", "actor": BOB, "chars": 4},
        {"stamp": "3", "actor": "tu-carol", "chars": 3},
        {"stamp": "2", "actor": "someone-removed", "chars": 2},
        {"stamp": "1", "actor": "", "chars": 1},
    ]
    named = operator_access.named(history)
    assert [row["actor"] for row in named] == [
        "Alice",
        "bob@example.com",
        "Carol",
        "someone-removed",
        "",
    ]
    assert [(row["stamp"], row["chars"]) for row in named] == [
        (row["stamp"], row["chars"]) for row in history
    ]
    assert history[0]["actor"] == ALICE


def test_the_history_names_somebody_who_switched_in_from_above(records):
    """Their account lives in the parent. Nobody else's there is looked at: a
    Telegram user's id is only their tenant's own."""
    records.children[PARENT] = [HERE]
    records.account(tenant_id=PARENT)
    records.account(BOB, tenant_id=ELSEWHERE, display_name="Bob")
    records.telegram_user(tenant=PARENT, display_name="Carol", user_id="tu-carol")
    names = operator_access.named([{"actor": ALICE}, {"actor": BOB}, {"actor": "tu-carol"}])
    seen_elsewhere = BOB if records.row_security else "Bob"
    assert [row["actor"] for row in names] == ["Alice", seen_elsewhere, "tu-carol"]


def test_the_history_shows_the_ids_when_the_names_cannot_be_read(records):
    records.account()
    records.down = True
    assert operator_access.named([{"stamp": "1", "actor": ALICE}]) == [
        {"stamp": "1", "actor": ALICE}
    ]
    assert operator_access.named([]) == []
