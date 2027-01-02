"""Tests for scripts/render-unit.sh + scripts/install-units.sh — rendering the
systemd unit templates in infra/systemd/ into installable units.

The repo templates carry placeholders systemd cannot expand: `${ROBOTHOR_WORKSPACE}`
in ExecStart lines (`systemd-analyze verify` fails on it), `/opt/robothor` paths,
`User=robothor`/`Group=robothor` accounts, and `%h` — which expands to /root in
system units, a documented past incident. Installed copies were hand-edited, so
fixes in the repo never reached the box (the same failure mode
scripts/install-host-scripts.sh closed for the host ops scripts).

The renderer substitutes the canonical placeholder spellings:
  /opt/robothor            -> $ROBOTHOR_WORKSPACE
  ${ROBOTHOR_WORKSPACE}    -> $ROBOTHOR_WORKSPACE   (legacy spelling)
  User=robothor            -> User=$ROBOTHOR_SERVICE_USER   (exact line only)
  Group=robothor           -> Group=$ROBOTHOR_SERVICE_USER  (exact line only)
  /home/robothor           -> service user's home
  %h                       -> service user's home   (legacy spelling)

and fails loudly when a variable is unresolvable or a placeholder survives
rendering. The installer renders every robothor-* unit (delphi-* units are
instance-land and deliberately not installed), gates .service files on
systemd-analyze verify (skipped under --root test mode), and installs
idempotently to <root>/etc/systemd/system/.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from tests.platform_capabilities import needs_tools

# A subprocess here may take up to 60 s by its own bound; pytest.ini's 30 s
# would stop the test first whenever the machine is busy (tests/test_suite_hygiene.py).
pytestmark = pytest.mark.timeout(120)

REPO_ROOT = Path(__file__).resolve().parents[1]
RENDER = REPO_ROOT / "scripts" / "render-unit.sh"
INSTALL = REPO_ROOT / "scripts" / "install-units.sh"
UNIT_DIR = REPO_ROOT / "infra" / "systemd"

WS = "/srv/genus"
USER = "alice"
HOME = "/home/alice"


def base_env(**overrides: str | None) -> dict[str, str]:
    """Subprocess env with all ROBOTHOR_* inherited vars stripped, then the
    test's own values applied. ROBOTHOR_ENV_FILE points at a path that does
    not exist so a real /etc/robothor/robothor.env on the dev box can never
    leak into a test."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROBOTHOR_")}
    env.update(
        {
            "ROBOTHOR_WORKSPACE": WS,
            "ROBOTHOR_SERVICE_USER": USER,
            "ROBOTHOR_SERVICE_HOME": HOME,
            "ROBOTHOR_ENV_FILE": "/nonexistent/robothor.env",
        }
    )
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def render(src: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(RENDER), str(src)],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


