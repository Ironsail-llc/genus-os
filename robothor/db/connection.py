"""
Single connection factory with pooling for PostgreSQL.

Replaces 8+ duplicate DB_CONFIG dicts scattered across the codebase.
Uses psycopg2 connection pooling for thread safety.

Usage:
    from robothor.db import get_connection

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import psycopg2
import psycopg2.pool

from robothor.config import get_config

if TYPE_CHECKING:
    from collections.abc import Generator

logger = logging.getLogger(__name__)

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()


class DatabaseGuardError(RuntimeError):
    """Raised when pytest is about to touch a non-test database.

    A distinct type, deliberately: both benchmark writers wrap their INSERT in
    ``except Exception: logger.warning(...)`` so that a reporting hiccup cannot
    fail a passing run. That best-effort handler would swallow a plain
    ``RuntimeError`` and downgrade "this row is landing in production" to a log
    line nobody reads. Those call sites re-raise *this* type specifically.

    Subclasses ``RuntimeError`` so existing ``pytest.raises(RuntimeError)``
    call sites keep working.
    """


def in_pytest() -> bool:
    """Whether this process is running under pytest.

    Broader than the ``PYTEST_CURRENT_TEST`` check in
    :func:`assert_test_database`, which is set only during a test's
    setup/call/teardown — it is absent during collection, during
    session-scoped fixture setup, and in threads that outlive a test. Those
    are exactly the windows a stray module-level write slips through.

    ``PYTEST_VERSION`` (pytest >= 8.1) covers the whole session; the
    ``sys.modules`` probe covers older pytest and any exotic invocation. No
    production entry point imports pytest, so the probe cannot fire live.
    """
    return (
        "PYTEST_CURRENT_TEST" in os.environ
        or "PYTEST_VERSION" in os.environ
        or "pytest" in sys.modules
    )


def connection_database_name(conn: Any) -> str:
    """The database a live connection would actually write to.

    Authoritative in a way the resolved config is not: ``get_pool()`` checks
    the configured name only when it *creates* the pool, so a pool warmed
    before the guard was in force is reused forever pointing wherever it was
    built. Asking the connection itself closes that hole. Falls back to the
    configured name when the object cannot report a DSN — an unknown
    destination must never read as safe.
    """
    try:
        name = conn.get_dsn_parameters().get("dbname")
    except Exception:
        name = None
    if name:
        return str(name)
    return get_config().db.name


def assert_test_database_write(name: str, table: str) -> None:
    """Refuse to write ``table`` into a non-test database from inside pytest.

    Belt-and-braces with :func:`assert_test_database`, applied at the moment of
    the write rather than at pool creation, and using the broader
    :func:`in_pytest` detection.

    This exists because 709 synthetic ``benchmark_results`` rows accumulated in
    the production table between 2026-05-11 and 2026-08-19 — written by the
    benchmark unit tests, whose isolation fixture patched the wrong module. The
    goal metric and the Telegram ``/goals`` command read the *latest* row for an
    agent with no suite filter, so a test row set an agent's displayed score to
    100% against a real 64% for about 15 hours.

    Outside pytest this is a no-op. A non-``*_test`` name can be explicitly
    allowed via ``ROBOTHOR_TEST_DB_ALLOW`` (the release gate legitimately runs
    integration tests against ``robothor_release_gate``).
    """
    if not in_pytest():
        return
    if name.endswith("_test") or name == os.environ.get("ROBOTHOR_TEST_DB_ALLOW", ""):
        return
    raise DatabaseGuardError(
        f"Refusing to INSERT into {table} on database {name!r} from inside pytest — "
        f"{name!r} is not a *_test database, and synthetic rows written there are "
        "indistinguishable from real ones to every reader downstream. Point "
        "ROBOTHOR_DB_NAME at a *_test database, patch "
        "robothor.db.connection.get_connection in your test (patching a re-export "
        "such as robothor.crm.dal.get_connection does NOT intercept it), or set "
        f"ROBOTHOR_TEST_DB_ALLOW={name} to explicitly allow this exact database."
    )


def assert_test_database(name: str) -> None:
    """Refuse to touch a non-test database from inside pytest.

    A plain local ``pytest`` run used to resolve the production database
    (``robothor_memory``) and every fire-and-forget persistence path — chat
    exchange saves, tool-call audit logs, model-breaker escalations — landed in
    prod. The root conftest now pins ``ROBOTHOR_DB_NAME=robothor_test``; this
    guard is the backstop that turns any remaining misconfiguration into a
    crisp hard failure instead of silent production writes.

    Outside pytest this is a no-op. A non-``*_test`` name can be explicitly
    allowed via ``ROBOTHOR_TEST_DB_ALLOW`` (the release gate legitimately runs
    integration tests against ``robothor_release_gate``).
    """
    if "PYTEST_CURRENT_TEST" not in os.environ:
        return
    if name.endswith("_test") or name == os.environ.get("ROBOTHOR_TEST_DB_ALLOW", ""):
        return
    raise DatabaseGuardError(
        f"Refusing to open a database connection to {name!r} from inside pytest — "
        "tests must never touch a production database. Set ROBOTHOR_DB_NAME to a "
        "*_test database, or set ROBOTHOR_TEST_DB_ALLOW to this exact name to "
        "explicitly allow it."
    )


def get_pool(minconn: int = 2, maxconn: int = 30) -> psycopg2.pool.ThreadedConnectionPool:
    """Get or create the connection pool."""
    global _pool
    if _pool is not None and not _pool.closed:
        return _pool

    with _pool_lock:
        if _pool is not None and not _pool.closed:
            return _pool

        cfg = get_config().db
        assert_test_database(cfg.name)
        logger.info(
            "Creating connection pool: %s@%s:%s/%s (min=%d, max=%d)",
            cfg.user,
            cfg.host,
            cfg.port,
            cfg.name,
            minconn,
            maxconn,
        )
        try:
            _pool = psycopg2.pool.ThreadedConnectionPool(
                minconn=minconn,
                maxconn=maxconn,
                connect_timeout=int(os.environ.get("ROBOTHOR_DB_CONNECT_TIMEOUT", "5")),
                **cfg.dict,
            )
        except psycopg2.OperationalError as e:
            raise ConnectionError(
                f"Cannot connect to PostgreSQL at {cfg.host}:{cfg.port}/{cfg.name}: {e}\n"
                f"Check ROBOTHOR_DB_* environment variables and ensure PostgreSQL is running."
            ) from e
        return _pool


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _rls_enabled() -> bool:
    """Whether connections should scope themselves to a tenant via RLS.

    Off by default: migration 081 leaves the policy permissive when
    ``app.tenant_id`` is unset, so nothing changes until this is turned on.
    """
    return _env_flag("ROBOTHOR_RLS_ENABLED")


# One-shot latch: warn once per process, not on every pooled connection.
_warned_superuser = False


# Per-context tenant override. The process-level ``ROBOTHOR_TENANT_ID`` is the
# right shape for a whole service (the memory eval unit sets it), but the
# benchmark harness needs to run ONE sub-agent against the sandbox tenant
# inside the engine process, while everything else keeps the instance's tenant.
# A ContextVar is per-asyncio-task and survives ``asyncio.to_thread`` (which
# copies the calling context), so a scoped sub-run cannot bleed into a
# concurrent production run.
_tenant_override: ContextVar[str | None] = ContextVar("db_tenant_override", default=None)

#: The override value :func:`unbound_scope` sets. Not a tenant id: a NUL byte
#: cannot appear in a Postgres text value, so no real tenant can collide with it.
_UNBOUND = "\x00unbound"


def effective_tenant() -> str:
    """The tenant this context's connections bind to. Override, then env.

    Inside :func:`unbound_scope` this is ``""`` — the permissive branch of the
    migration-081 policy.
    """
    override = _tenant_override.get()
    if override == _UNBOUND:
        return ""
    if override:
        return override
    return process_tenant()


def process_tenant() -> str:
    """The tenant this process runs as, from its environment: ``ROBOTHOR_TENANT_ID``,
    else ``ROBOTHOR_DEFAULT_TENANT``, else ``""``. No context override applies."""
    return os.environ.get("ROBOTHOR_TENANT_ID", "") or os.environ.get("ROBOTHOR_DEFAULT_TENANT", "")


@contextmanager
def tenant_scope(tenant_id: str) -> Generator[None, None, None]:
    """Bind connections taken inside this block to ``tenant_id`` for RLS.

    Only affects connections checked out *inside* the block: ``get_connection``
    applies the scope at checkout. A connection already held stays on its
    original binding.
    """
    token = _tenant_override.set(tenant_id or None)
    try:
        yield
    finally:
        _tenant_override.reset(token)


def current_tenant_scope() -> str | None:
    """The tenant bound by an enclosing :func:`tenant_scope`, or None.

    Callers that create a record inside a scope need this: writing a row under a
    different tenant than the connection is bound to is refused by the RLS
    ``WITH CHECK``, and the refusal surfaces as an opaque InsufficientPrivilege
    at INSERT time rather than at the point the wrong tenant was chosen.

    ``None`` inside :func:`unbound_scope` too: it binds no tenant, so a caller
    that defaults a tenant from the scope falls back to its own default rather
    than writing under a sentinel.
    """
    override = _tenant_override.get()
    if override == _UNBOUND:
        return None
    return override


#: pgvector walks the hnsw graph BEFORE applying WHERE predicates, so a
#: filtered vector search spends its LIMIT on candidates that are then thrown
#: away. On 2026-08-27 a tenant holding 220 of 29,551 active facts got 12 rows
#: for a LIMIT of 20 while the largest tenant got all 20 -- recall degraded in
#: proportion to tenant size, and invisibly, because a short result set is
#: indistinguishable from a sparse corpus.
#:
#: `relaxed_order` rather than `strict_order`: this engine re-ranks ANN
#: candidates through RRF and a cross-encoder, so exact index ordering is
#: discarded downstream and paying to preserve it buys nothing.
ANN_ITERATIVE_SCAN_MODE = "relaxed_order"


def _apply_ann_scan_mode(conn: object) -> None:
    """Ask pgvector to keep scanning until a filtered LIMIT is satisfied.

    Best-effort: pgvector < 0.8 has no such GUC, and a vector-search tuning
    knob must never be able to fail a database checkout.
    """
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(f"SET hnsw.iterative_scan = {ANN_ITERATIVE_SCAN_MODE}")
    except Exception as exc:  # noqa: BLE001 -- tuning must not break the pool
        logger.debug("could not set hnsw.iterative_scan: %s", exc)


def _warn_once_about_a_superuser_connection(conn: psycopg2.extensions.connection) -> None:
    """Say so when this connection has no tenant isolation at all.

    A Postgres superuser bypasses row-level security **unconditionally**:
    ``ENABLE`` and ``FORCE`` are both ignored. So a superuser connection with
    ``ROBOTHOR_RLS_ENABLED`` set is not "RLS on", it is RLS off with a flag
    that says on — strictly worse than off, because the operator believes they
    have isolation.

    And with the flag UNSET it is no better. ``FORCE ROW LEVEL SECURITY`` is a
    property of the TABLE; the migrations apply it whatever the app flag says,
    and a superuser walks through it either way. That is why this probe runs
    before ``_apply_tenant_scope``'s ``if not _rls_enabled()`` early return
    rather than after it: the flag is off by default, so gating the detector on
    it meant the single-box install it was written for — where ``config.py``
    resolves ``ROBOTHOR_DB_USER`` and then falls back to ``$USER``, usually an
    admin — was exactly the one install that never ran it.

    Once per process, and never fatal: it must not be able to take the instance
    down, only to stop it lying about its isolation.
    """
    global _warned_superuser
    if _warned_superuser:
        return
    _warned_superuser = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001 -- a probe must never break the pool
        logger.debug("could not determine whether this connection is a superuser: %s", exc)
        return
    if not (row and row[0]):
        return
    logger.error(
        "NO TENANT ISOLATION: this connection is a SUPERUSER, which bypasses "
        "row-level security unconditionally — FORCE ROW LEVEL SECURITY included, "
        "because that is a property of the table and not of ROBOTHOR_RLS_ENABLED "
        "(currently %s). Set ROBOTHOR_DB_USER=robothor_app (migration 082) "
        "— see docs/runbooks/TENANT_RLS.md.",
        "set, which does not help on its own"
        if _rls_enabled()
        else "unset, which does not help either",
    )


def _apply_tenant_scope(conn: psycopg2.extensions.connection) -> None:
    """Bind this connection to the current tenant for RLS.

    Postgres then refuses to serve another tenant's rows *at the database*, so a
    DAL that forgets its WHERE clause — the bridge's crm_dal.py has zero tenant
    predicates — cannot leak across tenants.

    The scope is applied whenever a checkout's tenant differs from the one the
    connection's session carries, including when there is no tenant to bind:
    ``set_config`` is session-level, so a pooled connection that was last used
    inside a ``tenant_scope`` block would otherwise carry that binding into the
    next borrower and silently empty its result set. Writing an empty string
    restores the policy's permissive branch, which is exactly the pre-scope
    behaviour. :func:`_apply_session_settings` decides when.

    Inert while the app connects as a SUPERUSER: superusers bypass RLS
    unconditionally. Migration 082 creates the non-superuser ``robothor_app``
    role the engine should connect as. See docs/runbooks/TENANT_RLS.md.
    """
    # BEFORE the early return, not after it. This probe used to sit inside the
    # `_rls_enabled()` branch, which put the one detector built to catch a
    # bypass behind the very flag that is off by default — so the single-box
    # install it exists for never ran it.
    _warn_once_about_a_superuser_connection(conn)
    if not _rls_enabled():
        return
    tenant = effective_tenant()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
    except Exception as exc:
        # Fail loudly: a connection that silently forgets its tenant scope has
        # no isolation at all.
        logger.error("could not bind connection to tenant %s for RLS: %s", tenant, exc)
        raise


_RLS_WIDENING_DOC = """The platform's two deliberate RLS widenings, documented once.

