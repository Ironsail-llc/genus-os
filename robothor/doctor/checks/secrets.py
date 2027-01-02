"""Where this instance keeps its credentials, and whether that place works.

The 2026-09-03 sign-in outage is the whole argument for this category. The
bridge booted before its secrets were decrypted, the secret check failed CLOSED
and SILENTLY, and ``app.robothor.ai`` answered 403 to every login for eight
days while the unit reported ``active`` and ``/ready`` reported ready. The
question "is this credential resolvable, and from where?" had no command.

None of these checks returns a value. They return a SOURCE -- ``env``,
``vault``, ``missing``, ``unavailable`` -- which is the whole answer an
operator needs and discloses nothing.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT
from robothor.doctor.model import Check, Result, fail, ok, skip

if TYPE_CHECKING:  # pragma: no cover - typing only
    from robothor.doctor.context import DoctorContext

__all__ = ["CHECKS", "resolve_backend"]

#: The two modes ``scripts/load-secrets.sh`` accepts for a plaintext secrets
#: file. Anything else means a third party can rewrite what every service loads
#: into its environment -- credential substitution, not a hygiene nit.
_ALLOWED_MODES = (0o600, 0o400)

#: The vault row the signing key has always lived in. It exports to the
#: environment as ``AUTH_JWT_SIGNING_KEY``, so a lookup under the settings name
#: alone would miss it and conclude the instance has none -- and the caller
#: that acts on "none" GENERATES one, invalidating every session and making
#: every stored MFA secret undecryptable.
_SIGNING_KEY_VAULT_ROW = "auth/jwt_signing_key"


def resolve_backend(configured: str, root: str, backend_file: str) -> tuple[str, bool, list[str]]:
    """Which backend ``load-secrets.sh`` would choose, and what is wrong with it.

    A second implementation of the shell script's dispatch, deliberately: the
    script runs as root from ``ExecStartPre`` and cannot be invoked by a
    diagnostic, but its rules are four lines and the question "which backend
    will this box use on its next boot?" is one an operator has to be able to
    ask BEFORE the boot. The rules are: an explicit ``ROBOTHOR_SECRETS_BACKEND``
    wins; otherwise an encrypted store means ``sops``, else a plaintext file
    means ``file``, else ``env``.

    Returns ``(backend, auto_detected, problems)``.
    """
    prefix = root.rstrip("/")
    sops_file = Path(f"{prefix}/etc/robothor/secrets.enc.json")
    plain_file = Path(backend_file or f"{prefix}/etc/robothor/secrets.env")

    backend = (configured or "").strip().lower()
    auto = not backend
    if auto:
        if sops_file.is_file():
            backend = "sops"
        elif plain_file.is_file():
            backend = "file"
        else:
            backend = "env"

    problems: list[str] = []
    if backend not in {"sops", "file", "env"}:
        problems.append(
            f"ROBOTHOR_SECRETS_BACKEND={backend!r} is not one of sops, file, env — "
            "load-secrets.sh will refuse to start the platform"
        )
        return backend, auto, problems

    if backend == "sops" and not sops_file.is_file():
        problems.append(f"{sops_file} does not exist, so the sops backend has nothing to decrypt")
    if backend == "file":
        problems.extend(_file_problems(plain_file))
    return backend, auto, problems


def _file_problems(path: Path) -> list[str]:
    """Everything ``load-secrets.sh`` would refuse the plaintext file for."""
    problems: list[str] = []
    try:
        info = path.lstat()
    except OSError:
        return [f"{path} does not exist (set ROBOTHOR_SECRETS_BACKEND_FILE, or use env)"]
    if stat.S_ISLNK(info.st_mode):
        return [f"{path} is a symlink; load-secrets.sh requires a regular file"]
    if not stat.S_ISREG(info.st_mode):
        return [f"{path} is not a regular file"]
    mode = stat.S_IMODE(info.st_mode)
    if mode not in _ALLOWED_MODES:
        problems.append(
            f"{path} is mode {mode:04o}: it must be 0600 or 0400, so that only its owner "
            "can read this instance's credentials"
        )
    # root, or the account asking -- the same rule load-secrets.sh applies,
    # where "the account asking" is the service account running ExecStartPre.
    if info.st_uid not in (0, os.getuid()):
        problems.append(
            f"{path} is owned by uid {info.st_uid}: it must be owned by root or by the "
            "account the services run as, or a third party can substitute credentials"
        )
    return problems


async def _backend(ctx: DoctorContext) -> Result:
    """The secrets backend this box would use on its next boot is usable.

    A failure here is a boot that starts four services with no credentials
    behind a unit that reports ``active (exited)`` -- the shape of the eight-day
    sign-in outage. The detail names the backend and the path, never anything
    read from it.
    """
    settings = ctx.settings.secrets
    backend, auto, problems = await ctx.run_blocking(
        resolve_backend, settings.backend, settings.backend_root, settings.backend_file
    )
    how = "auto-detected" if auto else "ROBOTHOR_SECRETS_BACKEND"
    if problems:
        return fail(f"backend {backend} ({how}): " + "; ".join(problems))
    if backend == "env" and auto:
        return ok(
            "backend env (auto-detected): no secrets file found, so credentials are "
            "expected in the unit or container environment"
        )
    return ok(f"backend {backend} ({how})")


async def _signing_key(ctx: DoctorContext) -> Result:
    """The JWT signing key resolves, or is known to be absent.

    The three answers are genuinely different. ``env``/``vault``: sessions
    survive a restart. ``missing``: there is none yet and one will be generated
    on first boot -- fine for a fresh install, and information, not a failure.
    ``unavailable``: the vault could not be READ, and that is the dangerous
    one. The generate-on-absence path upserts, so a vault whose read fails
    while its write works would overwrite the live signing key and invalidate
    every session and every stored MFA secret. Probed live rather than through
    the five-minute failure cooldown, because a stale verdict is exactly what
    must not be acted on here.
    """

    def _source() -> str:
        from robothor.secrets import secret_source

        return secret_source("GENUS_AUTH_SIGNING_KEY", vault_key=_SIGNING_KEY_VAULT_ROW, live=True)

    source = await ctx.run_blocking(_source)
    if source == "unavailable":
        return fail(
            "vault unreadable — the signing key cannot be resolved, and generating a "
            "replacement would invalidate every session and every stored MFA secret"
        )
    if source == "missing":
        return ok("not set; one will be generated and stored on first boot")
    return ok(f"resolved from the {source}")


def _bridge_runs_elsewhere(ctx: DoctorContext) -> bool:
    """Is the bridge another workload, reached at an off-host ``BRIDGE_URL``?

    A split deployment projects ``GENUS_BRIDGE_SSO_SECRET`` only into the
    bridge and dashboard and gives the engine a ``BRIDGE_URL`` pointing at the
    bridge's in-cluster Service name. The engine never performs an SSO
    exchange, so its doctor must not demand the secret or report sign-in
    broken. The bridge binds a non-loopback address in that layout (the chart
    sets ``ROBOTHOR_BRIDGE_HOST=0.0.0.0``); a process configured to bind the
    bridge still checks its own secret locally.
    """
    from urllib.parse import urlparse

    from robothor.auth.runtime import is_loopback_host
    from robothor.services.registry import get_service_url_override

    bridge_url = get_service_url_override("bridge") or ""
    host = (urlparse(bridge_url).hostname or "").strip()
    if not host or is_loopback_host(host):
        return False
    bridge_host = str(ctx.settings.auth.bridge_host or "127.0.0.1")
    return is_loopback_host(bridge_host)


async def _bridge_sso(ctx: DoctorContext) -> Result:
    """``GENUS_BRIDGE_SSO_SECRET`` is set wherever authentication is enforced.

    Without it the bridge refuses every ``/api/auth/sso`` exchange, so nobody
    can sign in -- while the process is up and ``/ready`` was, for eight days,
    green. Skipped on a loopback development bridge that performs no exchange:
    demanding it there would fail a check nothing can pass. Also skipped on a
    process that is not the bridge when the bridge runs off-host: the engine
    never reads this secret on a split deployment, and asking it for one it
    does not hold reported nobody-can-sign-in where sign-in worked. The
    bridge's own ``/ready`` carries the ``sso_secret`` check where it runs.

    Local resolution is deliberately not attempted in that case: an engine
    whose vault is unreadable would otherwise fail on a credential it never
    uses.
    """
    from robothor.auth.runtime import auth_required

    if not auth_required():
        return skip("this bridge does not enforce authentication (loopback development mode)")
    if _bridge_runs_elsewhere(ctx):
        return skip(
            "the bridge runs off-host (BRIDGE_URL is not a loopback address), so "
            "GENUS_BRIDGE_SSO_SECRET is required where the bridge runs, not in this "
            "process — the bridge's /ready reports its sso_secret check"
        )

    def _probe() -> str:
        from robothor.secrets import secret_source

        return secret_source("GENUS_BRIDGE_SSO_SECRET")

    source = await ctx.run_blocking(_probe)
    if source in {"env", "vault"}:
        return ok(f"resolved from the {source}")
    if source == "unavailable":
        return fail("vault unreadable, so GENUS_BRIDGE_SSO_SECRET cannot be resolved")
    return fail(
        "GENUS_BRIDGE_SSO_SECRET is not set, so the bridge will refuse every SSO "
        "exchange and nobody will be able to sign in"
    )


async def _shadowed(ctx: DoctorContext) -> Result:
    """No dead value in one store is hiding a live one in the other.

    This is the 2026-09-15 incident as a check. An expired ``GH_TOKEN`` sat in
    the process environment, loaded at boot from a root-owned SOPS file the
    assistant cannot edit behind a unit it cannot restart. The assistant wrote
    the replacement into the vault. The accessor read the environment first, so
    every reader kept getting the dead one -- and nothing in the platform said
    the two stores disagreed. The operator's only symptom was that the
    assistant "could not" keep a token.

    Application credentials now resolve vault-first, so the same disagreement
    no longer breaks anything -- but it is still worth reporting, because a
    stale copy in either store is a credential somebody will eventually read
    and a rotation somebody will think they performed. It FAILS only for the
    shape the old rule got wrong (an application credential in both stores,
    disagreeing), because that is the one where an operator has a decision to
    make; a bootstrap credential with a vault copy is a leftover from a
    migration and is reported without failing. A check that failed on a tidy
    box would be muted within a week.

    Names and fingerprints only. Both fingerprints are given so an operator can
    see which store is serving which value -- and can compare either against a
    token they hold -- without reading a credential out of a diagnostic.
    """

    def _table() -> list[Any]:
        from robothor.secrets.status import status_table

        return status_table(tenant_id=ctx.settings.database.tenant_id or DEFAULT_TENANT)

    try:
        rows = await ctx.run_blocking(_table)
    except Exception as exc:  # noqa: BLE001 - a diagnostic must not raise
        return skip(f"the secret stores could not be compared ({type(exc).__name__})")

    # Before any verdict: could the two stores be compared at all? The check
    # used to swallow an unreadable vault and answer "nothing differs", which
    # is true only in the sense that it compared nothing — a dead environment
    # value served while the control that exists to say so reported green.
    # That is the inert-control shape this repo has shipped more than once.
    if rows and not all(row.vault_readable for row in rows):
        return skip(
            "the vault could not be read, so the two stores were not compared — "
            "a stale environment value could be shadowing a live vault row and "
            "this check cannot tell. `genus doctor --only secrets.backend` and "
            "`--only secrets.signing_key` say whether the vault is usable at all"
        )

    shadows = [row for row in rows if row.shadowed]
    if not shadows:
        return ok("no credential is configured differently in the environment and the vault")

    lines = [
        f"{row.name}: environment {row.env_fingerprint}, vault {row.vault_fingerprint} — "
        f"readers are served the {row.source}"
        + (" (bootstrap: environment-first by design)" if row.bootstrap else "")
        for row in shadows
    ]
    application = [row for row in shadows if not row.bootstrap]
    detail = (
        f"{len(shadows)} credential(s) differ between the environment and the vault; "
        + "; ".join(lines)
    )
    if not application:
        return ok(
            detail + ". All are bootstrap credentials, which are environment-first by design — "
            "the vault rows are leftovers and can be deleted."
        )
    return fail(
        detail + ". The vault wins for these, so the environment copies are dead weight that "
        "would have shadowed the live value before this release: remove them from the "
        "instance's secrets file, or delete the vault row if the environment holds the "
        "one you meant to keep. `genus secrets status` shows the same table."
    )


CHECKS: tuple[Check, ...] = (
    Check(
        id="secrets.backend",
        title="The secrets backend is usable",
        category="secrets",
        severity="required",
        run=_backend,
    ),
    Check(
        id="secrets.signing_key",
        title="The JWT signing key resolves",
        category="secrets",
        severity="required",
        run=_signing_key,
    ),
    Check(
        id="secrets.bridge_sso",
        title="The bridge SSO secret is set",
        category="secrets",
        severity="required",
        run=_bridge_sso,
    ),
    Check(
        id="secrets.shadowed",
        title="No credential is configured differently in the two stores",
        category="secrets",
        severity="required",
        run=_shadowed,
    ),
)
