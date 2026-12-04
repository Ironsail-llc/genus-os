"""Cooldown stamps that outlive the process, for alerts raised once per start.

``alerts.alert`` dedups repeats of an ``alert_id`` in memory, which is right
for a condition a running engine re-detects and useless for one it checks once
at startup: every restart is a fresh process with an empty map, so an engine
crash-looping under ``Restart=always`` pages every few seconds.

This keeps "paged at T" on disk under the same convention the unit-failure
sender (``scripts/send_failure_alert.sh``) uses: ``ROBOTHOR_ALERT_STATE_DIR``
(tmpfs by default, so it clears on reboot), a fallback when the engine's user
cannot write it (see :func:`fallback_candidates`), and
``ROBOTHOR_ALERT_COOLDOWN_SECONDS``. Wall clock (file mtime), not monotonic time, because the reader is a later process.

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
import tempfile
import time
from pathlib import Path

from robothor.engine.log_fields import short_reason

logger = logging.getLogger(__name__)


def _private(directory: Path) -> bool:
    """A real directory (not a symlink) that no group or other user can write.

    Anyone who can write the stamp directory can create or refresh a stamp and
    suppress a page nobody received. ``mkdir(mode=0o700, exist_ok=True)`` does
    not chmod a directory that already exists, so the mode is checked, not
    assumed -- as ``scripts/send_failure_alert.sh`` re-checks its fallback.
    """
    if directory.is_symlink() or not directory.is_dir():
        return False
    return directory.stat().st_mode & 0o022 == 0


def _trusted(directory: Path) -> bool:
    """A private directory this user owns: the rule for a fallback the engine
    created (or finds) itself."""
    return _private(directory) and directory.stat().st_uid == os.getuid()


def fallback_candidates(primary: Path, configured: str) -> list[Path]:
    """Where the engine keeps its stamps when it cannot write ``primary``, in order.

    The unit-failure pager runs as root and creates ``primary`` ``root:root
    0755``, so the engine's service user usually lands here. A configured
    ``ROBOTHOR_ALERT_FALLBACK_STATE_DIR`` is the only candidate when set.
    Otherwise the first is a sibling of ``primary`` in the runtime directory
    the engine may write (``/run/robothor`` on the systemd install, preserved
    across restarts), and only then the temp dir: the engine unit has
    ``PrivateTmp=yes``, which systemd discards on every restart, so a stamp
    there cannot hold a page across a crash loop. In a container the temp dir
    survives a container restart, so it stays the last resort. (The shell
    pager also tries ``$XDG_RUNTIME_DIR``; a service has no login session.)
    """
    if configured:
        return [Path(configured)]
    return [
        primary.parent / "engine-alert-cooldown",
        Path(tempfile.gettempdir()) / f"robothor-alert-cooldown-{os.getuid()}",
    ]


def _state_dir() -> Path | None:
    from robothor.settings import get_settings

    ops = get_settings().ops
    primary = Path(ops.alert_state_dir)
    with contextlib.suppress(OSError):
        primary.mkdir(mode=0o755, parents=True, exist_ok=True)
    # The shared dir is root's by design (the root-run pager creates it 0755),
    # so its owner is not checked: only that it is private and writable by us.
    # Writable by us and by no group or other means we own it, or we are root.
    if _private(primary) and os.access(primary, os.W_OK):
        return primary
    for candidate in fallback_candidates(primary, ops.alert_fallback_state_dir):
        with contextlib.suppress(OSError):
            candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _trusted(candidate) and os.access(candidate, os.W_OK):
            return candidate
    return None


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
        logger.warning(
            "alert cooldown for %s unreadable (%s: %s); paging",
            alert_id,
            type(exc).__name__,
            short_reason(exc),
        )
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
        logger.warning(
            "could not stamp alert cooldown for %s: %s: %s",
            alert_id,
            type(exc).__name__,
            short_reason(exc),
        )
