#!/usr/bin/env python3
"""Pre-commit hook: detect instance-specific data in platform files.

Scans staged files for patterns that indicate personal identity, hardcoded
paths, or instance configuration that should live in brain/ or .env instead
of tracked platform code.

Exit code 0 = clean, 1 = leaks found.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

# Paths that are instance-specific — never scan these
INSTANCE_PATHS = {
    "brain/",
    "local/",
    ".robothor/",
    ".env",
    "CHANGELOG.md",
    # Dated agent session transcripts — they quote the operator's shell history
    # verbatim and are never edited again. They are session artifacts, not
    # platform docs.
    "docs/superpowers/plans/",
}

# Generated/vendored files — skip entirely (package names false-positive as emails)
GENERATED_FILES = {
    "pnpm-lock.yaml",
    "yarn.lock",
    "package-lock.json",
    "Pipfile.lock",
    "poetry.lock",
}

# Patterns to detect (compiled regexes)
LEAK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Hardcoded home directory paths
    (re.compile(r"/home/\w+/"), "hardcoded home path — use $ROBOTHOR_WORKSPACE or Path.home()"),
    (re.compile(r"/Users/\w+/"), "hardcoded home path — use $ROBOTHOR_WORKSPACE or Path.home()"),
    # Phone numbers (US format). Boundary guards on both sides: without them
    # this fired inside UUID-shaped fixture ids ('…-0000-0000-0000-…' contains
    # 000-000 0000) and flagged any PR that merely touched a file containing a
    # UUID literal. A match embedded in a longer digit/hex/hyphen run is an
    # identifier, not a phone number.
    (
        re.compile(r"(?<![\d.\-])\+?1?\s*[-.(]?\d{3}[-.)]\s*\d{3}[-.]?\d{4}(?![\d.\-])"),
        "possible phone number — move to brain/CLAUDE.md or .env",
    ),
    # Street addresses
    (
        re.compile(
            r"\d+\s+\w+\s+(Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Way|Boulevard|Blvd)\b",
            re.IGNORECASE,
        ),
        "possible street address — move to brain/CLAUDE.md",
    ),
]

# Vendors that belong to one operator's instance, not to the platform. Each
# was removed from core by decision (Apollo, 2026-08-21) or extracted to a
# plugin (Princess Freya, Impetus One, 2026-08-27), and each left prose behind
# — dead schema headers, hardcoded adapter tool names, an example URL pointing
# at one operator's SaaS tenant — that made core look like it still supported
# the vendor. tests/test_core_instance_boundary.py is the same gate at CI
# scope; this is the pre-commit half, so a name is caught before it lands.
#
# Scoped to VENDOR_SCANNED_ROOTS below rather than the whole tree: the rest of
# docs/ and scripts/ carry dated incident write-ups and probe records naming
# these vendors as historical fact, and rewriting history is not the goal.
RETIRED_VENDOR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"apollo", re.IGNORECASE),
        "retired vendor 'Apollo' — core ships only what every instance needs",
    ),
    (
        re.compile(r"princess\s+freya|\bfreya\b", re.IGNORECASE),
        "instance integration 'Princess Freya' — belongs in a plugin, not core",
    ),
    (
        re.compile(r"impetus", re.IGNORECASE),
        "instance integration 'Impetus One' — belongs in an adapter, not core",
    ),
]

# Platform roots the vendor patterns apply to. Mirrors PLATFORM_ROOTS in
# tests/test_core_instance_boundary.py — keep the two in step;
# test_the_roots_match_the_boundary_test asserts it. `agents/skills/` is in
# scope because a skill is executable instruction, not documentation;
# `docs/workflows/` and `docs/agents/` because the engine runs what is in them.
VENDOR_SCANNED_ROOTS = (
    "robothor/",
    "crm/",
    "app/src/",
    "infra/",
    "helm/",
    "templates/",
    "agents/skills/",
    "docs/workflows/",
    "docs/agents/",
)

# Two names this repository shows by itself: its organization, in its public
# address, and the ticket key that ends every commit subject. Anywhere else the
# first is a private repository, a host, a namespace or a secret path, and the
# second is a ticket, so what a reader or an instance gets uses neither: every
# Markdown file and SHIPPED_ROOTS. The release workflows and the deployment's
# own chart values name the real deployment because they run it.
OWN_NAME_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"ironsail(?!-llc/(?:genus-os|charts)(?![\w-])|-llc\.github\.io\b)", re.IGNORECASE
        ),
        "names the organization outside this repository's public address — use a made-up name",
    ),
    (
        re.compile(r"\bGEN-\d+\b"),
        "names a ticket — say what changed instead",
    ),
]
SHIPPED_ROOTS = (
    "docs/",
    "templates/",
    "agents/",
    "examples/",
    "helm/genus-os/templates/",
    "helm/genus-os/values.yaml",
)

# systemd-tmpfiles.d(5) / sysusers.d(5) row: TYPE PATH MODE USER GROUP AGE ARG.
# The account columns are POSITIONAL — no `User=` prefix — so neither the
# unit-file convention nor the /home/<user>/ pattern can see an instance
# username there. infra/tmpfiles/robothor-restart.conf shipped exactly that way
# and every gate passed it.
#
# Matched by the SHAPE of the line, not by the word: the repo says "robothor"
# everywhere legitimately. The shape (single-letter type + absolute path +
# octal mode + two identifiers) is specific enough that prose, Python and
# `ls -l` output cannot match it.
TMPFILES_ROW_RE = re.compile(
    r"^\s*[a-zA-Z][+!=^\-]*\s+/\S+\s+(?:[0-7]{3,4}|-)\s+"
    r"(?P<user>[A-Za-z_][A-Za-z0-9_-]*|-)\s+"
    r"(?P<group>[A-Za-z_][A-Za-z0-9_-]*|-)(?:\s|$)"
)

# systemd unit account directive. Applied ONLY to unit-shaped files: in Python
# a bare `Group = None` would otherwise match.
UNIT_ACCOUNT_RE = re.compile(
    r"^\s*(?P<key>User|Group)\s*=\s*(?P<account>[A-Za-z_][A-Za-z0-9_-]*)\s*$"
)
UNIT_SUFFIXES = (".service", ".timer", ".path", ".socket", ".mount", ".target", ".slice")

# The only accounts a platform template may name. Mirrors the set in
# tests/test_install_units.py::test_repo_templates_use_canonical_spellings —
# `robothor` is the PLACEHOLDER rendered to $ROBOTHOR_SERVICE_USER at install
# time; postgres/root/nobody exist on every box; `-` means "leave it alone".
PERMITTED_ACCOUNTS = {"robothor", "postgres", "root", "nobody", "-"}

# Email pattern — checked separately with allowlist
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
SAFE_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "anthropic.com",  # Co-Authored-By lines
    "users.noreply.github.com",
}


def _load_allowlist() -> set[str]:
    """Load additional safe patterns from allowlist file."""
    allowlist_path = Path(__file__).parent / "instance_leak_allowlist.yaml"
    if not allowlist_path.exists():
        return set()
    patterns = set()
    for line in allowlist_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            # Simple line-based format: one pattern per line
            patterns.add(line)
    return patterns


def _is_instance_path(path: str) -> bool:
    """Check if a file path is in an instance-specific directory."""
    return any(path.startswith(prefix) or path == prefix.rstrip("/") for prefix in INSTANCE_PATHS)


def _check_file(path: str, content: str, allowlist: set[str]) -> list[str]:
    """Check a file's content for instance data leaks. Returns list of warnings."""
    warnings = []
    scan_vendors = path.startswith(VENDOR_SCANNED_ROOTS)
    scan_own_names = path.endswith(".md") or path.startswith(SHIPPED_ROOTS)

    for line_num, line in enumerate(content.splitlines(), 1):
        # Vendor names are checked BEFORE the documentation-comment skip
        # below: a dead comment header naming a retired vendor is precisely
        # the residue this catches, and "# Apollo.io — see the example" would
        # otherwise walk straight through.
        #
        # THE TWO HALVES OF THIS GATE ARE NOT EQUIVALENT, and vendor names are
        # where they diverge most. The pre-commit half loads
        # instance_leak_allowlist.yaml, and any line containing one of its
        # strings is skipped here, vendor patterns included. `--ci` also
        # loads the allowlist, but
        # tests/test_instance_leak_check.py calls this with an EMPTY one, so a
        # line the hook waves through can still fail a test. That is the
        # intended direction (the stricter check is the one that gates), but
        # do not read a green pre-commit run as proof the tree is clean.
        if scan_vendors and not any(allow in line for allow in allowlist):
            for pattern, message in RETIRED_VENDOR_PATTERNS:
                if pattern.search(line):
                    warnings.append(f"  {path}:{line_num} — {message}")
                    break

        # No allowlist here: its `github.com/` entry would let the address of
        # a private repository through.
        if scan_own_names:
            for pattern, message in OWN_NAME_PATTERNS:
                if pattern.search(line):
                    warnings.append(f"  {path}:{line_num} — {message}")

        # Skip comments that are clearly documentation references
        stripped = line.strip()
        if stripped.startswith("#") and "example" in stripped.lower():
            continue

        # Check regex patterns
        for pattern, message in LEAK_PATTERNS:
            if pattern.search(line):
                # Check allowlist
                if any(allow in line for allow in allowlist):
                    continue
                warnings.append(f"  {path}:{line_num} — {message}")
                break  # One warning per line

        if not any(allow in line for allow in allowlist):
            row = TMPFILES_ROW_RE.match(line)
            if row:
                for column in ("user", "group"):
                    account = row.group(column)
                    if account not in PERMITTED_ACCOUNTS:
                        warnings.append(
                            f"  {path}:{line_num} — tmpfiles {column} column names "
                            f"'{account}' — use the `robothor` placeholder "
                            "(rendered by scripts/render-unit.sh --tmpfiles)"
                        )

            if path.endswith(UNIT_SUFFIXES) or ".service.d/" in path:
                unit = UNIT_ACCOUNT_RE.match(line)
                if unit and unit.group("account") not in PERMITTED_ACCOUNTS:
                    warnings.append(
                        f"  {path}:{line_num} — {unit.group('key')}= names "
                        f"'{unit.group('account')}', an instance account — use "
                        "`robothor` (rendered to ROBOTHOR_SERVICE_USER)"
                    )

        # Check emails
        for email_match in EMAIL_RE.finditer(line):
            email = email_match.group(0).lower()
            domain = email.split("@", 1)[1] if "@" in email else ""
            # RFC 2606 reserves the whole `.example` TLD for documentation and
            # test data, with the same guarantee example.com carries: it can
            # never be registered, so it can never be a real person.
            # `alice@spam-domain.example` is a fixture, and flagging it made
            # the gate red on any PR that merely touched the file holding it.
            if domain in SAFE_EMAIL_DOMAINS or domain.endswith(".example"):
                continue
            if any(allow in email for allow in allowlist):
                continue
            warnings.append(
                f"  {path}:{line_num} — email address '{email}' — use @example.com for test data"
            )

    return warnings


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False).stdout


