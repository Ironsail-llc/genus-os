"""Every place that can create a sign-in account is pinned.

With ``GENUS_SSO_INVITATION_ONLY`` on, a sign-in must not create an account.
That holds because exactly one sign-in path inserts one (``_jit_provision``)
and it checks the setting. A new INSERT, or a new caller of ``jit_provision``,
reds this test so that its author decides whether the setting applies.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSERT = re.compile(r"INSERT\s+INTO\s+user_accounts", re.IGNORECASE)
CALL = re.compile(r"(?<!def )(?<![\w`])(?:accounts\.)?jit_provision\(")

#: file -> INSERT statements in it.
INSERTS = {
    # create_account (an admin's invite), _jit_provision (SSO sign-in, which
    # checks the setting), bootstrap_owner_account (the operator's own row).
    "robothor/auth/accounts.py": 3,
    # `genus user add`, a shell on the appliance.
    "robothor/cli/user.py": 1,
}
JIT_CALLERS = {"crm/bridge/routers/auth.py": 1}


def _count(pattern: re.Pattern[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for top in ("robothor", "crm"):
        for path in sorted((REPO_ROOT / top).rglob("*.py")):
            if "tests" in path.parts or path.name.startswith("test_"):
                continue
            hits = len(pattern.findall(path.read_text(encoding="utf-8")))
            if hits:
                found[path.relative_to(REPO_ROOT).as_posix()] = hits
    return found


def test_only_known_code_creates_a_sign_in_account():
    assert _count(INSERT) == INSERTS


def test_sso_exchange_is_the_only_caller_of_jit_provision():
    assert _count(CALL) == JIT_CALLERS