def run_install(root: Path, env: dict[str, str], *extra: str):
    return subprocess.run(
        ["bash", str(INSTALL), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


@pytest.fixture()
def sample_unit(tmp_path: Path) -> Path:
    unit = tmp_path / "robothor-sample.service"
    unit.write_text(
        "[Unit]\n"
        "Description=Sample\n"
        "\n"
        "[Service]\n"
        "User=robothor\n"
        "Group=robothor\n"
        "WorkingDirectory=/opt/robothor\n"
        "ExecStart=/opt/robothor/venv/bin/python -m robothor.engine.daemon\n"
        "ReadWritePaths=/home/robothor/.config/robothor\n"
        "Environment=NOT_A_USER=robothor\n"
    )
    return unit


# ── Existence ────────────────────────────────────────────────────────────────


def test_scripts_exist_and_are_executable():
    for script in (RENDER, INSTALL):
        assert script.exists(), f"{script} missing"
        assert script.stat().st_mode & 0o111, f"{script} is not executable"


# ── Renderer: substitutions ──────────────────────────────────────────────────


def test_renders_opt_robothor_to_workspace(sample_unit: Path):
    result = render(sample_unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"WorkingDirectory={WS}\n" in result.stdout
    assert f"ExecStart={WS}/venv/bin/python -m robothor.engine.daemon\n" in result.stdout
    assert "/opt/robothor" not in result.stdout


def test_renders_legacy_workspace_var_spelling(tmp_path: Path):
    unit = tmp_path / "robothor-legacy.service"
    unit.write_text("[Service]\nUser=robothor\nExecStart=${ROBOTHOR_WORKSPACE}/scripts/run.sh\n")
    result = render(unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ExecStart={WS}/scripts/run.sh\n" in result.stdout
    assert "${ROBOTHOR_WORKSPACE}" not in result.stdout


def test_renders_user_and_group(sample_unit: Path):
    result = render(sample_unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"User={USER}\n" in result.stdout
    assert f"Group={USER}\n" in result.stdout


def test_user_substitution_is_line_anchored(sample_unit: Path):
    """Only exact `User=robothor` / `Group=robothor` lines are the placeholder;
    `robothor` appearing in other values must survive untouched."""
    result = render(sample_unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Environment=NOT_A_USER=robothor\n" in result.stdout


def test_other_service_accounts_are_untouched(tmp_path: Path):
    unit = tmp_path / "robothor-pg.service"
    unit.write_text("[Service]\nUser=postgres\nExecStart=/opt/robothor/scripts/x.sh\n")
    result = render(unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "User=postgres\n" in result.stdout


def test_renders_the_database_role(tmp_path: Path):
    """`Environment=PGUSER=robothor` is the DB-account placeholder.

    systemd does NOT expand `${ROBOTHOR_DB_USER}` inside Environment= (only
    ExecStart= and friends get expansion), so a unit that needs a role has to
    carry it rendered. Without one, robothor-slo.service queried as root under
    peer auth and both DB-backed SLOs printed UNEVALUATED forever.
    """
    unit = tmp_path / "robothor-db.service"
    unit.write_text(
        "[Service]\nUser=robothor\nEnvironment=PGUSER=robothor\n"
        "Environment=NOT_A_USER=robothor\nExecStart=/opt/robothor/scripts/x.sh\n"
    )
    result = render(unit, base_env(ROBOTHOR_DB_USER="pgrole"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Environment=PGUSER=pgrole\n" in result.stdout
    assert "Environment=NOT_A_USER=robothor\n" in result.stdout, (
        "the substitution is exact-line anchored, like User=/Group="
    )


def test_database_role_defaults_to_the_service_account(tmp_path: Path):
    """One account by default — peer auth wants the OS user and the PG role to
    be the same name, which is the arrangement every other unit already has."""
    unit = tmp_path / "robothor-db.service"
    unit.write_text("[Service]\nUser=robothor\nEnvironment=PGUSER=robothor\n")
    result = render(unit, base_env(ROBOTHOR_DB_USER=None))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Environment=PGUSER={USER}\n" in result.stdout


def test_renders_the_os_account_a_root_unit_hops_to(tmp_path: Path):
    """`Environment=ROBOTHOR_SLO_OS_USER=robothor` is the OS-ACCOUNT
    placeholder, and it is not the database role.

    `runuser -u` takes an OS account; `PGUSER=` takes a libpq role, and
    pg_ident maps one onto the other. Rendering the role into both made
    robothor-slo.service run `runuser -u <role>` — "user does not exist" on
    every run, S2/S6 unmeasured, and an hourly page saying nothing.
    """
    unit = tmp_path / "robothor-hop.service"
    unit.write_text(
        "[Service]\n"
        "Environment=ROBOTHOR_SLO_OS_USER=robothor\n"
        "Environment=PGUSER=robothor\n"
        "Environment=NOT_A_USER=robothor\n"
    )
    result = render(unit, base_env(ROBOTHOR_DB_USER="pgrole"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Environment=ROBOTHOR_SLO_OS_USER={USER}\n" in result.stdout, (
        "the hop target is the service ACCOUNT"
    )
    assert "Environment=PGUSER=pgrole\n" in result.stdout, "the role is a separate value"
    assert "Environment=NOT_A_USER=robothor\n" in result.stdout


def test_renders_the_database_name(tmp_path: Path):
    """`Environment=PGDATABASE=robothor_memory` is the database placeholder.

    The platform spells this `ROBOTHOR_DB_NAME` in /etc/robothor/robothor.env;
    hardcoding the default in the template means an instance that renamed its
    database gets a unit that connects to one that does not exist.
    """
    unit = tmp_path / "robothor-db.service"
    unit.write_text("[Service]\nEnvironment=PGDATABASE=robothor_memory\n")
    result = render(unit, base_env(ROBOTHOR_DB_NAME="genus_memory"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Environment=PGDATABASE=genus_memory\n" in result.stdout


def test_database_name_defaults_to_the_platform_default(tmp_path: Path):
    unit = tmp_path / "robothor-db.service"
    unit.write_text("[Service]\nEnvironment=PGDATABASE=robothor_memory\n")
    result = render(unit, base_env(ROBOTHOR_DB_NAME=None))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Environment=PGDATABASE=robothor_memory\n" in result.stdout


def test_renders_home_placeholder(sample_unit: Path):
    result = render(sample_unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ReadWritePaths={HOME}/.config/robothor\n" in result.stdout
    assert "/home/robothor" not in result.stdout


def test_renders_legacy_percent_h(tmp_path: Path):
    unit = tmp_path / "robothor-h.service"
    unit.write_text("[Service]\nUser=robothor\nReadWritePaths=%h/.config/gws\n")
    result = render(unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ReadWritePaths={HOME}/.config/gws\n" in result.stdout
    assert "%h" not in result.stdout


def test_percent_i_instance_specifier_is_preserved(tmp_path: Path):
    unit = tmp_path / "robothor-a@.service"
    unit.write_text("[Service]\nUser=robothor\nExecStart=/opt/robothor/scripts/alert.sh %i\n")
    result = render(unit, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "%i" in result.stdout


@needs_tools("getent")
def test_home_is_derived_from_passwd_when_unset(tmp_path: Path):
    import pwd

    me = pwd.getpwuid(os.getuid())
    unit = tmp_path / "robothor-home.service"
    unit.write_text("[Service]\nUser=robothor\nReadWritePaths=%h/.config/gog\n")
    env = base_env(ROBOTHOR_SERVICE_HOME=None, ROBOTHOR_SERVICE_USER=me.pw_name)
    result = render(unit, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ReadWritePaths={me.pw_dir}/.config/gog\n" in result.stdout


# ── Renderer: failure modes ──────────────────────────────────────────────────


def test_fails_without_service_user(sample_unit: Path):
    result = render(sample_unit, base_env(ROBOTHOR_SERVICE_USER=None))
    assert result.returncode != 0
    assert "ROBOTHOR_SERVICE_USER" in result.stderr


def test_fails_without_workspace(sample_unit: Path):
    result = render(sample_unit, base_env(ROBOTHOR_WORKSPACE=None))
    assert result.returncode != 0
    assert "ROBOTHOR_WORKSPACE" in result.stderr


def test_fails_when_home_needed_but_unresolvable(tmp_path: Path):
    unit = tmp_path / "robothor-h.service"
    unit.write_text("[Service]\nUser=robothor\nReadWritePaths=%h/.config/gws\n")
    env = base_env(
        ROBOTHOR_SERVICE_HOME=None,
        ROBOTHOR_SERVICE_USER="no-such-user-zz9",
    )
    result = render(unit, env)
    assert result.returncode != 0
    assert "home" in result.stderr.lower()


def test_env_file_fallback_resolves_unset_vars(tmp_path: Path):
    env_file = tmp_path / "robothor.env"
    env_file.write_text(f"ROBOTHOR_WORKSPACE={WS}\nROBOTHOR_SERVICE_USER={USER}\n")
    unit = tmp_path / "robothor-envfile.service"
    unit.write_text("[Service]\nUser=robothor\nWorkingDirectory=/opt/robothor\n")
    env = base_env(
        ROBOTHOR_WORKSPACE=None,
        ROBOTHOR_SERVICE_USER=None,
        ROBOTHOR_SERVICE_HOME=None,
        ROBOTHOR_ENV_FILE=str(env_file),
    )
    result = render(unit, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"WorkingDirectory={WS}\n" in result.stdout
    assert f"User={USER}\n" in result.stdout


def test_unknown_robothor_var_fails_the_render(tmp_path: Path):
    """A `${ROBOTHOR_*}` spelling the renderer does not know must fail loudly —
    systemd cannot expand it, so letting it through installs a broken unit."""
    unit = tmp_path / "robothor-mystery.service"
    unit.write_text("[Service]\nUser=robothor\nExecStart=${ROBOTHOR_MYSTERY}/bin/run\n")
    result = render(unit, base_env())
    assert result.returncode != 0
    assert "ROBOTHOR_MYSTERY" in result.stderr or "placeholder" in result.stderr.lower()


# ── Installer: --root install ────────────────────────────────────────────────

#: Every mirrored drop-in directory, and the closed set of .conf files in it.
#:
#: A drop-in directory is a closed set because it is where production posture
#: lives outside the unit file. The engine's live copy had accumulated twelve
#: `.bak-*`/`.pre-*` files plus two drop-ins (onfailure, restart-forever) that
#: existed ONLY on the box — installed by hand, mirrored nowhere, therefore not
#: reproducible on a rebuild. The bridge, orchestrator and vision directories
#: were the same story one unit over: seven hand-written .conf files, two of
#: which (zz-rls.conf) carry the RLS posture and one (zz-bind-loopback.conf)
#: the fix for an unauthenticated 0.0.0.0 bind. Pinning the sets here means a
#: new drop-in has to be added deliberately, in a reviewed diff.
EXPECTED_DROPINS: dict[str, set[str]] = {
    # No restart-forever.conf here, deliberately: robothor-autonomy.service
    # carries a START LIMIT instead. It is opt-in, nothing depends on it, and
    # a permanent misconfiguration (runtime dir not 0700, socket bound, no
    # Chromium) was an endless five-second loop. Stopping loudly beats
    # grinding quietly — which is the opposite trade to the engine's.
    "robothor-autonomy.service.d": {
        "browser-host.conf",
        "onfailure.conf",
    },
    # The host-exec unit runs from the release tree, not the checkout; its
    # release.conf points ExecStart/WorkingDirectory/PYTHONPATH there.
    "robothor-host-exec.service.d": {
        "release.conf",
    },
    "robothor-engine.service.d": {
        "boot-guard.conf",
        "hardening.conf",
        "onfailure.conf",
        "restart-forever.conf",
        "upgrade-rip-flags.conf",
        "zz-claude-code.conf",
        "zz-sandbox.conf",
        # Background lane for cron/workflow/hook runs. Live since 2026-12-04,
        # hand-written in /etc/systemd/system and mirrored nowhere, so doctor
        # filed host.unit_drift:unmirrored-dropin against it. Two slots starved
        # the PR review intake whenever a long agent run and a review were both
        # in flight; the count is this box tuning, not a platform default.
        "zzzzzzz-background-lane.conf",
    },
    "robothor-bridge.service.d": {
        "onfailure.conf",
        "restart-forever.conf",
    },
    "robothor-orchestrator.service.d": {
        "instance-env.conf",
        "onfailure.conf",
        "restart-forever.conf",
        "zz-bind-loopback.conf",
        "zz-rls.conf",
    },
    "robothor-vision.service.d": {
        "onfailure.conf",
        "restart-forever.conf",
        "zz-rls.conf",
    },
}

EXPECTED_INSTALLED = [
    "robothor-engine.service",
    "robothor-bridge.service",
    "robothor-secrets.service",
    "robothor-restart.path",
    "robothor-backup-local.timer",
    "robothor-alert@.service",
    "robothor-liveness.service",
    "robothor-liveness.timer",
    "robothor-bench-rotation.service",
    "robothor-bench-rotation.timer",
    "robothor-backup-volume-guard.service",
    "robothor-backup-volume-guard.timer",
] + [f"{d}/{conf}" for d, confs in EXPECTED_DROPINS.items() for conf in sorted(confs)]


def test_the_set_of_mirrored_dropin_dirs_is_closed():
    """A drop-in directory that appears in infra/systemd/ without a line in
    EXPECTED_DROPINS is a directory nothing pins — which is how the engine's
    grew two untracked files."""
    present = {p.name for p in UNIT_DIR.glob("robothor-*.service.d") if p.is_dir()}
    assert present == set(EXPECTED_DROPINS)


@pytest.mark.parametrize("dirname", sorted(EXPECTED_DROPINS), ids=lambda d: d)
def test_dropin_dir_is_a_closed_set(dirname: str):
    """Exactly the pinned .conf mirrors, no more and no fewer."""
    present = {p.name for p in (UNIT_DIR / dirname).glob("*.conf")}
    assert present == EXPECTED_DROPINS[dirname]


@pytest.mark.parametrize("dirname", sorted(EXPECTED_DROPINS), ids=lambda d: d)
def test_dropin_dir_carries_no_backup_files(dirname: str):
    """`.bak-*`/`.pre-*` copies are how the live directory became unreadable;
    they must never be mirrored into the repo."""
    strays = [p.name for p in (UNIT_DIR / dirname).iterdir() if p.is_file() and p.suffix != ".conf"]
    assert not strays, f"backup/scratch files in the drop-in mirror: {strays}"


ONFAILURE_MIRRORS = sorted(d for d, confs in EXPECTED_DROPINS.items() if "onfailure.conf" in confs)


@pytest.mark.parametrize("dirname", ONFAILURE_MIRRORS, ids=lambda d: d)
def test_onfailure_dropin_matches_its_other_installer_byte_for_byte(dirname: str):
    """Two installers write this file — scripts/install_onfailure_alerts.sh
    (for every paged unit) and scripts/install-units.sh (from these mirrors).
    If they disagree by one byte they overwrite each other in turn and the
    drift check flaps forever, so every mirror is pinned to the generator's
    heredoc."""
    generator = (REPO_ROOT / "scripts" / "install_onfailure_alerts.sh").read_text()
    body = generator.split("<<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0] + "\n"
    mirror = (UNIT_DIR / dirname / "onfailure.conf").read_text()
    assert mirror == body


def test_claude_code_dropin_makes_only_the_host_login_writable():
    """Coding jobs on the host Claude Code login refresh it under ~/.claude and
    rewrite ~/.claude.json; ProtectHome=read-only would turn that into a job
    that fails on its first token refresh. Optional (`-`) paths, absolute
    service-home placeholders (never %h, which is /root in a system unit), and
    nothing broader than those two entries."""
    body = directives(
        (UNIT_DIR / "robothor-engine.service.d" / "zz-claude-code.conf").read_text()
    ).strip()
    assert body.splitlines() == [
        "[Service]",
        "ReadWritePaths=-/home/robothor/.claude",
        "ReadWritePaths=-/home/robothor/.claude.json",
        "ProtectKernelTunables=no",
        "ProtectKernelLogs=no",
    ]


def test_claude_code_dropin_lifts_exactly_the_proc_overmounts_and_wins():
    """Claude Code's Bash sandbox mounts a fresh /proc in a user + pid
    namespace; the kernel refuses that while ProtectKernelTunables= or
    ProtectKernelLogs= overmount /proc (each alone breaks it — observed
    2026-10-05). The drop-in turns off those two and nothing else, and must
    sort after every drop-in that turns them on, or it silently loses."""
    dropins = UNIT_DIR / "robothor-engine.service.d"
    ours = "zz-claude-code.conf"
    relaxed = {
        line
        for line in directives((dropins / ours).read_text()).splitlines()
        if line.startswith("Protect")
    }
    assert relaxed == {"ProtectKernelTunables=no", "ProtectKernelLogs=no"}
    for other in sorted(dropins.glob("*.conf")):
        text = directives(other.read_text())
        if other.name != ours and any(
            f"{d}=yes" in text for d in ("ProtectKernelTunables", "ProtectKernelLogs")
        ):
            assert other.name < ours, f"{other.name} sorts after {ours} and would re-enable it"
    hardening = directives((dropins / "hardening.conf").read_text())
    for kept in ("NoNewPrivileges=yes", "ProtectKernelModules=yes", "ProtectControlGroups=yes"):
        assert kept in hardening or kept in (UNIT_DIR / "robothor-engine.service").read_text()


def test_restart_forever_dropins_agree_on_their_directives():
    """The comment header explains why THIS unit restarts forever and so
    differs per unit; the directives must not. A drop-in that sets a different
    key is a drop-in that does something else and should not share the name."""
    bodies = {
        dirname: directives((UNIT_DIR / dirname / "restart-forever.conf").read_text()).strip()
        for dirname, confs in EXPECTED_DROPINS.items()
        if "restart-forever.conf" in confs
    }
    assert len(bodies) == 4, bodies
    assert len(set(bodies.values())) == 1, bodies
    assert set(bodies.values()) == {"[Unit]\nStartLimitIntervalSec=0"}, bodies


def test_installs_rendered_units_into_root(tmp_path: Path):
    result = run_install(tmp_path, base_env())
    assert result.returncode == 0, result.stdout + result.stderr

    system_dir = tmp_path / "etc" / "systemd" / "system"
    for name in EXPECTED_INSTALLED:
        dest = system_dir / name
        assert dest.exists(), f"{dest} was not installed\n{result.stdout}"
        mode = dest.stat().st_mode & 0o777
        assert mode == 0o644, f"{dest} mode is {oct(mode)}, expected 0644"

    engine = directives((system_dir / "robothor-engine.service").read_text())
    assert f"ExecStart={WS}/venv/bin/python" in engine
    assert f"User={USER}" in engine
    assert "${" not in engine
    assert "%h" not in engine


def test_installer_never_installs_delphi_units(tmp_path: Path):
    result = run_install(tmp_path, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    system_dir = tmp_path / "etc" / "systemd" / "system"
    delphi = list(system_dir.rglob("delphi*"))
    assert not delphi, f"delphi units are instance-land, must not install: {delphi}"
    for installed in system_dir.rglob("*"):
        if installed.is_file():
            rel = installed.relative_to(system_dir)
            assert str(rel).startswith("robothor-"), f"unexpected install: {rel}"


def test_installer_second_run_reports_unchanged(tmp_path: Path):
    first = run_install(tmp_path, base_env())
    assert first.returncode == 0, first.stdout + first.stderr
    second = run_install(tmp_path, base_env())
    assert second.returncode == 0, second.stdout + second.stderr
    assert "unchanged" in second.stdout
    assert "updated" not in second.stdout
    assert "installed" not in second.stdout.replace("[install-units]", "")


def test_installer_restores_hand_edited_unit(tmp_path: Path):
    first = run_install(tmp_path, base_env())
    assert first.returncode == 0, first.stdout + first.stderr
    target = tmp_path / "etc" / "systemd" / "system" / "robothor-engine.service"
    pristine = target.read_text()
    target.write_text(pristine + "\n# hand edit, should be overwritten\n")

    second = run_install(tmp_path, base_env())
    assert second.returncode == 0, second.stdout + second.stderr
    assert "updated" in second.stdout
    assert target.read_text() == pristine, "a drifted installed unit must be restored"


def test_installer_fails_loudly_when_env_unresolvable(tmp_path: Path):
    result = run_install(tmp_path, base_env(ROBOTHOR_SERVICE_USER=None))
    assert result.returncode != 0
    assert "ROBOTHOR_SERVICE_USER" in result.stdout + result.stderr


def test_verify_is_skipped_under_root_test_mode(tmp_path: Path):
    """--root is test mode: systemd-analyze verify checks binaries exist on the
    target box, so it must not gate a test-root install. PATH-stub
    systemd-analyze to prove it is never invoked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "verify-was-called"
    stub = bin_dir / "systemd-analyze"
    stub.write_text(f"#!/usr/bin/env bash\ntouch {marker}\nexit 1\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    env = base_env()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    root = tmp_path / "root"
    result = run_install(root, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not marker.exists(), "systemd-analyze verify must be skipped under --root"


# ── Repo templates ───────────────────────────────────────────────────────────


def repo_units() -> list[Path]:
    """Git-TRACKED unit templates only. Gitignored instance units (e.g. a
    local delphi service with a real User=) legitimately sit in infra/systemd/
    on a dev box; they are not platform templates and must not fail the
    template gates."""
    tracked = subprocess.run(
        ["git", "ls-files", "--", "infra/systemd"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        cwd=REPO_ROOT,
    ).stdout.splitlines()
    tracked_paths = {REPO_ROOT / line for line in tracked if line}
    units = sorted(
        p
        for pattern in ("robothor-*.service", "robothor-*.timer", "robothor-*.path")
        for p in UNIT_DIR.glob(pattern)
        if p in tracked_paths
    )
    units += sorted(p for p in UNIT_DIR.glob("robothor-*.service.d/*.conf") if p in tracked_paths)
    assert units, "no tracked unit templates found in infra/systemd/"
    return units


def directives(text: str) -> str:
    """Unit-file content minus comment lines — comments may legitimately
    DISCUSS a placeholder (e.g. 'never write %h here') and are passed
    through the renderer untouched."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", ";")))


@pytest.mark.parametrize("unit", repo_units(), ids=lambda p: p.name)
def test_repo_units_render_installable(unit: Path):
    """Render every repo robothor-* unit; nothing unexpanded may survive.
    This is the drift gate: a template placeholder the renderer does not
    handle means the installed unit would be broken."""
    result = render(unit, base_env())
    assert result.returncode == 0, f"{unit.name}: {result.stdout}{result.stderr}"
    rendered = directives(result.stdout)
    assert "${" not in rendered, f"{unit.name}: unexpanded ${{...}} survives rendering"
    assert "%h" not in rendered, f"{unit.name}: %h survives rendering (== /root in system units)"
    for line in rendered.splitlines():
        assert line not in ("User=robothor", "Group=robothor"), (
            f"{unit.name}: placeholder service account survives rendering"
        )
    assert "/opt/robothor" not in rendered, f"{unit.name}: workspace placeholder survives"
    assert "/home/robothor" not in rendered, f"{unit.name}: home placeholder survives"


@pytest.mark.parametrize("unit", repo_units(), ids=lambda p: p.name)
def test_repo_templates_use_canonical_spellings(unit: Path):
    """Template convention (infra/systemd/README.md): /opt/robothor is THE
    workspace placeholder, /home/robothor THE home placeholder, robothor THE
    service account. No `${ROBOTHOR_*}` (systemd cannot expand it — verify
    fails) and no `%h` (expands to /root in system units — a past incident)."""
    text = directives(unit.read_text())
    assert "${ROBOTHOR_" not in text, (
        f"{unit.name}: use /opt/robothor, not ${{ROBOTHOR_WORKSPACE}} — systemd "
        "cannot expand it and systemd-analyze verify fails on it"
    )
    assert "%h" not in text, (
        f"{unit.name}: %h is /root in system units (documented incident) — use "
        "/opt/robothor for the workspace or /home/robothor for the service home"
    )
    for line in text.splitlines():
        if line.startswith(("User=", "Group=")):
            account = line.split("=", 1)[1].strip()
            assert account in {"robothor", "postgres", "root"}, (
                f"{unit.name}: {line!r} hardcodes an instance account — use the "
                "robothor placeholder (rendered to ROBOTHOR_SERVICE_USER)"
            )
    for home in re.findall(r"/home/[A-Za-z0-9._-]+", text):
        assert home == "/home/robothor", (
            f"{unit.name}: {home} is an instance home path — use /home/robothor "
            "(the placeholder) or /opt/robothor for workspace paths"
        )


def test_execstart_never_relies_on_bare_env_lookup():
    """`/usr/bin/env python` (or any bare command) is unrunnable under
    systemd: units get PATH=/usr/bin:/bin, which has no `python` on Ubuntu
    and no venv entry points. Every ExecStart must use an absolute
    interpreter/binary path (env is fine when it only sets VAR=val before an
    absolute path). Live incident 2026-08-20: installing the templates took
    down the bridge and orchestrator with status=127."""
    for unit in repo_units():
        # join systemd line continuations so multiline ExecStarts parse whole
        text = unit.read_text().replace("\\\n", " ")
        for line in text.splitlines():
            if not line.startswith(("ExecStart=", "ExecStartPre=")):
                continue
            cmd = line.split("=", 1)[1].lstrip("-@:+!").strip()
            parts = cmd.split()
            if not parts:
                continue
            if parts[0].endswith("/env"):
                # env is fine only for VAR=val assignments before an absolute path
                real = next((p for p in parts[1:] if "=" not in p or p.startswith("/")), "")
                assert real.startswith("/"), (
                    f"{unit.name}: {line!r} relies on PATH lookup of {real!r} — "
                    "systemd units must use absolute paths"
                )
            else:
                assert parts[0].startswith("/"), (
                    f"{unit.name}: {line!r} does not use an absolute path"
                )


# ── Secrets ordering ─────────────────────────────────────────────────────────
# /run/robothor/secrets.env is decrypted by exactly one thing, and until
# robothor-secrets.service existed that thing was the ENGINE's ExecStartPre.
# Every other consumer loads the file as `EnvironmentFile=-` — optional — so a
# service that started before the engine started WITHOUT its secrets and never
# said so. On 2026-09-03 the box rebooted at 02:51, robothor-bridge started at
# 02:51:12, the engine came up hours later, and the bridge spent eight days
# refusing every SSO login with 403 because GENUS_BRIDGE_SSO_SECRET was simply
# not in its environment.
#
# The fix is an ordering point, not a retry: a oneshot that loads the secrets,
# and the long-running consumers requiring it. `Requires=` and not `Wants=` on
# purpose — a bridge with no secrets cannot complete a login, so failing to
# start is more honest than starting broken. An instance with no SOPS file is
# unaffected because the loader's `env` backend succeeds with an empty file; it
# used to be unaffected because a ConditionPathExists SKIPPED the unit, which
# also skipped it on instances that DID have secrets, just not encrypted ones.

SECRETS_UNIT = "robothor-secrets.service"

# The long-running services that load secrets at boot. The timer-driven
# oneshots also read secrets.env, but they fire minutes-to-hours after boot and
# are ordered by their timers; they are deliberately out of scope here.
SECRETS_CONSUMERS = [
    "robothor-engine.service",
    "robothor-bridge.service",
    "robothor-app.service",
    "robothor-orchestrator.service",
]


def test_secrets_unit_exists_and_runs_the_secrets_loader():
    unit = UNIT_DIR / SECRETS_UNIT
    assert unit.exists(), f"{SECRETS_UNIT} is the ordering point — it must exist"
    text = directives(unit.read_text())
    assert "Type=oneshot" in text
    assert "RemainAfterExit=yes" in text, (
        "without RemainAfterExit the unit is inactive the moment it finishes, "
        "and Requires= on it would re-run the load for every consumer"
    )
    # Derived from the engine rather than hardcoded: the invariant is that the
    # oneshot and the consumers run the SAME script, so that a consumer
    # restarted on its own after a rotation gets exactly what the boot did.
    engine_pre = [
        line
        for line in directives((UNIT_DIR / "robothor-engine.service").read_text()).splitlines()
        if line.startswith("ExecStartPre=") and "secrets" in line
    ]
    assert len(engine_pre) == 1, (
        f"expected one secrets ExecStartPre on the engine, got {engine_pre}"
    )
    loader = engine_pre[0].split("=", 1)[1]
    assert f"ExecStart={loader}" in text, (
        f"the oneshot must run the SAME script the engine's ExecStartPre runs ({loader})"
    )
    assert "ConditionPathExists=" not in text, (
        "this unit must not condition itself on a secrets file. It did, on "
        "/etc/robothor/secrets.enc.json, which SKIPPED the only unit that "
        "populates secrets.env on every instance that does not use SOPS — i.e. "
        "on exactly the instances the file and env backends exist for. What "
        "keeps it from FAILING there is the loader's env backend, which writes "
        "an empty file (tests/test_load_secrets.py)."
    )
    assert "OnFailure=robothor-alert@%n.service" in text, (
        "a failed load now leaves FOUR services in 'dependency failed' with "
        "Restart=always never firing — nothing retries it, so it must page"
    )


# The oneshot's [Service] keys that are its own operational shape rather than
# confinement. EVERYTHING else must be a directive the engine already applies to
# the same script — see the parity check below. Allowlisting the operational
# keys (rather than enumerating the sandbox ones) is the difference between a
# ratchet and a snapshot: a closed list of today's fourteen sandbox directives
# would wave through RestrictNamespaces=, SystemCallFilter=, PrivateNetwork=,
# and every other one nobody has thought of yet.
SECRETS_UNIT_OWN_KEYS = frozenset(
    {
        "Type",
        "RemainAfterExit",
        "User",
        "Group",
        "WorkingDirectory",
        "EnvironmentFile",
        "ExecStart",
        "RuntimeDirectory",
        "RuntimeDirectoryMode",
        "RuntimeDirectoryPreserve",
        "OnFailure",
        "ConditionPathExists",
    }
)


def service_section(text: str) -> list[str]:
    """The directive lines of a unit's [Service] section, comments stripped."""
    lines: list[str] = []
    section = ""
    for line in directives(text).splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
        elif section == "[Service]" and "=" in stripped:
            lines.append(stripped)
    return lines


def unshared_service_directives(oneshot: str, engine: str) -> list[str]:
    """[Service] lines of *oneshot*, outside the allowlist, absent from *engine*."""
    engine_lines = set(service_section(engine))
    return [
        line
        for line in service_section(oneshot)
        if line.split("=", 1)[0] not in SECRETS_UNIT_OWN_KEYS and line not in engine_lines
    ]


def test_secrets_unit_applies_no_confinement_the_engine_does_not():
    """No sandboxing the engine does not already apply to the same script.

    scripts/decrypt-secrets.sh has run in production for months as
    robothor-engine.service's ExecStartPre, and a unit's [Service] sandboxing
    applies to ExecStartPre exactly as it does to ExecStart. So every directive
    here that is not this unit's own operational shape must appear VERBATIM on
    the engine unit — otherwise the first start of this oneshot is an untested
    four-service gamble, which is the opposite of what it exists for.
    """
    strays = unshared_service_directives(
        (UNIT_DIR / SECRETS_UNIT).read_text(),
        (UNIT_DIR / "robothor-engine.service").read_text(),
    )
    assert not strays, (
        f"{SECRETS_UNIT} applies confinement robothor-engine.service does not: {strays}. "
        "Either add it to the engine unit first (where the script demonstrably "
        "runs under it), or add the key to SECRETS_UNIT_OWN_KEYS if it is "
        "operational rather than confinement."
    )


def test_the_parity_check_catches_confinement_nobody_has_thought_of_yet():
    """Probe the gate, don't trust its silence.

    The previous version of this check iterated a closed list of the fourteen
    sandbox directives in use, so a NEW one would have sailed through green —
    a control that passes because it is not looking. Fire a real violation at
    it with a directive that appears in neither unit.
    """
    oneshot = "[Service]\nType=oneshot\nExecStart=/bin/true\nRestrictNamespaces=yes\n"
    engine = "[Service]\nExecStart=/bin/true\n"
    assert unshared_service_directives(oneshot, engine) == ["RestrictNamespaces=yes"]


def test_the_parity_check_reads_only_the_service_section():
    """[Unit] directives are ordering and conditions, not confinement, and the
    two units legitimately differ there — a check that compared whole files
    would fail on Description= and have to be loosened until it meant nothing."""
    oneshot = "[Unit]\nDescription=Secrets\n\n[Service]\nType=oneshot\nProtectClock=yes\n"
    engine = "[Unit]\nDescription=Engine\n\n[Service]\nProtectClock=yes\n"
    assert unshared_service_directives(oneshot, engine) == []


def test_secrets_unit_does_not_relax_the_runtime_directory():
    """/run/robothor is 0750 on a live box and holds files that are not 0600
    (model-breaker-alerts.json is 0644). 0755 here would quietly make every
    one of them world-readable."""
    text = directives((UNIT_DIR / SECRETS_UNIT).read_text())
    for line in text.splitlines():
        if line.startswith("RuntimeDirectoryMode="):
            assert line == "RuntimeDirectoryMode=0750", line


@pytest.mark.parametrize("name", SECRETS_CONSUMERS, ids=lambda n: n)
def test_secrets_consumers_are_ordered_after_the_secrets_unit(name: str):
    text = directives((UNIT_DIR / name).read_text())
    assert f"Requires={SECRETS_UNIT}" in text, (
        f"{name} loads /run/robothor/secrets.env but does not require the unit "
        "that writes it — it can start before the file exists"
    )
    assert f"After={SECRETS_UNIT}" in text, (
        f"{name}: Requires= without After= is not an ordering, only a pull-in — "
        "systemd may still start them in parallel"
    )


@pytest.mark.parametrize("name", SECRETS_CONSUMERS, ids=lambda n: n)
def test_secrets_environment_file_stays_optional(name: str):
    """The ordering is the fix; `EnvironmentFile=-` keeps its optional
    semantics so a skipped decrypt (no SOPS file) still starts the service."""
    text = directives((UNIT_DIR / name).read_text())
    assert "EnvironmentFile=-/run/robothor/secrets.env" in text


# ── Repo tmpfiles templates ──────────────────────────────────────────────────
# infra/systemd/ has been gated since the renderer landed; infra/tmpfiles/ never
# was. So infra/tmpfiles/robothor-restart.conf shipped with a real operator
# username in its positional user/group columns, and nothing caught it:
#
#   * render-unit.sh's account rules are anchored to exact `User=`/`Group=`
#     lines, and a tmpfiles row's account columns are POSITIONAL.
#   * check_instance_leak.py's /home/<user>/ pattern does not match a bare name.
#   * install-units.sh copied the file RAW, deliberately bypassing the renderer,
#     so on any other instance the request directory would be chowned to an
#     account that does not exist and the restart broker would silently break.

TMPFILES_DIR = REPO_ROOT / "infra" / "tmpfiles"

# Mirrors the set in test_repo_templates_use_canonical_spellings. `robothor` is
# the PLACEHOLDER (rendered to $ROBOTHOR_SERVICE_USER); postgres and root exist
# on every box; `-` means "leave it alone".
CANONICAL_ACCOUNTS = {"robothor", "postgres", "root", "-"}


def repo_tmpfiles() -> list[Path]:
    """Git-TRACKED tmpfiles.d templates."""
    tracked = subprocess.run(
        ["git", "ls-files", "--", "infra/tmpfiles"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        cwd=REPO_ROOT,
    ).stdout.splitlines()
    confs = sorted(REPO_ROOT / line for line in tracked if line.endswith(".conf"))
    assert confs, "no tracked tmpfiles templates found in infra/tmpfiles/"
    return confs


def tmpfiles_rows(text: str) -> list[list[str]]:
    """Field-split non-comment rows: TYPE PATH MODE USER GROUP AGE ARGUMENT."""
    rows = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 5 and fields[1].startswith("/"):
            rows.append(fields)
    return rows


def render_tmpfiles(src: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(RENDER), "--tmpfiles", str(src)],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


@pytest.mark.parametrize("conf", repo_tmpfiles(), ids=lambda p: p.name)
def test_repo_tmpfiles_use_canonical_account(conf: Path):
    """An instance username in a positional account column is invisible to
    every other gate in this file."""
    rows = tmpfiles_rows(conf.read_text())
    assert rows, f"{conf.name}: no tmpfiles rows parsed — check the format"
    for fields in rows:
        for column, value in (("user", fields[3]), ("group", fields[4])):
            assert value in CANONICAL_ACCOUNTS, (
                f"{conf.name}: {column} column names {value!r}, an instance "
                "account — use the `robothor` placeholder (rendered to "
                "ROBOTHOR_SERVICE_USER by render-unit.sh --tmpfiles)"
            )


@pytest.mark.parametrize("conf", repo_tmpfiles(), ids=lambda p: p.name)
def test_repo_tmpfiles_render_installable(conf: Path):
    """The drift gate: the placeholder must actually be substituted, or the
    runtime directory is chowned to an account that may not exist."""
    result = render_tmpfiles(conf, base_env())
    assert result.returncode == 0, f"{conf.name}: {result.stdout}{result.stderr}"
    for fields in tmpfiles_rows(result.stdout):
        assert fields[3] in (USER, "-"), f"{conf.name}: user column {fields[3]!r}"
        assert fields[4] in (USER, "-"), f"{conf.name}: group column {fields[4]!r}"
        assert "robothor" not in (fields[3], fields[4]), (
            f"{conf.name}: placeholder account survives rendering"
        )


@pytest.mark.parametrize("conf", repo_tmpfiles(), ids=lambda p: p.name)
def test_repo_tmpfiles_have_no_instance_home_paths(conf: Path):
    text = "\n".join(
        line for line in conf.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    for home in re.findall(r"/home/[A-Za-z0-9._-]+", text):
        assert home == "/home/robothor", f"{conf.name}: {home} is an instance home path"


def test_tmpfiles_runtime_paths_are_not_mangled(tmp_path: Path):
    """/run/robothor is a real runtime path, not a placeholder. Guards against
    'fixing' the positional-account problem with a blanket word swap."""
    conf = tmp_path / "robothor-x.conf"
    conf.write_text("d /run/robothor/requests 0700 robothor robothor -\n")
    result = render_tmpfiles(conf, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "/run/robothor/requests" in result.stdout


def test_tmpfiles_other_accounts_are_untouched(tmp_path: Path):
    conf = tmp_path / "robothor-pg.conf"
    conf.write_text("d /run/pg 0700 postgres postgres -\n")
    result = render_tmpfiles(conf, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "postgres postgres" in result.stdout


def test_tmpfiles_flag_does_not_change_unit_rendering(sample_unit: Path):
    """--tmpfiles must not alter unit-file behaviour; the rules are disjoint."""
    plain = render(sample_unit, base_env())
    flagged = render_tmpfiles(sample_unit, base_env())
    assert plain.stdout == flagged.stdout


def test_positional_account_is_invisible_without_the_flag(tmp_path: Path):
    """Documents the bug the flag exists for: render-unit.sh's User=/Group=
    rules are exact-line anchored, so a tmpfiles conf through the PLAIN
    renderer emits the placeholder verbatim — which is why piping it through
    unchanged would have looked fixed while chowning to a bogus account."""
    conf = tmp_path / "robothor-x.conf"
    conf.write_text("d /run/x 0700 robothor robothor -\n")
    result = render(conf, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "robothor robothor" in result.stdout, (
        "if this now renders, the flag is redundant — delete it and this test"
    )


def test_installs_every_tracked_tmpfiles_conf(tmp_path: Path):
    """The installer used to name robothor-restart.conf literally, so the
    SECOND tmpfiles template (robothor-backup-state.conf, which creates the
    last-good marker directory the backup guard reads) would have been added to
    the repo, gated by every test above, and never installed on any box — an
    inert control with a full set of passing tests.
    """
    result = run_install(tmp_path, base_env())
    assert result.returncode == 0, result.stdout + result.stderr
    installed = tmp_path / "etc/tmpfiles.d"
    for conf in repo_tmpfiles():
        dest = installed / conf.name
        assert dest.exists(), f"{conf.name} was never installed\n{result.stdout}"
        assert dest.stat().st_mode & 0o777 == 0o644
        rows = tmpfiles_rows(dest.read_text())
        assert rows, f"{conf.name}: no tmpfiles row installed"
        for fields in rows:
            assert fields[3] in (USER, "-") and fields[4] in (USER, "-"), (
                f"{conf.name}: unrendered account {fields}"
            )


def test_installs_the_privileged_helper_and_tmpfiles_conf(tmp_path: Path):
    """The broker needs both, and neither is a systemd unit — so nothing else
    in this file covers them. Delete both installer blocks and every other test
    here still passes."""
    result = run_install(tmp_path, base_env())
    assert result.returncode == 0, result.stdout + result.stderr

    helper = tmp_path / "usr/local/lib/robothor/robothor-restart-handler.sh"
    assert helper.exists(), result.stdout
    assert helper.stat().st_mode & 0o777 == 0o755

    conf = tmp_path / "etc/tmpfiles.d/robothor-restart.conf"
    assert conf.exists(), result.stdout
    assert conf.stat().st_mode & 0o777 == 0o644
    rows = tmpfiles_rows(conf.read_text())
    assert rows, f"no tmpfiles row installed:\n{conf.read_text()}"
    fields = rows[0]
    assert fields[3] == USER and fields[4] == USER, f"unrendered account: {fields}"


def test_every_unit_runs_python_from_the_workspace_venv():
    """One interpreter per workspace.

    The bridge unit once pointed at ``crm/bridge/venv``, a second venv nobody
    provisions from the lockfile; the bridge imports the platform package, so
    every new core dependency (pydantic-settings, argon2) was missing there
    until a request reached the import and the unit crash-looped. Any unit
    that runs Python runs the workspace venv's interpreter.
    """
    offenders = []
    for unit in sorted(UNIT_DIR.glob("robothor-*.service")):
        for line in unit.read_text().splitlines():
            if not line.startswith("ExecStart"):
                continue
            if "python" in line and "/opt/robothor/venv/bin/python" not in line:
                offenders.append(f"{unit.name}: {line}")
    assert not offenders, "units running a Python other than the workspace venv:\n" + "\n".join(
        offenders
    )


def test_success_exit_status_names_the_signal_rather_than_its_number():
    """SuccessExitStatus=15 does not mean SIGTERM.

    systemd reads a bare number in this list as an EXIT STATUS and a name as a
    SIGNAL. So 15 whitelists a process that *exited* 15 and leaves the one
    *killed by* SIGTERM — the case the paged always-on units declare it for
    (tests/test_pager_hardening.py) — still filed as a failure, with nothing in
    the unit to say the directive is not doing what it looks like it does.
    Signal names need systemd 240+; this fleet runs 255.

    SuccessExitStatus=143 is left alone: a Node process exits 128+15 on
    SIGTERM, which really is an exit status (robothor-app.service).
    """
    signal_numbers = {"2": "SIGINT", "9": "SIGKILL", "15": "SIGTERM"}
    offenders = []
    for unit in sorted(UNIT_DIR.glob("robothor-*.service")) + sorted(
        UNIT_DIR.glob("robothor-*.service.d/*.conf")
    ):
        for line in directives(unit.read_text()).splitlines():
            if not line.startswith("SuccessExitStatus="):
                continue
            offenders.extend(
                f"{unit.name}: {line}  (did you mean {signal_numbers[token]}?)"
                for token in line.split("=", 1)[1].split()
                if token in signal_numbers
            )
    assert not offenders, (
        "SuccessExitStatus= entries read as exit statuses, not signals:\n" + "\n".join(offenders)
    )


# ── One restart transaction per deploy ───────────────────────────────────────
#
# 2026-09-17 08:55, an ordinary deploy: `install-units.sh`, `daemon-reload`,
# `systemctl restart robothor-secrets`, then `systemctl restart robothor-engine
# robothor-bridge robothor-orchestrator robothor-app` 1.65 s later. The first
# command propagated a restart to every unit that Requires= the secrets oneshot;
# the second superseded those start jobs while the engine's and orchestrator's
# ExecStartPre (load-secrets.sh) were 18 ms in. systemd judges a killed CONTROL
# process by EXIT_CLEAN_COMMAND, where SIGTERM is not clean, so both units logged
# `Control process exited, code=killed, status=15/TERM` → `Failed with result
# 'signal'` → OnFailure= paged, for a deploy the operator had just asked for.
# The main processes were "Deactivated successfully" one line earlier.
#
# The fix is to restart each unit ONCE: a single `systemctl restart` naming the
# secrets unit and all its dependents is one transaction, inside which the
# propagated and the explicit restart jobs merge. The installer therefore
# derives that set from the rendered units and either prints it as one command
# or, with --restart, runs it as one command.


def install_fake_systemctl(tmp_path: Path) -> Path:
    """A systemctl stand-in. Records every invocation, one line per call;
    answers `show -p Job --value <unit>` from <tmp>/jobs (one `<unit> <id>`
    line per queued job); `restart` exits 1 when <tmp>/fail-restart exists;
    `is-active <unit>` prints `active`, or `failed` when the unit is named in
    <tmp>/failed-units."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "systemctl.log"
    jobs = tmp_path / "jobs"
    jobs.touch()
    (bindir / "systemctl").write_text(
        "#!/usr/bin/env bash\n"
        f'printf \'%s\\n\' "$*" >> "{log}"\n'
        'case "$1" in\n'
        f'    show) awk -v u="${{*: -1}}" \'$1 == u {{ print $2 }}\' "{jobs}" ;;\n'
        f'    restart) [ -e "{tmp_path / "fail-restart"}" ] && exit 1 ;;\n'
        f'    is-active) if grep -qxF "$2" "{tmp_path / "failed-units"}" 2>/dev/null; '
        "then echo failed; exit 3; else echo active; fi ;;\n"
        "esac\n"
        "exit 0\n"
    )
    (bindir / "systemctl").chmod(0o755)
    return log


def restart_env(tmp_path: Path) -> dict[str, str]:
    env = base_env()
    env["PATH"] = f"{tmp_path / 'bin'}:{env['PATH']}"
    env["ROBOTHOR_RESTART_LOCK"] = str(tmp_path / "restart.lock")
    return env


def restart_calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [
        line.split()[1:] for line in log.read_text().splitlines() if line.startswith("restart ")
    ]


def secrets_dependents() -> set[str]:
    """Every repo unit that Requires= the secrets oneshot — the units a
    `systemctl restart robothor-secrets` restarts by propagation."""
    return {
        unit.name
        for unit in UNIT_DIR.glob("robothor-*.service")
        if "Requires=robothor-secrets.service" in directives(unit.read_text())
    }


def test_the_secrets_unit_has_dependents_to_coalesce():
    assert len(secrets_dependents()) >= 2, "the coalescing tests would be testing nothing"


def test_installer_prints_exactly_one_restart_command(tmp_path: Path):
    """Without --restart the installer still restarts nothing — but the
    follow-up it prints is ONE command naming the secrets unit and every
    dependent, never a secrets restart followed by a consumers restart."""
    result = run_install(tmp_path / "root", base_env())
    assert result.returncode == 0, result.stdout + result.stderr

    lines = [line for line in result.stdout.splitlines() if "systemctl restart" in line]
    assert len(lines) == 1, f"expected one restart command, got:\n{result.stdout}"
    named = set(lines[0].split("systemctl restart", 1)[1].split())
    assert "robothor-secrets.service" in named
    assert secrets_dependents() <= named, (
        f"the printed restart omits dependents: {secrets_dependents() - named}"
    )
    assert "again" in result.stdout or "second" in result.stdout, (
        "the installer must tell the caller not to issue a second restart"
    )


@needs_tools("flock")
def test_installer_with_restart_flag_issues_one_transaction(tmp_path: Path):
    """--restart: daemon-reload, then a SINGLE `systemctl restart` naming the
    secrets unit and all its dependents, each exactly once."""
    log = install_fake_systemctl(tmp_path)

    result = run_install(tmp_path / "root", restart_env(tmp_path), "--restart")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = log.read_text().splitlines()
    restarts = [c for c in calls if c.split()[0] == "restart"]
    assert len(restarts) == 1, f"expected one restart transaction, systemctl saw:\n{calls}"
    units = restarts[0].split()[1:]
    assert len(units) == len(set(units)), f"a unit is named twice: {units}"
    assert "robothor-secrets.service" in units
    assert secrets_dependents() <= set(units)
    assert calls.index("daemon-reload") < calls.index(restarts[0]), (
        "the restart must follow the daemon-reload, or it starts the OLD units"
    )
    assert [c for c in calls if c.split()[0] in ("start", "stop", "try-restart")] == [], (
        "nothing but the one restart may touch a unit"
    )


def test_installer_without_restart_flag_never_calls_systemctl(tmp_path: Path):
    """The default is unchanged: the installer restarts nothing (test mode
    also skips the tmpfiles apply, which is the one other systemctl-family
    call it makes)."""
    log = install_fake_systemctl(tmp_path)

    result = run_install(tmp_path / "root", restart_env(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not log.exists(), f"systemctl was called without --restart:\n{log.read_text()}"


@needs_tools("flock")
def test_restart_leaves_a_unit_with_a_queued_job_to_that_job(tmp_path: Path):
    """The restart broker may have a restart of the engine in flight (the
    engine writes the legacy trigger itself). A deploy restart on top of it
    is the superseding job that kills ExecStartPre — so the unit is left to
    the job it already has, loudly, and the rest go in the one transaction."""
    log = install_fake_systemctl(tmp_path)
    (tmp_path / "jobs").write_text("robothor-engine.service 4242\n")

    result = run_install(tmp_path / "root", restart_env(tmp_path), "--restart")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = restart_calls(log)
    assert len(calls) == 1, calls
    assert "robothor-engine.service" not in calls[0]
    assert "robothor-secrets.service" in calls[0]
    assert "robothor-engine.service" in result.stdout and "4242" in result.stdout, (
        "a skipped unit must be reported, not silently left out"
    )


@needs_tools("flock")
def test_restart_with_every_unit_queued_restarts_nothing(tmp_path: Path):
    log = install_fake_systemctl(tmp_path)
    units = ["robothor-secrets.service", *secrets_dependents()]
    (tmp_path / "jobs").write_text("".join(f"{u} 7\n" for u in units))

    result = run_install(tmp_path / "root", restart_env(tmp_path), "--restart")
    assert result.returncode == 0, result.stdout + result.stderr
    assert restart_calls(log) == []


@needs_tools("flock")
def test_restart_holds_the_brokers_lock(tmp_path: Path):
    """The deploy and the broker take the SAME lock, so neither can enqueue
    a restart while the other's transaction is being decided."""
    import fcntl
    import time

    log = install_fake_systemctl(tmp_path)
    env = restart_env(tmp_path)
    lock = Path(env["ROBOTHOR_RESTART_LOCK"]).open("w")  # noqa: SIM115 - released explicitly below
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        proc = subprocess.Popen(
            ["bash", str(INSTALL), "--root", str(tmp_path / "root"), "--restart"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                assert proc.poll() is None, "the installer finished while the lock was held"
                time.sleep(0.05)
            assert restart_calls(log) == [], "a restart was issued while the broker held the lock"
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
        out, err = proc.communicate(timeout=60)
    finally:
        lock.close()
    assert proc.returncode == 0, out + err
    assert len(restart_calls(log)) == 1


@needs_tools("flock")
def test_a_failed_restart_is_reported_per_unit_and_exits_nonzero(tmp_path: Path):
    """`set -e` must not abort the report mid-way: after the transaction is
    enqueued every unit's state is printed, and the exit code says failure."""
    install_fake_systemctl(tmp_path)
    (tmp_path / "fail-restart").touch()
    (tmp_path / "failed-units").write_text("robothor-engine.service\n")

    result = run_install(tmp_path / "root", restart_env(tmp_path), "--restart")

    assert result.returncode != 0
    for unit in ["robothor-secrets.service", *secrets_dependents()]:
        assert unit in result.stdout, f"no status line for {unit}:\n{result.stdout}"
    assert "robothor-engine.service: failed" in result.stdout
    assert "robothor-secrets.service: active" in result.stdout


def test_installer_and_broker_share_the_lock_line():
    """One lock, spelled identically in both scripts: the broker is installed
    outside the repo and cannot source a shared file at runtime, so the test
    is what keeps the two defaults from drifting apart."""
    handler = (REPO_ROOT / "infra" / "bin" / "robothor-restart-handler.sh").read_text()
    installer = INSTALL.read_text()
    line = 'LOCK_FILE="${ROBOTHOR_RESTART_LOCK:-/run/lock/robothor-restart.lock}"'
    assert line in handler and line in installer
    for lock_line in RESTART_LOCK_LINES:
        assert lock_line in handler and lock_line in installer, lock_line
    # Never open the lock for writing: see test_an_existing_lock_another_user_owns.
    assert "exec 9>" not in handler and "exec 9>" not in installer


#: How both scripts take the lock, spelled identically. Create it only when
#: absent (noclobber is O_EXCL), then open it READ-ONLY: flock works on any fd.
RESTART_LOCK_LINES = (
    '(set -C; : >"$LOCK_FILE") 2>/dev/null || true',
    'exec 9<"$LOCK_FILE"',
    "flock 9",
)


def _unwritable_lock(env: dict[str, str]) -> Path:
    """The lock as root meets it under fs.protected_regular=2: it exists, in
    sticky /run/lock, owned by the service user (tmpfiles.d creates it), and an
    O_CREAT/O_WRONLY open of it is refused. A read-only file reproduces the
    refusal for a non-root test."""
    lock = Path(env["ROBOTHOR_RESTART_LOCK"])
    lock.write_text("")
    lock.chmod(0o444)
    return lock


@needs_tools("flock")
@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_an_existing_lock_another_user_owns_does_not_abort_the_restart(tmp_path: Path):
    """Observed 2026-10-05: `exec 9>"$LOCK_FILE"` failed with "Permission
    denied" for root on the service user's lock, and the restart step aborted."""
    log = install_fake_systemctl(tmp_path)
    env = restart_env(tmp_path)
    _unwritable_lock(env)
    result = run_install(tmp_path / "root", env, "--restart")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(restart_calls(log)) == 1


@needs_tools("flock")
@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_the_broker_takes_an_existing_lock_it_cannot_write(tmp_path: Path):
    handler = REPO_ROOT / "infra" / "bin" / "robothor-restart-handler.sh"
    install_fake_systemctl(tmp_path)
    env = restart_env(tmp_path)
    _unwritable_lock(env)
    requests = tmp_path / "requests"
    requests.mkdir()
    env["ROBOTHOR_RESTART_REQUEST_DIR"] = str(requests)
    result = subprocess.run(
        ["bash", str(handler)], capture_output=True, text=True, timeout=30, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_tools("flock")
def test_a_missing_lock_is_created(tmp_path: Path):
    install_fake_systemctl(tmp_path)
    env = restart_env(tmp_path)
    result = run_install(tmp_path / "root", env, "--restart")
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(env["ROBOTHOR_RESTART_LOCK"]).exists()