def _target_files(mode: str, base: str | None) -> list[tuple[str, str | None]]:
    """``(path, git_rev_or_None)`` for each file to scan.

    Three modes, one scanner:

    default  staged files, read from the index — the pre-commit hook.
    --ci     everything this branch changed against the merge base, read from
             the working tree (the checkout IS the PR head). Same set a
             reviewer sees in the diff, and the same set the hook sees, so
             local and CI agree.
    --all    every tracked file. A deliberate cleanup pass, NOT a merge gate:
             the tree carries pre-existing warnings (mostly test-fixture
             emails) that would make a whole-tree gate red on day one and
             disabled within a week.
    """
    if mode == "all":
        return [(f, None) for f in _git("ls-files").splitlines() if f]
    if mode == "ci":
        ref = base or os.environ.get("GITHUB_BASE_REF") or ""
        base_ref = f"origin/{ref}" if ref and not ref.startswith("origin/") else (ref or "")
        if not base_ref or not _git("rev-parse", "--verify", "--quiet", base_ref).strip():
            base_ref = "origin/main"
        if not _git("rev-parse", "--verify", "--quiet", base_ref).strip():
            # push-to-main run: a squash of an already-scanned PR. Cheap backstop.
            base_ref = "HEAD~1"
        changed = _git("diff", "--name-only", "--diff-filter=ACMR", f"{base_ref}...HEAD")
        return [(f, None) for f in changed.splitlines() if f]
    staged = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    return [(f, "") for f in staged.splitlines() if f]


