"""A create that certainly did not happen never fences later creates.

Against the fully migrated test database (``ROBOTHOR_TEST_DB_DSN``), through the
real tool dispatch, effect journal, DAL and read-back:

- an insert that fails and rolls back settles as not applied at once, and the
  agent's next ``create_task`` is created;
- an uncertain attempt with no row is settled as not applied by the sweep once
  no transaction of the original write is open, and a write that arrives after
  that settlement is refused instead of landing;
- a create that landed but whose answer was lost is not repeated, and one that
  was later soft-deleted settles as applied;
- an insert still in flight is never settled as not applied.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import contextmanager
from uuid import uuid4

import psycopg2
import pytest

from robothor.engine.runtime import ExecutionContext, effects, note_recovery, task_recovery
from robothor.engine.runtime.current import active_context
from robothor.engine.tools import dispatch

pytestmark = pytest.mark.integration


@pytest.fixture
def dsn(monkeypatch):
    value = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if not value:
        pytest.skip("requires the migrated test database (ROBOTHOR_TEST_DB_DSN)")
    from robothor.db.connection import get_connection

    # The engine unit conftest stubs the effect store out; this suite uses the
    # real one, on the same test database the DAL writes to.
    monkeypatch.setattr(effects, "get_connection", get_connection)
    return value


@pytest.fixture
def tenant(dsn):
    name = "outcome-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s)", (name, name))
    return name


def _context(tenant: str) -> ExecutionContext:
    # A new request each time: the agent's later call, not a retry of this one.
    return ExecutionContext(tenant, "service:main", str(uuid4()))


async def _create(ctx: ExecutionContext, run: str, args: dict, tool: str = "create_task"):
    token = active_context.set(ctx)
    try:
        return await dispatch._execute_tool(
            tool,
            args,
            agent_id="main",
            run_id=run,
            tenant_id=ctx.tenant_id,
            user_id=ctx.principal_id,
            user_role="service",
        )
    finally:
        active_context.reset(token)


def _rows(dsn: str, sql: str, *params):
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _state(dsn: str, effect_id: str) -> str:
    return _rows(dsn, "SELECT state FROM agent_runtime_effects WHERE id=%s", effect_id)[0][0]


def _uncertain(
    ctx: ExecutionContext, run: str, tool: str, args: dict, *, keyed: bool = True
) -> str:
    """An attempt whose run ended without an answer: dispatched, then uncertain.

    ``keyed``: the engine's DAL path recorded that its write is keyed and
    locked before the write began (what a cross-tenant or adapter-routed call
    never does).
    """
    from robothor.db import effect_writes
    from robothor.db.connection import get_connection, tenant_scope

    record = effects.begin(ctx, run, "main", tool, args)
    assert effects.mark_dispatched(ctx, record["id"], run)
    if keyed:
        with tenant_scope(ctx.tenant_id), get_connection() as conn, conn.cursor() as cur:
            assert effect_writes.mark_keyed(cur, ctx.tenant_id, record["id"])
    assert effects.finish(ctx, record["id"], run, uncertain=True)
    return str(record["id"])


# ─── A create that certainly failed ───────────────────────────────────


async def test_a_failed_insert_settles_not_applied_and_the_next_create_goes_ahead(dsn, tenant):
    run = str(uuid4())
    # A foreign key the database rejects: the statement fails, nothing commits.
    failed = await _create(_context(tenant), run, {"title": "Refused", "personId": str(uuid4())})
    assert failed["applied"] is False and failed["outcome_unknown"] is False, failed
    (effect,) = _rows(dsn, "SELECT id,state FROM agent_runtime_effects WHERE tenant_id=%s", tenant)
    assert effect[1] == "not_applied"

    created = await _create(_context(tenant), run, {"title": "Next"})
    assert created.get("id") and not created.get("error"), created
    assert _rows(dsn, "SELECT title FROM crm_tasks WHERE tenant_id=%s", tenant) == [("Next",)]


async def test_a_failed_note_insert_settles_not_applied(dsn, tenant):
    run = str(uuid4())
    failed = await _create(
        _context(tenant),
        run,
        {"title": "Refused", "body": "x", "personId": str(uuid4())},
        tool="create_note",
    )
    assert failed["applied"] is False and failed["outcome_unknown"] is False, failed
    created = await _create(
        _context(tenant), run, {"title": "Next", "body": "y"}, tool="create_note"
    )
    assert created.get("id") and not created.get("error"), created


def test_a_lost_commit_stays_unknown(dsn, tenant):
    """The one case that really is unknown: the connection lost at commit."""
    from robothor.crm import dal

    class LostAtCommit:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def commit(self):
            raise psycopg2.OperationalError("synthetic connection loss at commit")

    real = dal.get_connection

    @contextmanager
    def connect():
        with real() as conn:
            yield LostAtCommit(conn)

    original, dal.get_connection = dal.get_connection, connect
    try:
        assert dal.create_task(title="Lost", tenant_id=tenant) is None
    finally:
        dal.get_connection = original


# ─── The read-back settles a missing row ──────────────────────────────


@pytest.mark.parametrize(
    ("tool", "args", "recovery"),
    [
        ("create_task", {"title": "Never written"}, task_recovery),
        ("create_note", {"title": "Never written", "body": "x"}, note_recovery),
    ],
)
async def test_the_sweep_settles_a_missing_row_as_not_applied(dsn, tenant, tool, args, recovery):
    ctx = _context(tenant)
    effect_id = _uncertain(ctx, str(uuid4()), tool, args)
    with pytest.raises(effects.EffectPendingError):
        effects.begin(_context(tenant), str(uuid4()), "main", tool, {**args, "title": "Other"})

    recovery.sweep(tenant)

    assert _state(dsn, effect_id) == "not_applied"
    created = await _create(_context(tenant), str(uuid4()), {**args, "title": "Next"}, tool)
    assert created.get("id") and not created.get("error"), created


@pytest.mark.parametrize(
    ("tool", "recovery"), [("create_task", task_recovery), ("create_note", note_recovery)]
)
def test_absence_is_not_settled_without_the_keyed_write_record(dsn, tenant, tool, recovery):
    """A cross-tenant or adapter-routed call is journalled under the same tool
    but writes elsewhere and takes no lock: a missing local row proves nothing."""
    ctx = _context(tenant)
    effect_id = _uncertain(
        ctx, str(uuid4()), tool, {"title": "Elsewhere", "body": "x"}, keyed=False
    )
    recovery.sweep(tenant)
    assert _state(dsn, effect_id) == "uncertain"


def test_a_direct_create_task_failure_keeps_returning_none(dsn, tenant):
    """Callers outside the engine test the result for truth."""
    from robothor.crm import dal

    assert dal.create_task(title="Refused", person_id=str(uuid4()), tenant_id=tenant) is None
    assert (
        dal.create_note(title="Refused", body="x", person_id=str(uuid4()), tenant_id=tenant) is None
    )


@pytest.mark.parametrize("tool", ["create_task", "create_note"])
def test_a_write_reaching_the_dal_after_its_run_ended_still_lands(dsn, tenant, tool):
    """The run timed out and the sweep made the attempt uncertain before the
    worker reached the DAL: the write still goes ahead and is confirmed, rather
    than being refused and leaving an attempt nothing can settle."""
    from robothor.crm import dal

    ctx, run = _context(tenant), str(uuid4())
    record = effects.begin(ctx, run, "main", tool, {"title": "Late worker", "body": "x"})
    assert effects.mark_dispatched(ctx, record["id"], run)
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_runtime_effects SET state='uncertain' WHERE id=%s", (record["id"],)
        )
    effect_id = str(record["id"])
    if tool == "create_task":
        written = dal.create_task(
            title="Late worker", tenant_id=tenant, task_id=effect_id, effect_id=effect_id
        )
        task_recovery.sweep(tenant)
    else:
        written = dal.create_note(
            title="Late worker", body="x", tenant_id=tenant, note_id=effect_id, effect_id=effect_id
        )
        note_recovery.sweep(tenant)
    assert written == effect_id, written
    assert _state(dsn, effect_id) == "confirmed"


def test_a_write_arriving_after_settlement_is_refused(dsn, tenant):
    from robothor.crm import dal

    ctx = _context(tenant)
    effect_id = _uncertain(ctx, str(uuid4()), "create_task", {"title": "Late"})
    task_recovery.sweep(tenant)
    assert _state(dsn, effect_id) == "not_applied"

    late = dal.create_task(title="Late", tenant_id=tenant, task_id=effect_id, effect_id=effect_id)
    assert isinstance(late, dict) and late["applied"] is False, late
    assert _rows(dsn, "SELECT id FROM crm_tasks WHERE id=%s", effect_id) == []
    assert _state(dsn, effect_id) == "not_applied"


@pytest.mark.parametrize(
    ("tool", "table", "recovery"),
    [("create_task", "crm_tasks", task_recovery), ("create_note", "crm_notes", note_recovery)],
)
def test_a_created_then_soft_deleted_row_settles_applied(dsn, tenant, tool, table, recovery):
    ctx = _context(tenant)
    effect_id = _uncertain(ctx, str(uuid4()), tool, {"title": "Gone later", "body": "x"})
    _rows(
        dsn,
        f"INSERT INTO {table}(id,tenant_id,title,deleted_at) VALUES (%s,%s,'Gone later',now()) "  # noqa: S608
        "RETURNING id",
        effect_id,
        tenant,
    )
    recovery.sweep(tenant)
    assert _state(dsn, effect_id) == "confirmed"


# ─── A create that landed is not repeated ─────────────────────────────


async def test_a_landed_create_whose_answer_was_lost_is_not_repeated(dsn, tenant, monkeypatch):
    from robothor.crm import dal

    commits = []

    class LostAcknowledgement:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def commit(self):
            self.conn.commit()
            commits.append(True)
            raise OSError("synthetic response loss after the database committed")

    real = dal.get_connection

    @contextmanager
    def connect():
        with real() as conn:
            yield LostAcknowledgement(conn)

    monkeypatch.setattr(dal, "get_connection", connect)
    ctx, run = _context(tenant), str(uuid4())
    first = await _create(ctx, run, {"title": "Once"})
    again = await _create(ctx, run, {"title": "Once"})
    task_recovery.sweep(tenant)
    assert first["effect_id"] == again["effect_id"]
    assert len(commits) == 1
    assert _rows(dsn, "SELECT count(*) FROM crm_tasks WHERE tenant_id=%s", tenant) == [(1,)]
    assert _state(dsn, first["effect_id"]) == "confirmed"


# ─── Concurrency: an insert still in flight ───────────────────────────


def _wait_for(predicate, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.05)


async def test_an_insert_in_flight_is_never_settled_as_not_applied(dsn, tenant):
    blocker = psycopg2.connect(dsn)
    try:
        with blocker.cursor() as cur:
            # The insert below waits on this lock: a slow write, still running.
            cur.execute("LOCK TABLE crm_tasks IN SHARE ROW EXCLUSIVE MODE")
        ctx = _context(tenant)
        call = asyncio.create_task(_create(ctx, str(uuid4()), {"title": "Slow"}))

        def waiting() -> bool:
            return bool(
                _rows(
                    dsn,
                    "SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' "
                    "AND query ILIKE '%%INSERT INTO crm_tasks%%'",
                )
            )

        await asyncio.to_thread(_wait_for, waiting)
        # The run ends (timeout or stop) while the insert is still in flight.
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        (effect_id,) = _rows(
            dsn, "SELECT id FROM agent_runtime_effects WHERE tenant_id=%s", tenant
        )[0]
        await asyncio.to_thread(_wait_for, lambda: _state(dsn, effect_id) == "uncertain")

        await asyncio.to_thread(task_recovery.sweep, tenant)
        assert _state(dsn, effect_id) == "uncertain"
    finally:
        blocker.rollback()
        blocker.close()

    # The slow insert lands; the read-back then confirms it, exactly once.
    await asyncio.to_thread(
        _wait_for,
        lambda: _rows(dsn, "SELECT 1 FROM crm_tasks WHERE id=%s", effect_id) != [],
    )
    await asyncio.to_thread(task_recovery.sweep, tenant)
    assert _state(dsn, effect_id) == "confirmed"
    assert _rows(dsn, "SELECT count(*) FROM crm_tasks WHERE tenant_id=%s", tenant) == [(1,)]
