"""Are the long-running services up?

Every probe goes through :func:`robothor.config.probe_service`, which is not
re-implemented here for one reason: it prefers ``/ready`` (unauthenticated
everywhere) and reads a 401/403 from ``/health`` as proof the service is UP and
enforcing auth. A second implementation that missed that would report a healthy
production bridge as down -- which is exactly what the CLI did before that
function existed.

Each service's base URL is its explicit deployment override (``BRIDGE_URL``,
``ORCHESTRATOR_URL``, ``VISION_URL``) when one is set, otherwise the loopback
address of its declared port. A split deployment -- the Helm chart runs the
engine, bridge and orchestrator as separate workloads and does not run vision
-- must probe the Service names it was given, not loopback ports that nothing
listens on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from robothor.doctor.model import Check, Result, fail, ok, skip

if TYPE_CHECKING:  # pragma: no cover - typing only
    from robothor.doctor.context import DoctorContext

__all__ = ["CHECKS"]


def _loopback(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _engine_url(engine: Any) -> str:
    """The engine's base URL, preferring the PORT over the default URL.

    ``ROBOTHOR_ENGINE_URL`` and ``ROBOTHOR_ENGINE_PORT`` are two names for
    overlapping facts, and they carry the same default. An operator who moves
    the engine sets the port -- so taking the URL unconditionally would probe
    18800 on a box serving 19000 and report a healthy engine as down. The URL
    wins only when it has actually been changed from its default, which is the
    case where it says something the port cannot.
    """
    from robothor.settings.model import EngineSettings

    default_url = EngineSettings.model_fields["url"].default
    if engine.url and engine.url != default_url:
        return str(engine.url)
    return _loopback(engine.port)


def _is_off_host(url: str) -> bool:
    """Is ``url`` addressed somewhere other than this machine's loopback?"""
    from urllib.parse import urlparse

    from robothor.auth.runtime import is_loopback_host

    host = (urlparse(url).hostname or "").strip()
    return bool(host) and not is_loopback_host(host)


def _explicit_url(service: str) -> str:
    """The deployment's explicit base URL for ``service``, or ``""``.

    ``BRIDGE_URL`` / ``ORCHESTRATOR_URL`` / ``VISION_URL`` (and any setting the
    service registry declares for the name) are what the deployment's own
    callers use. A split deployment sets these to its in-cluster Service names;
    the manifest's loopback default describes only a single-host install.
    """
    from robothor.services.registry import get_service_url_override

    return get_service_url_override(service) or ""


def _resolved_url(service: str, port: int) -> str:
    """Explicit ``*_URL`` setting first, then the port's loopback address."""
    explicit = _explicit_url(service)
    if explicit:
        return explicit
    return _loopback(port)


def _split_deployment() -> bool:
    """Does this deployment reach bridge or orchestrator at explicit off-host URLs?"""
    for service in ("bridge", "orchestrator"):
        url = _explicit_url(service)
        if url and _is_off_host(url):
            return True
    return False


def _vision_url(settings: Any) -> str | None:
    """Vision's base URL, or None when this deployment does not configure vision.

    An explicit ``VISION_URL`` always wins. Otherwise the declared port is
    probed when it was configured (including ``ROBOTHOR_VISION_PORT=0`` to turn
    vision off) or when this is a single-host install, where vision runs on its
    loopback default. A split deployment that points bridge and orchestrator at
    Service names and configured no vision service has nothing to probe.
    """
    explicit = _explicit_url("vision")
    if explicit:
        return explicit

    port = settings.services.vision_port
    if port <= 0:
        return None

    from robothor.settings import provenance

    if provenance.is_configured("services.vision_port"):
        return _loopback(port)
    if _split_deployment():
        return None
    return _loopback(port)


def _urls(ctx: DoctorContext) -> dict[str, str | None]:
    settings = ctx.settings
    return {
        "engine": _engine_url(settings.engine),
        "bridge": _resolved_url("bridge", settings.auth.bridge_port),
        "orchestrator": _resolved_url("orchestrator", settings.services.orchestrator_port),
        "vision": _vision_url(settings),
    }


def _probe(url: str, timeout: float) -> tuple[bool, str]:
    from robothor.config import probe_service

    return probe_service(url, timeout=timeout)


#: How to start each service on an install that carries no systemd units.
#: Quoted back to the operator in the skip, because "not started" without the
#: command that starts it is a dead end.
_START_HINTS = {
    "engine": "genus engine start",
    "bridge": "genus serve",
    "orchestrator": "genus serve",
    "vision": "genus vision serve",
}

