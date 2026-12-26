"""
Root-level shared test fixtures.

Inherited by engine, health, and any other test suites that run from the
repo root.  Bridge tests run from their own rootdir and are unaffected.

Integration fixtures (db_conn, db_cursor, mock_get_connection) are re-exported
from tests/conftest_integration.py so any test marked @pytest.mark.integration
can request them by name without per-suite duplication.
"""

from __future__ import annotations

import os as _os

# Pin DEFAULT_TENANT before any robothor import — the value is captured by
# function-default kwargs at dal.py import time.
import pytest

_os.environ["ROBOTHOR_DEFAULT_TENANT"] = "default"

# Which part of the suite this process runs (see pytest_collection_modifyitems).
# Taken out of the environment so a pytest that a test starts runs whole.
_TEST_PART = _os.environ.pop("CI_TEST_PART", None)

# Pin the event bus to a test Redis namespace before any robothor import
# resolves it. The platform default is PRODUCTION (db 0), so a plain `pytest`
# run used to XADD synthetic events onto live streams that the engine consumes
# as genuine hooks. setdefault keeps an explicit REDIS_URL authoritative.
# robothor/events/bus.py additionally hard-fails inside pytest when the
# resolved namespace is not on the test allowlist — see assert_test_event_bus(),
# which mirrors assert_test_database() in robothor/db/connection.py.
_os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")

# Pin the database to the test DB before any robothor import resolves config.
# The platform default is the PRODUCTION name (robothor_memory), so a plain
# `pytest` run used to write chat sessions, audit rows, and guardrail
# escalations straight into prod. setdefault keeps CI's explicit
# ROBOTHOR_DB_NAME (robothor_test / robothor_release_gate) authoritative.
# robothor/db/connection.py additionally hard-fails inside pytest when the
# resolved name is not a *_test database — see assert_test_database().
_os.environ.setdefault("ROBOTHOR_DB_NAME", "robothor_test")

import contextlib  # noqa: E402
import uuid  # noqa: E402
import zlib  # noqa: E402

# Bridge tests are run from crm/bridge/ as their own rootdir; the tests
# package isn't on their sys.path. Integration fixtures are optional there,
# so only import when the tests package is resolvable.
# ImportError when fixtures aren't on sys.path (bridge tests have their own rootdir).
# OSError when an unrelated installed `tests` package shadows ours and pulls in torch
# whose DLL fails to load on this host. In both cases the integration fixtures are
# genuinely unavailable, which is the same outcome — stated with `suppress` rather
# than a bare `except: pass`, which is the shape every inert control shares.
with contextlib.suppress(Exception):
    from tests.conftest_integration import (  # noqa: E402, F401 — pytest-discovered fixtures
        _install_session_patch,
        db_conn,
        db_cursor,
        db_dsn,
        mock_get_connection,
        redis_client,
        redis_url,
        scratch_db,
    )


def pytest_collection_modifyitems(config, items) -> None:
    """Keep one part of the suite when ``CI_TEST_PART`` is ``n/total``.

    CI runs the parts on separate machines. The part comes from the test's name
    without its parameters, so every machine agrees on it and a parameter whose
    text varies between processes cannot make a test fall between two parts.
    """
    if not _TEST_PART:
        return
    number, _, total = _TEST_PART.partition("/")
    if not (number.isdigit() and total.isdigit() and 1 <= int(number) <= int(total)):
        raise pytest.UsageError(f"CI_TEST_PART must be n/total, got {_TEST_PART!r}")
    keep, drop = [], []
    for item in items:
        name = item.nodeid.split("[", 1)[0]
        mine = zlib.crc32(name.encode()) % int(total) == int(number) - 1
        (keep if mine else drop).append(item)
    config.hook.pytest_deselected(items=drop)
    items[:] = keep


@pytest.fixture
def test_prefix():
    """Unique prefix for test isolation."""
    return f"test_{uuid.uuid4().hex[:8]}"


@pytest.fixture
def clean_env(monkeypatch):
    """Remove common env vars that leak between tests."""
    for key in [
        "ROBOTHOR_DB_HOST",
        "ROBOTHOR_DB_PORT",
        "ROBOTHOR_DB_NAME",
        "ROBOTHOR_DB_USER",
        "ROBOTHOR_DB_PASSWORD",
    ]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _hermetic_env() -> object:
    """Snapshot os.environ around every test, and restore it afterwards.

    The suite must not depend on the machine it runs on, and one test must not be
    able to reconfigure the next.

    This is not hypothetical. ``robothor.cli.main()`` calls ``load_instance_env()``,
    which adopts the instance's systemd drop-in environment — correct and
    deliberate for a real CLI run (otherwise a shell reads every rollout-gated
    guardrail back as off/observe while the daemon enforces it). But it mutates the
    process-global ``os.environ``. So ``tests/test_setup.py::test_init_help``
    imported this box's live ``ROBOTHOR_SANDBOX_BINARY=podman`` and left it there,
    and ``test_sandbox.py::test_docker_exec`` — hundreds of tests later — asserted
    ``'podman' == 'docker'`` and failed. Nothing about either test had changed. The
    HOST had changed.

    CI never caught it, because CI has no drop-in. A suite whose result depends on
    the machine it runs on is not a suite; it is a coincidence.
    """
    import os

    snapshot = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(snapshot)


