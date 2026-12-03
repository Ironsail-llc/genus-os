"""Cooldown stamps that outlive the process, for alerts raised once per start.

``alerts.alert`` dedups repeats of an ``alert_id`` in memory, which is right
for a condition a running engine re-detects and useless for one it checks once
at startup: every restart is a fresh process with an empty map, so an engine
crash-looping under ``Restart=always`` pages every few seconds.

This keeps "paged at T" on disk under the same convention the unit-failure
sender (``scripts/send_failure_alert.sh``) uses: ``ROBOTHOR_ALERT_STATE_DIR``
(tmpfs by default, so it clears on reboot), ``ROBOTHOR_ALERT_FALLBACK_STATE_DIR``
or a 0700 per-uid directory when the engine's user cannot write it, and ``ROBOTHOR_ALERT_COOLDOWN_SECONDS``. Wall
clock (file mtime), not monotonic time, because the reader is a later process.

Fails open everywhere: a stamp that cannot be read or written never suppresses
a page and never raises. A duplicate page is better than silence. Blocking file
I/O -- call it through ``asyncio.to_thread`` from a coroutine.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def _trusted(directory: Path) -> bool:
    """A real directory (not a symlink) owned by this user: anything else
    could let another local user plant a stamp and suppress a real page."""
    return (
        directory.is_dir() and not directory.is_symlink() and directory.stat().st_uid == os.getuid()
    )


def _state_dir() -> Path | None:
    from robothor.settings import get_settings

    ops = get_settings().ops
    primary = Path(ops.alert_state_dir)
    with contextlib.suppress(OSError):
        primary.mkdir(parents=True, exist_ok=True)
    if primary.is_dir() and os.access(primary, os.W_OK):
        return primary
    # The unit-failure sender also tries $XDG_RUNTIME_DIR first; a service has
    # no login session, and configuration is read through settings, so the
    # engine goes from the configured fallback straight to the per-uid dir.
    if ops.alert_fallback_state_dir:
        fallback = Path(ops.alert_fallback_state_dir)
    else:
        fallback = Path(f"/tmp/robothor-alert-cooldown-{os.getuid()}")  # noqa: S108 - per-uid, 0700, ownership checked
    fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
    return fallback if _trusted(fallback) else None


def _stamp(alert_id: str, condition: str) -> Path | None:
    directory = _state_dir()
    if directory is None:
        return None
    name = re.sub(r"[^A-Za-z0-9._-]", "_", alert_id)
    digest = hashlib.sha256(condition.encode()).hexdigest()[:8]
    return directory / f"{name}.{digest}"


def recently_paged(alert_id: str, condition: str) -> bool:
    """True when this alert, for this exact condition, was delivered inside the
    cooldown. Any error reads as False, so the caller pages."""
    try:
        from robothor.settings import get_settings

        stamp = _stamp(alert_id, condition)
        if stamp is None or not stamp.is_file():
            return False
        age = time.time() - stamp.stat().st_mtime
        return age < float(get_settings().engine.alert_cooldown_seconds)
    except Exception as exc:  # noqa: BLE001 - fail open: page rather than stay silent
        logger.warning("alert cooldown for %s unreadable (%s); paging", alert_id, exc)
        return False


def record_paged(alert_id: str, condition: str) -> None:
    """Stamp a delivered page. Never raises; a missing stamp means a repeat page."""
    try:
        stamp = _stamp(alert_id, condition)
        if stamp is None:
            logger.warning(
                "no trusted alert cooldown dir; %s will page on the next start", alert_id
            )
            return
        stamp.touch()
        os.utime(stamp)
    except Exception as exc:  # noqa: BLE001 - a stamp must never break startup
        logger.warning("could not stamp alert cooldown for %s: %s", alert_id, exc)
