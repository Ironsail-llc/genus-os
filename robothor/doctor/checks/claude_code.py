"""Claude Code driver: is the CLI installed, and does a token resolve?

The ``claude_code_*`` tools are opt-in, so an instance that never set them up
is not broken: with neither the CLI nor a token this check SKIPS. Half a setup
is a failure, because an agent offered the tools will hit it at run time.

The live ping is deliberately not here — it spends money and takes longer than
a doctor check's budget. ``robothor claude-code status`` runs it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from robothor.doctor.model import Check, Result, fail, ok, skip

if TYPE_CHECKING:  # pragma: no cover - typing only
    from robothor.doctor.context import DoctorContext

__all__ = ["CHECKS"]

_HOST_LOGIN = "host Claude Code login"


async def _ready_codex(ctx: DoctorContext) -> Result:
    from robothor.engine.coding import codex_runner, sandbox
    from robothor.engine.coding import env as coding_env

    codex_home = coding_env.resolve_codex_home()
    has_login = coding_env.codex_login_present()
    try:
        codex_runner.resolve_codex_binary()
    except Exception:  # noqa: BLE001
        return fail(
            "ROBOTHOR_CODING_BACKEND=codex is configured, but the Codex CLI is not installed"
        )

    version = "installed"
    if not ctx.offline:
        try:
            version = await codex_runner.codex_cli_version(timeout=max(1.0, ctx.timeout_s - 0.5))
        except Exception as exc:  # noqa: BLE001
            return fail(f"the Codex CLI does not run: {type(exc).__name__}"[:200])

    if not has_login:
        return fail(
            f"Codex CLI {version}, but {codex_home / 'auth.json'} is missing: "
            "sign in with `robothor codex login --device-auth`"
        )

    unwritable = sandbox.unwritable_codex_home_paths(codex_home)
    if unwritable:
        return fail(
            "Codex coding jobs refresh subscription auth on disk, but this process cannot "
            f"write {', '.join(unwritable)}"
        )

    if sandbox.required():
        problems = sandbox.sandbox_problems()
        if problems:
            return fail("Codex's sandbox cannot run here: " + "; ".join(problems))

    from robothor.pr_review.config import load_config

    review_model = load_config().review_model.strip().lower()
    if review_model in codex_runner.CLAUDE_MODEL_ALIASES:
        return fail(
            f"ROBOTHOR_PR_REVIEW_MODEL={review_model!r} is a Claude Code alias and will fail "
            "under the Codex backend; set it to a Codex model id or leave it unset"
        )
    return ok(f"Codex CLI {version}; subscription auth in {codex_home}; sandbox ready")


async def _ready(ctx: DoctorContext) -> Result:
    """Whether coding jobs can start: the CLI, a credential, and the Bash sandbox.

    When ``ROBOTHOR_CODING_BACKEND=codex`` (or ``ROBOTHOR_PR_REVIEW_MODEL`` has
    a ``codex/`` prefix), checks the Codex CLI, ``CODEX_HOME/auth.json`` and
    sandbox readiness. Otherwise checks Claude Code.
    """
    from robothor.engine.coding import codex_runner, probe, runner, sandbox
    from robothor.engine.coding import env as coding_env
    from robothor.engine.coding.env import TOKEN_ENV
    from robothor.secrets import secret_source
    from robothor.settings import get_settings

    try:
        backend = codex_runner.resolve_backend(model=get_settings().pr_review.review_model)
    except ValueError as exc:
        return fail(str(exc))
    if backend == "codex":
        return await _ready_codex(ctx)

    source: str = secret_source(TOKEN_ENV)
    has_token = source in ("vault", "env")
    if not has_token and coding_env.auth_mode() != "token" and coding_env.host_login_present():
        has_token, source = True, _HOST_LOGIN
    try:
        runner.resolve_claude_binary()
    except runner.ClaudeCodeError:
        if not has_token:
            return skip("Claude Code is not set up on this instance (no CLI, no token)")
        return fail(
            f"{TOKEN_ENV} resolves from the {source}, but the Claude Code CLI is not installed"
        )

    version = "installed"
    if not ctx.offline:
        try:
            version = await probe.cli_version(timeout=max(1.0, ctx.timeout_s - 0.5))
        except Exception as exc:  # noqa: BLE001
            return fail(f"the Claude Code CLI does not run: {type(exc).__name__}"[:200])
    if not has_token:
        return fail(
            f"Claude Code CLI {version}, but {TOKEN_ENV} is {source} and this host has no "
            "Claude Code login: sign in with `claude`, or run `robothor claude-code login`"
        )
    problems = sandbox.sandbox_problems()
    if problems:
        return fail(
            "Claude Code's Bash sandbox cannot run here, and every coding job runs with "
            "failIfUnavailable, so every job would fail: " + "; ".join(problems)
        )
    if source == _HOST_LOGIN:
        unwritable = sandbox.unwritable_login_paths()
        if unwritable:
            return fail(
                "coding jobs use the host Claude Code login, but this process cannot write "
                f"{', '.join(unwritable)} (Claude Code refreshes its login there): install "
                "infra/systemd/robothor-engine.service.d/zz-claude-code.conf with "
                "scripts/install-units.sh, or store a token with `robothor claude-code login`"
            )
    return ok(f"Claude Code CLI {version}; credential from the {source}; Bash sandbox ready")


CHECKS: tuple[Check, ...] = (
    Check(
        id="claude_code.ready",
        title="The Claude Code driver has its CLI, a credential and its sandbox",
        category="claude_code",
        severity="recommended",
        run=_ready,
    ),
)