@pytest.fixture(autouse=True)
def _fresh_settings():
    """Drop the cached settings around every test.

    ``robothor.settings.get_settings()`` caches for the process, which is right
    in a daemon -- resolution reads a file and the whole environment, and the
    engine asks constantly -- and wrong in a suite, where the next test sets a
    different environment and would be served the previous test's answer. The
    cost is one ``lru_cache.cache_clear()``; the alternative is a reader that
    passes its own test and fails when it runs after another one.

    The alias warnings are reset with it, for the same reason: they are
    once-per-process by design, so a test asserting that a deprecated name
    warns must not depend on whether an earlier test used it first.

    ``robothor.config.get_config()`` is the same kind of cache and is dropped
    too. Several suites strip every ``ROBOTHOR_`` variable for a test; a config
    built in that window holds the default (production) database name, and a
    later test's pool then refuses to open under the database guard.
    """
    from robothor.config import reset_config
    from robothor.settings import reset_settings
    from robothor.settings.aliases import reset_alias_warnings

    reset_settings()
    reset_config()
    reset_alias_warnings()
    yield
    reset_settings()
    reset_config()
    reset_alias_warnings()


@pytest.fixture(autouse=True)
def _fresh_identity_enrichment():
    """Drop the identity-enrichment caches around every test.

    The interactive warmup holds a caller's enrichment for the whole chat
    session (``enrichment.enrich_identity_for_session``). That is right for
    a session and wrong across tests: a later test that patches
    ``enrich_identity`` for the same caller is served the earlier test's
    held result and never reaches its patch.
    """
    from robothor.identity import enrichment

    enrichment.clear_cache()
    yield
    enrichment.clear_cache()


#: The two variables that turn any Python sender reading ``os.environ`` into a
#: live line to the operator's phone.
LIVE_TELEGRAM_ENV = ("ROBOTHOR_TELEGRAM_BOT_TOKEN", "ROBOTHOR_TELEGRAM_CHAT_ID")


def strip_live_telegram_credentials(monkeypatch) -> None:
    """Remove the operator's Telegram credentials from this test's environment.

    The shell pager has an API-base seam, a spool and a cooldown, and the
    ratchet in tests/test_alert_never_pages_from_tests.py makes every test that
    can reach it pin all three. ``scripts/guardrail_watch.py`` has none of
    that: ``send_telegram()`` POSTs to a hardcoded api.telegram.org with
    whatever token is in ``os.environ``. On the operator's box those variables
    are exported, so a test that drives ``main()`` and forgets one stub does
    not spool a page for later — it delivers a fixture nag, immediately.

    Take the credentials away from every test, so forgetting a stub is a
    silent no-op instead of a message.
    """
    for key in LIVE_TELEGRAM_ENV:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _no_live_telegram_credentials(monkeypatch):
    strip_live_telegram_credentials(monkeypatch)


@pytest.fixture(autouse=True)
def _isolate_shared_key_pools():
    """Never let one test's credential state reach the next.

    ``key_pool`` caches one pool per provider for the whole PROCESS, which is
    correct in production — a credential is a process-wide fact, and the
    2026-08-27 outage was prolonged precisely because two callers kept
    private pools and one went on dialling a key the other had retired.

    Under pytest that same cache is cross-test contamination: a pool built
    from one test's monkeypatched env would survive into the next and answer
    with a stale key. Reset on both sides of every test.
    """
    from robothor.engine.key_pool import reset_shared_pools

    reset_shared_pools()
    yield
    reset_shared_pools()


@pytest.fixture(autouse=True)
def _fresh_known_values():
    """Never let one test's stored credential be redacted in the next.

    ``vault_set`` registers what it stores with the process-wide redactor
    (``robothor.secrets.redaction``), which is right in a daemon and leaks in a
    suite: a test that stores a sample key and does not forget it leaves that
    key redacted for every later test in the process, and a test asserting the
    key is NOT registered then fails in whatever order puts it second. Reset on
    both sides of every test.
    """
    from robothor.secrets.redaction import forget_known_values

    forget_known_values()
    yield
    forget_known_values()