def main() -> int:
    """Scan for instance data leaks (CLAUDE.md rule #1)."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--ci", action="store_true", help="scan files changed against the merge base"
    )
    group.add_argument("--all", action="store_true", help="scan every tracked file")
    parser.add_argument("--base", help="base ref for --ci (default origin/$GITHUB_BASE_REF)")
    args = parser.parse_args()

    mode = "ci" if args.ci else "all" if args.all else "staged"
    targets = _target_files(mode, args.base)

    if not targets:
        return 0

    allowlist = _load_allowlist()
    all_warnings: list[str] = []

    for path, rev in targets:
        if _is_instance_path(path):
            continue
        if Path(path).name in GENERATED_FILES:
            continue

        if rev == "":
            # Staged content, not the working tree.
            content_result = subprocess.run(
                ["git", "show", f":{path}"],
                capture_output=True,
                text=True,
            )
            if content_result.returncode != 0:
                continue
            content = content_result.stdout
        else:
            try:
                content = Path(path).read_text(encoding="utf-8", errors="replace")
            except (OSError, UnicodeDecodeError):
                continue

        # Only check text files
        if "\x00" in content[:1024]:
            continue

        warnings = _check_file(path, content, allowlist)
        all_warnings.extend(warnings)

    if all_warnings:
        print("INSTANCE DATA LEAK — the following lines contain personal/instance data:")
        print("Move to brain/CLAUDE.md, .env, or use generic test fixtures.\n")
        for w in all_warnings:
            print(w)
        print(f"\n{len(all_warnings)} issue(s) found. See docs/PLATFORM_INSTANCE.md for guidance.")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