Both take the permissive branch of the migration-081 policy (an empty
``app.tenant_id``), so a query inside either can read every tenant's rows.
Neither is a convenience; each is pinned to its callers by a grep test, and
a new caller reds that test on purpose.

``read_every_tenant_in_transaction(conn)`` — THIS TRANSACTION, on a
connection already checked out.
    ``set_config(..., is_local => true)``, so the relaxation reverts on
    commit or rollback and a pooled connection cannot carry it to the next
    borrower. Refuses an autocommit connection, where it would revert before
    the next statement. Pinned to its callers by
    ``test_benchmark_decontamination.py::
    TestTheRlsWideningCallersArePinned``. Three are the benchmark **audit and
    spend** queries ``analytics._benchmark_spend``,
    ``analytics.get_fleet_health`` and ``tracking.get_agent_stats``. Two are
    the operator-only account move, ``accounts.move_account`` and its lookup
    ``accounts.accounts_for_email`` (``genus tenant move-account``), which by
    definition reads one tenant and writes another. One is the operator-only
    workload move, ``tenancy.move_workload.move_workload`` (``genus tenant
    move-workload``), for the same reason. One is the tool-outage detector,
    ``detectors.check_tool_outage``: ``agent_tool_events`` has no tenant
    column, and it reads ``agent_runs`` only to drop benchmark-sandbox runs,
    so a production-bound read would miss exactly the rows it must exclude.
    From
    2026-09-13 every graded task run executes as the ``benchmark-sandbox``
    tenant, so a query bound to the owning tenant cannot see the fleet's own
    benchmark traffic at all — ``/costs`` reported ``benchmark_cost_usd =
    0.0`` and the decontamination rollout's observe rung went silent.
    The daily retention sweep widens only batches of expired run details so
    tenants without their own engine still have those rows pruned. Root-only
    audit readers and operator reports keep their appliance-wide guardrail
    view. Flag verdicts and audits widen only for guardrail events and run
    evidence. The audit and soak report restore the process scope before
    querying run probes and outcomes. All other sources retain their scope.
    Changing the WHERE clause alone cannot widen a read because RLS filters
    rows before the predicate is reached. Use this helper only for a query
    already restricted to rows no tenant owns in the ordinary sense, or for
    an operator action or maintenance sweep that must span tenants. Deliberately
    not suppressed on error: a query that believes it can see every tenant and
    cannot returns a wrong number silently.