#: How to point the doctor at each service when no URL or port is configured.
_CONFIGURE_HINTS = {
    "engine": "ROBOTHOR_ENGINE_URL or ROBOTHOR_ENGINE_PORT",
    "bridge": "BRIDGE_URL or ROBOTHOR_BRIDGE_PORT",
    "orchestrator": "ORCHESTRATOR_URL or ROBOTHOR_ORCHESTRATOR_PORT",
    "vision": "VISION_URL or ROBOTHOR_VISION_PORT",
}


def _units_installed() -> bool:
    """Does this host carry the systemd units that would run the services?

    The same question ``genus start`` asks before it shells out, and the only
    honest way to tell "this instance is down" from "this instance was never
    meant to be running here". A wheel install has no units: ``genus start``
    prints "skipped (not installed)" and starts nothing, so requiring the
    services afterwards demands a state nothing on the box can produce.
    """
    import shutil
    import subprocess

    from robothor.constants import ENGINE_SERVICE_UNIT

    if shutil.which("systemctl") is None:
        return False
    unit = f"{ENGINE_SERVICE_UNIT}.service"
    try:
        listed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["systemctl", "list-unit-files", unit],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:  # noqa: BLE001 - no systemd is an answer, not a crash
        return False
    return unit in listed.stdout


def _substrate_runs_services(ctx: DoctorContext) -> bool:
    """Does this instance's substrate run the services by itself?

    A compose instance's services are CONTAINERS, so it carries no systemd
    unit -- and reading that as "nothing was meant to be running here" turned
    a crashed bridge into a skip that also told the operator to run `genus
    serve`, which is not how that instance starts. `genus init` records the
    substrate it set up; this is the question that record exists to answer.
    """
    try:
        return str(ctx.settings.substrate.init_substrate or "").strip().lower() == "compose"
    except Exception:  # noqa: BLE001 - config.settings_load owns unreadable settings
        return False


async def _a_sibling_is_up(ctx: DoctorContext, name: str) -> bool:
    """Is any OTHER service on this box answering?

    The documented wheel-install happy path starts the services by hand, so
    nothing on that machine carries a unit and nothing recorded an intention.
    One sibling answering is the evidence: an instance serving on three ports
    and refusing on the fourth is down, not un-started.
    """
    for other, url in _urls(ctx).items():
        if other == name or not url:
            continue
        up, _detail = await ctx.run_blocking(_probe, url, ctx.timeout_s)
        if up:
            return True
    return False


def _service_check(name: str, severity: str, meaning: str) -> Check:
    async def run(ctx: DoctorContext) -> Result:
        url = _urls(ctx)[name]
        if not url:
            return skip(
                f"the {name} service is not configured in this deployment — "
                f"set {_CONFIGURE_HINTS[name]} to probe it"
            )
        up, detail = await ctx.run_blocking(_probe, url, ctx.timeout_s)
        if up:
            # Truth beats the expectation: something answered, so it is up.
            return ok(detail)

        expected = ctx.services_expected
        if expected is None:
            # Three ways to learn this box is supposed to be serving, cheapest
            # first. The sibling probe is last because it costs three more
            # requests, and it only runs on a box that has already failed one.
            expected = (
                _substrate_runs_services(ctx)
                or await ctx.run_blocking(_units_installed)
                or await _a_sibling_is_up(ctx, name)
            )
        if expected:
            return fail(detail)
        return skip(
            f"{detail}; services not started on this install — "
            f"start it with `{_START_HINTS[name]}` (or `genus init --start`), "
            "then run genus doctor again"
        )

    run.__doc__ = (
        f"The {name} service answers a health endpoint at its configured URL.\n\n"
        f"{meaning}\n\n"
        "The URL is the deployment's explicit *_URL override when set, otherwise "
        "the loopback port its settings declare. A 401 or 403 counts as UP: in "
        "production the bridge gates /health behind auth, and a service that is "
        "enforcing authentication is running. Only a refused connection, a "
        "timeout or a 5xx is a failure."
    )
    return Check(
        id=f"service.{name}",
        title=f"The {name} service is up",
        category="services",
        severity=severity,  # type: ignore[arg-type]
        run=run,
    )


CHECKS: tuple[Check, ...] = (
    _service_check(
        "engine",
        "required",
        "The engine runs every agent, every schedule and every tool call. "
        "Nothing in this instance happens without it.",
    ),
    _service_check(
        "bridge",
        "required",
        "The bridge is the only door to the CRM, the memory API and the Helm. "
        "With it down the dashboard is blank and agents cannot read or write "
        "people, tasks or notes.",
    ),
    _service_check(
        "orchestrator",
        "recommended",
        "The orchestrator serves retrieval-augmented answers. Agents fall back "
        "to direct memory queries without it, so this degrades recall rather "
        "than stopping work.",
    ),
    _service_check(
        "vision",
        "recommended",
        "The vision service handles camera capture and image understanding. "
        "An instance with no camera does not need it.",
    ),
)