@pytest.fixture(autouse=True)
def _hermetic_owner_config(monkeypatch, tmp_path):
    """Never let this machine's real operator identity reach a platform test.

    ``robothor.owner_config.load_owner_config()`` called with no explicit
    ``path`` always resolves to the hardcoded ``~/.robothor/owner.yaml`` —
    correct in production, but on any box that has one configured (as every
    real Genus OS instance does) it is *authoritative*, silently overriding a
    test's ``ROBOTHOR_OWNER_EMAIL``. That is instance data leaking into a
    platform test (root CLAUDE.md rule 1), and it made
    ``test_gws_tools.py::TestGwsCalendarCreate::test_create_event`` pass in CI
    (no owner.yaml there) while failing on the production box in isolation.

    ``ROBOTHOR_OWNER_CONFIG`` (read by
    ``robothor.settings.sources.owner_config_override_path``) points the
    loader at this test's own ``tmp_path`` instead, which holds no
    ``owner.yaml`` unless the test writes one there itself. No cache to
    reset: the loader re-reads the file on every call.
    """
    monkeypatch.setenv("ROBOTHOR_OWNER_CONFIG", str(tmp_path / "owner.yaml"))


@pytest.fixture(autouse=True)
def plugin_lockfile(monkeypatch, tmp_path):
    """Never let this machine's real plugin lockfile reach a platform test.

    ``load_plugins()`` consults the lockfile on EVERY load, and its default
    path resolves to ``<workspace>/.robothor/plugins.lock`` — a real file on
    any box where the operator has run ``genus plugin sync``. Left alone, every
    pre-existing plugin test (the hot-reload suite, the group-consumption
    ratchet, the channel/guardrail/model registry tests) would start reading
    that file, and a plugin disabled on the box would silently change what the
    suite measures. That is instance data reaching a platform test (root
    CLAUDE.md rule 1), and it is the same hazard ``_hermetic_owner_config``
    solves one fixture up.

    Returns the path, so a test that wants a lockfile can write one here
    instead of inventing its own override.
    """
    path = tmp_path / "plugins.lock"
    monkeypatch.setenv("ROBOTHOR_PLUGIN_LOCKFILE", str(path))
    from robothor.plugins import lockfile

    lockfile.forget_warnings()
    return path


@pytest.fixture(autouse=True)
def _no_plugin_grants(monkeypatch):
    """Never let ``load_plugins()`` reach a database for the root's plugin grants.

    The loader asks ``robothor.plugins.grants.forced_states()`` on every load,
    which reads ``tenant_plugin_grants`` once per plugin generation. Left alone,
    every plugin test would open a connection to whatever database this box
    points at, and a grant on it would change what the suite measures. A test
    that wants grants replaces ``grants._read`` itself.
    """
    from robothor.plugins import grants

    monkeypatch.setattr(grants, "_read", lambda tenant_id: {})
    grants.reset_forced_cache()
    yield
    grants.reset_forced_cache()


@pytest.fixture(autouse=True)
def _reset_validation_warning_log():
    """Never let one test's config warnings suppress the next test's.

    ``robothor.engine.config`` remembers every ``(agent, warning)`` it has
    logged for the life of the PROCESS — correct in production, where the
    loader runs on every schedule tick and the fleet was emitting ~350
    identical lines a day.

    Under pytest that memory is cross-test contamination in the direction
    that hides defects: the second test to load the same manifest sees NO
    warning and passes for the wrong reason. Reset on both sides of every
    test, the same way shared key pools are.
    """
    from robothor.engine.config import reset_validation_warning_log

    reset_validation_warning_log()
    yield
    reset_validation_warning_log()


@pytest.fixture(autouse=True)
def _fresh_permission_and_stop_caches():
    """Never let one test's permission rules or stop verdict answer the next.

    ``check_tool_permission`` reuses rule rows for a few seconds and a tool call
    reuses its iteration's durable-stop verdict -- right in a daemon, where the
    rows and the stop are facts about the database, and wrong in a suite, where
    every test fakes a different database under the same tenant and run ids.
    """
    from robothor.engine import permissions
    from robothor.engine.runtime import controls

    permissions.invalidate_permission_cache()
    controls.invalidate_stop_cache()
    yield
    permissions.invalidate_permission_cache()
    controls.invalidate_stop_cache()


@pytest.fixture(autouse=True)
def _fresh_embedding_cache():
    """Never let one test's cached embedding answer the next test."""
    from robothor.llm.ollama import reset_embedding_cache

    reset_embedding_cache()
    yield
    reset_embedding_cache()
