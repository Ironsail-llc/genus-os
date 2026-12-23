#!/usr/bin/env python3
"""Gate CI on a `pip-audit --format json` report (rules: advisory_policy.py).

Usage:
    python3 scripts/check_pip_audit.py <report.json> --base <git ref>

Exits 1 when a finding blocks, or when the report cannot be read: an audit that
failed must not pass for one that found nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import advisory_policy as policy  # noqa: E402


def findings(report: dict) -> list[policy.Finding]:
    found = []
    for dependency in report["dependencies"]:
        for vuln in dependency.get("vulns", []):
            # The GitHub id is the one whose record carries a severity.
            ids = [vuln["id"], *vuln.get("aliases", [])]
            advisory_id = next((i for i in ids if i.startswith("GHSA-")), vuln["id"])
            name = policy.normalize(dependency["name"])
            found.append(policy.Finding(name, dependency["version"], advisory_id))
    return found


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--base", required=True, help="git ref this change is compared with")
    args = parser.parse_args(argv[1:])
    try:
        found = findings(json.loads(args.report.read_text()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::error::{args.report} is not a readable pip-audit report: {exc!r}")
        return 1
    base = policy.python_packages(policy.read_lock(args.base, "uv.lock"))
    head = policy.python_packages(policy.read_lock(None, "uv.lock"))
    verdicts = [policy.blocks(finding, base, head) for finding in found]
    print(f"pip-audit: {len(found)} advisory(ies), {sum(verdicts)} blocking")
    return int(any(verdicts))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
