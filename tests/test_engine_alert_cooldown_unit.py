"""The engine's alert-cooldown stamps must survive the engine's own restarts.

The startup migration page is held across restarts by a stamp on disk. The
shared state dir is created by the root-run unit-failure pager, so the engine
(a non-root service user) usually cannot write it and falls back. The engine
unit runs with ``PrivateTmp=yes``, and systemd discards that private /tmp
every time the service stops -- including the automatic restart of
``Restart=always``. A fallback under /tmp therefore pages on every start of a
crash loop. This reads the shipped unit and checks that the directory the
engine actually falls back to is neither under a wiped /tmp nor outside the
paths the sandbox lets it write.
"""

from __future__ import annotations

from pathlib import Path

from robothor.engine import alert_stamps
from robothor.settings.model import OpsSettings

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_UNIT = REPO_ROOT / "infra" / "systemd" / "robothor-engine.service"
ENGINE_DROPINS = REPO_ROOT / "infra" / "systemd" / "robothor-engine.service.d"


def _service_lines() -> list[tuple[str, str]]:
    files = [ENGINE_UNIT, *sorted(ENGINE_DROPINS.glob("*.conf"))]
    lines: list[tuple[str, str]] = []
    for path in files:
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith(("#", ";", "[")) and "=" in line:
                key, value = line.split("=", 1)
                lines.append((key.strip(), value.strip()))
    return lines


def _values(key: str) -> list[str]:
    return [value for k, value in _service_lines() if k == key]


def _within(path: Path, root: str) -> bool:
    root_path = Path(root.lstrip("-"))
    return path == root_path or root_path in path.parents


def test_the_engine_unit_still_has_a_private_tmp() -> None:
    """The premise: if this stops being true the guard below can relax."""
    assert "yes" in _values("PrivateTmp")


def test_the_engines_fallback_survives_a_restart_and_is_writable() -> None:
    primary = Path(OpsSettings().alert_state_dir)
    candidates = alert_stamps.fallback_candidates(primary, configured="")
    assert candidates, "no fallback candidates at all"

    durable = candidates[0]
    assert not _within(durable, "/tmp"), (
        f"the engine's first fallback {durable} is under /tmp, which PrivateTmp wipes on "
        "every restart, so the startup page would repeat on every start of a crash loop"
    )
    writable = _values("ReadWritePaths")
    assert any(_within(durable, root) for root in writable), (
        f"the engine's first fallback {durable} is outside its ReadWritePaths {writable}"
    )
