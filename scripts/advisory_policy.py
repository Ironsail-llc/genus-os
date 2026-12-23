"""When a dependency advisory blocks CI: at once, or after a deadline.

A change that brings in a flawed version is blocked. A flaw newly published
for a version that is already on the base branch is not that change's doing,
and the released product carries it either way, so it warns until a deadline
set by its severity and blocks after that. SECURITY.md states the policy.

"Already on the base branch" means the same package and version, wherever it is
installed: a second npm dependency on a flawed version that main already ships
gets the deadline too.

Used by check_pip_audit.py and check_npm_audit.py.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import tomllib
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
#: Days from the advisory's review to the day it blocks. A severity that is
#: missing or unknown gets the shortest.
DEADLINE_DAYS = {"CRITICAL": 3, "HIGH": 7, "MODERATE": 30, "LOW": 30}

Packages = set[tuple[str, str]]


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    advisory_id: str


def now() -> datetime:
    return datetime.now(UTC)


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(ref: str | None, name: str) -> str:
    """The lockfile in the working tree, or at a git ref."""
    if ref is None:
        return (REPO_ROOT / name).read_text(encoding="utf-8")
    return subprocess.run(
        ["git", "show", f"{ref}:{name}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def python_packages(lock: str) -> Packages:
    return {
        (normalize(p["name"]), p.get("version", "")) for p in tomllib.loads(lock).get("package", [])
    }


def npm_packages(lock: str) -> Packages:
    return {
        (path.rpartition("node_modules/")[2], entry.get("version", ""))
        for path, entry in json.loads(lock)["packages"].items()
        if path
    }


def fetch_advisory(advisory_id: str) -> dict:
    url = f"https://api.osv.dev/v1/vulns/{advisory_id}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                return json.load(response)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)
    raise AssertionError("unreachable")


def deadline(advisory: dict) -> datetime:
    details = advisory.get("database_specific") or {}
    # Reviewed, not published: an advisory can be published long before the
    # audit tools start reporting it.
    seen = datetime.fromisoformat(details.get("github_reviewed_at") or advisory["published"])
    days = DEADLINE_DAYS.get(str(details.get("severity", "")).upper(), min(DEADLINE_DAYS.values()))
    return seen + timedelta(days=days)


def blocks(finding: Finding, base: Packages, head: Packages) -> bool:
    """Print the verdict on one finding; True when it must fail the job."""
    what = f"{finding.package} {finding.version}: {finding.advisory_id}"
    key = (finding.package, finding.version)
    if key in head and key not in base:
        print(f"::error::{what} is added by this change. Use a fixed version.")
        return True
    try:
        due = deadline(fetch_advisory(finding.advisory_id))
    except (OSError, ValueError, KeyError) as exc:
        print(f"::error::{what}: could not look up its deadline ({exc!r}), so it blocks.")
        return True
    if now() > due:
        print(f"::error::{what} passed its deadline on {due:%Y-%m-%d}. See SECURITY.md.")
        return True
    print(f"::warning::{what} is already on the base branch. It blocks after {due:%Y-%m-%d}.")
    return False
