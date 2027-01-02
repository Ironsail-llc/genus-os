"""Platform-wide constants for Genus OS."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_TENANT = os.environ.get("ROBOTHOR_DEFAULT_TENANT", "default")

#: The tenant whose owner/admins are the appliance's operators.
PLATFORM_TENANT = os.environ.get("ROBOTHOR_PLATFORM_TENANT") or DEFAULT_TENANT

#: The platform's fallback IANA timezone, and the one `ROBOTHOR_TIMEZONE`
#: overrides. Declared here so a subsystem cannot invent its own: the sales
#: package shipped `America/Chicago` — the first operator's locale, which is
#: instance data in platform code (root CLAUDE.md rule 1) and silently
#: disagreed with the scheduler, whose default comes from `settings/model.py`.
#: Read it through `platform_timezone()`, never as a literal.
DEFAULT_TIMEZONE = "America/New_York"


def platform_timezone() -> str:
    """The instance's configured timezone, or the platform default.

    Through the settings registry, not `os.environ`: `ROBOTHOR_TIMEZONE` is a
    declared setting, and `tests/test_settings_registry.py` ratchets the number
    of raw env reads downwards. Imported inside the function so this module
    stays import-light for `robothor/crm/dal.py`, which must not pull the
    settings model in at import time.
    """
    from robothor.settings import get_settings

    return get_settings().engine.timezone or DEFAULT_TIMEZONE


#: Prefix every benchmark-sandbox write refusal starts with (crm.py,
#: memory.py handler gates; robothor/crm/dal.py's create_session_goal guard).
#: Lives here rather than in robothor.engine.benchmark_sandbox because
#: robothor/crm/dal.py must stay importable without the engine (see the
#: layering note above `_benchmark_sandbox` in that module) while the engine
#: side (log_tool_event's sandbox-denial classification, detectors.py) also
#: needs it — robothor.constants is the one module both layers already
#: import from.
SANDBOX_DENIAL_PREFIX = "benchmark sandbox:"

#: agent_tool_events.error_type value for a failure whose message starts
#: with SANDBOX_DENIAL_PREFIX. Shared between tracking.py (which sets it)
#: and detectors.py (which excludes it) so the label can't drift between them.
SANDBOX_DENIED_ERROR_TYPE = "sandbox_denied"

#: agent_tool_events.error_type value for a call a guardrail refused before it
#: ran (allowlist denial, secret-file refusal, control-character refusal).
#: Shared between tool_admission.py (which sets it) and detectors.py (which
#: excludes it): a refusal is the platform working, not the tool failing, and
#: counting refusals as failures paged "exec degraded all day" (2026-09-14).
GUARDRAIL_BLOCKED_ERROR_TYPE = "guardrail_blocked"

#: Refusal gates that mean "a control worked as designed on this run", not
#: "this tool is broken". A call bounced by one of these is a *correct* refusal,
#: so counting it toward tool-degradation pages the operator about a tool that
#: is working fine. ``runtime`` is deliberately absent: a missing credential,
#: socket, binary or path IS degradation and must still surface. Gate
#: definitions live in robothor/engine/refusal.py.
REFUSAL_GATES_NOT_DEGRADATION = ("role", "flag", "allowlist", "policy")

#: systemd unit the engine runs as, without the ``.service`` suffix. A
#: constant, not a setting: an operator who renames the unit has already had to
#: edit the unit file the installer wrote, and declaring an env var would add a
#: raw read to a ratchet that only goes down.
#:
#: Read by the warmup host-state probe (``robothor/engine/host_state.py``) and
#: the doctor's unit check (``robothor/doctor/checks/services.py``). Several CLI
#: paths still spell the name inline (``cli/engine.py``, ``cli/admin.py``,
#: ``cli/config_cmd.py``, ``engine/telegram.py``); those are print-and-shell
#: sites, not probes, and moving them is a separate change — until they do, this
#: is the shared source of truth for the two callers that *decide* something
#: from it, not for the whole platform.
ENGINE_SERVICE_UNIT = "robothor-engine"

#: crm_agent_notifications.notification_type for an alert raised about (or
#: inside) a benchmark run. Here for the same layering reason as
#: SANDBOX_DENIAL_PREFIX: robothor/engine/alerts.py WRITES the type and
#: robothor/crm/dal.py's get_agent_inbox must EXCLUDE it by default, and the
#: DAL has to stay importable without the engine. Allowed by the CHECK
#: constraint since migration 116 — an INSERT of a value not in that list is
#: rejected and the row silently lost, which is what happened to alert_digest
#: before migration 099.
BENCHMARK_DIGEST_NOTIFICATION_TYPE = "benchmark_digest"


def tenant_env_conflict() -> str | None:
    """Describe a disagreement between the two tenant env vars, or None.

    ``ROBOTHOR_TENANT_ID`` is the tenant a process operates AS — it is what the
    RLS connection binding uses. ``ROBOTHOR_DEFAULT_TENANT`` is what DAL calls
    tag rows with when the caller names no tenant. When they disagree, every
    such write is refused by the RLS WITH CHECK, logged at WARNING, and the
    caller simply gets None.

    That is not hypothetical. The Delphi engine unit set
    ``ROBOTHOR_TENANT_ID=delphi`` while ``/etc/robothor/robothor.env`` pinned
    ``ROBOTHOR_DEFAULT_TENANT=robothor-primary``, and systemd applies
    ``EnvironmentFile=`` BEFORE the unit's own ``Environment=`` lines, so only
    one of the two was overridden. Measured 2026-08-22: 218 refusals in seven
    days and zero delphi rows in memory_insights since 2026-07-14.

    Read at call time rather than import time so a process can be checked after
    it has finished loading its environment.
    """
    operating_as = (os.environ.get("ROBOTHOR_TENANT_ID") or "").strip()
    write_default = (os.environ.get("ROBOTHOR_DEFAULT_TENANT") or "").strip()
    if not operating_as or not write_default or operating_as == write_default:
        return None
    return (
        f"tenant env conflict: ROBOTHOR_TENANT_ID={operating_as!r} but "
        f"ROBOTHOR_DEFAULT_TENANT={write_default!r}. Connections bind to "
        f"{operating_as!r} for row-level security while default-tenant writes are "
        f"tagged {write_default!r}, so RLS refuses every one of them and the "
        f"caller receives None. Set ROBOTHOR_DEFAULT_TENANT={operating_as!r} for "
        "this process."
    )


def owner_config_path() -> Path:
    """Canonical, platform-hardcoded location of the operator identity file.

    Resolves to ``~/.robothor/owner.yaml`` — a conventional user-level
    dotfile, independent of ``ROBOTHOR_WORKSPACE`` (which holds project
    data, not identity). The *path* is tracked in the platform; the
    *content* at that path is per-instance and gitignored.
    """
    return Path.home() / ".robothor" / "owner.yaml"