``with unbound_scope():`` — every connection CHECKED OUT inside the block.
    Sets this context's tenant override to an "unbound" sentinel, so
    ``_apply_tenant_scope`` binds ``app.tenant_id = ''`` at checkout (a
    session-level setting, re-applied by the next checkout, so the pool is
    safe for the same reason it is after any ``tenant_scope``). It overrides
    an enclosing ``tenant_scope`` — which is the point: the bridge binds every
    authenticated request to its token's tenant, and a sign-in has to find an
    account before anyone knows which tenant it is in. ``(idp_issuer,
    idp_subject)`` is unique platform-wide, so a lookup bound to the default
    tenant misses a child tenant's account, ``jit_provision`` then INSERTs a
    duplicate, and sign-in 500s on a UniqueViolation. Pinned by
    ``tests/test_unbound_scope_callers.py`` to the sign-in paths only: the
    bridge's ``/api/auth`` sso, login, refresh, logout and switch-tenant
    routes, and ``accounts.get_account_by_idp``, ``jit_provision``,
    ``rotate_session`` and ``login_account_for_email`` (password
    sign-in for an account in any tenant). ``current_tenant_scope()`` reports ``None``
    inside it, so nothing that defaults a tenant from the scope writes under
    the sentinel.

Both are no-ops while ``ROBOTHOR_RLS_ENABLED`` is unset, and both are inert
for a SUPERUSER connection, which bypasses RLS anyway.
"""


@contextmanager
def unbound_scope() -> Generator[None, None, None]:
    token = _tenant_override.set(_UNBOUND)
    try:
        yield
    finally:
        _tenant_override.reset(token)


def read_every_tenant_in_transaction(conn: psycopg2.extensions.connection) -> None:
    if not _rls_enabled():
        return
    if getattr(conn, "autocommit", False):
        # Each statement is its own transaction, so a transaction-local setting
        # reverts before the next one runs. Refuse rather than pretend.
        raise RuntimeError(
            "read_every_tenant_in_transaction requires a transactional "
            "connection; on autocommit the relaxation reverts immediately"
        )
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('app.tenant_id', '', true)")


#: What each pooled connection's SESSION currently carries, as applied by
#: :func:`_apply_session_settings`: ``{"ann": mode, "tenant": tenant}``. Keyed
#: weakly by the connection object, so a connection the pool closes and drops
#: takes its entry with it and a new connection always starts unknown.
#:
#: This assumes the session outlives a transaction: the platform must talk to
#: PostgreSQL directly or through a session-mode pooler, never a
#: transaction-mode one (``genus doctor``'s ``db.session_settings`` checks it).
_session_memo: weakref.WeakKeyDictionary[Any, dict[str, str]] = weakref.WeakKeyDictionary()
_session_memo_lock = threading.Lock()


def _forget_session(conn: object) -> None:
    with _session_memo_lock:
        _session_memo.pop(conn, None)


def _apply_session_settings(conn: psycopg2.extensions.connection) -> None:
    """Bring this connection's session to the current tenant and scan mode.

    Runs with the connection in autocommit, so the settings are committed on
    their own and a rollback of the caller's transaction cannot silently undo
    them behind the memo. Each setting is sent only when the memo says the
    session carries something else -- in particular a connection last used
    by a different tenant ALWAYS re-runs ``set_config``.
    """
    with _session_memo_lock:
        known = dict(_session_memo.get(conn, {}))

    _warn_once_about_a_superuser_connection(conn)
    if _rls_enabled():
        tenant = effective_tenant()
        if known.get("tenant") != tenant:
            # Forget first: if the bind fails the connection's state is unknown.
            _forget_session(conn)
            _apply_tenant_scope(conn)
            known["tenant"] = tenant
    if known.get("ann") != ANN_ITERATIVE_SCAN_MODE:
        # Best-effort; remembered either way so an older pgvector does not
        # pay a failing statement on every checkout.
        _apply_ann_scan_mode(conn)
        known["ann"] = ANN_ITERATIVE_SCAN_MODE

    with _session_memo_lock:
        _session_memo[conn] = known


unbound_scope.__doc__ = _RLS_WIDENING_DOC
read_every_tenant_in_transaction.__doc__ = _RLS_WIDENING_DOC


#: Set by :func:`read_only_scope`; read by :func:`get_connection` at checkout.
_read_only: ContextVar[bool] = ContextVar("db_read_only", default=False)


@contextmanager
def read_only_scope() -> Generator[None, None, None]:
    """Every connection checked out inside this block refuses to write.

    For a command that promises to change nothing (the memory replay dry run):
    ``get_connection`` sets ``default_transaction_read_only`` on the session at
    checkout and clears it before the connection goes back to the pool, so a
    write that slips in raises ``ReadOnlySqlTransaction`` instead of landing.
    A ContextVar, like :func:`tenant_scope`: it follows ``asyncio.to_thread``
    and tasks started inside the block, and nothing outside it.
    """
    token = _read_only.set(True)
    try:
        yield
    finally:
        _read_only.reset(token)


def read_only_active() -> bool:
    """Whether connections checked out here are read-only (:func:`read_only_scope`)."""
    return _read_only.get()


def _set_read_only(conn: psycopg2.extensions.connection, on: bool) -> None:
    """Session-level read-only switch; the connection must be in autocommit."""
    with conn.cursor() as cur:
        cur.execute(f"SET default_transaction_read_only = {'on' if on else 'off'}")


@contextmanager
def get_connection(
    autocommit: bool = False,
    read_only: bool = False,
) -> Generator[psycopg2.extensions.connection, None, None]:
    """Get a connection from the pool.

    Usage:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        # Connection is returned to pool automatically.
        # On exception, transaction is rolled back.

    ``read_only=True`` declares that the block only reads. It then runs
    without a transaction (no BEGIN, no COMMIT), so each statement sees its
    own snapshot and any write it did make would commit at once.

    ``pool.getconn()`` runs in the caller's thread. It never waits for a
    connection to come free -- psycopg2 raises ``PoolError`` at once when the
    pool is exhausted. Opening a NEW connection holds the pool lock and is
    bounded by libpq's ``connect_timeout`` (``ROBOTHOR_DB_CONNECT_TIMEOUT``;
    0 means wait forever), so against a database that silently drops packets
    checkouts that must open a connection queue behind each other, the k-th
    waiting up to about k times ``connect_timeout``. Checkouts served from
    idle pooled connections are unaffected once the lock is free.
    """
    pool = get_pool()
    try:
        conn = pool.getconn()
    except Exception as exc:
        raise ConnectionError("Failed to acquire DB connection from pool") from exc

    transactional = not (autocommit or read_only)
    refuse_writes = _read_only.get()
    discard = False
    try:
        conn.autocommit = True
        _apply_session_settings(conn)
        if refuse_writes:
            _set_read_only(conn, True)
        if transactional:
            conn.autocommit = False
        yield conn
        if transactional:
            conn.commit()
    except BaseException:
        if transactional and not conn.closed:
            conn.rollback()
        raise
    finally:
        try:
            if conn.closed:
                _forget_session(conn)
            elif refuse_writes:
                discard = not _clear_read_only(conn)
            elif conn.autocommit:
                conn.autocommit = False
        finally:
            if discard:
                pool.putconn(conn, close=True)
            else:
                pool.putconn(conn)


def _clear_read_only(conn: psycopg2.extensions.connection) -> bool:
    """Make a read-only session writable again before it goes back to the pool.

    False when that failed: the caller then closes the connection rather than
    hand a read-only session to the next borrower.
    """
    try:
        if conn.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
            conn.rollback()
        conn.autocommit = True
        _set_read_only(conn, False)
        conn.autocommit = False
        return True
    except Exception as exc:  # noqa: BLE001 - the connection is closed instead
        logger.warning("could not clear the read-only session; closing it: %s", exc)
        _forget_session(conn)
        return False


def release_connection(conn: psycopg2.extensions.connection) -> None:
    """Return a connection to the pool (for manual management)."""
    pool = get_pool()
    pool.putconn(conn)


def close_pool() -> None:
    """Close all connections in the pool."""
    global _pool
    if _pool is not None:
        _pool.closeall()
        _pool = None
    with _session_memo_lock:
        _session_memo.clear()
