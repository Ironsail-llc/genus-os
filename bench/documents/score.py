"""Read every document of the corpus and count what came back right.

A fact is right when the text says it, in the order the document says it. A
document is right when all its facts are. Each document is read in small parts
through the cursor, so the score also covers the joins between parts.

What a scanned page *says* is read by the instance's own vision model, which
is not part of this score: here a scan counts as right when the reader reports
the page as a scan instead of leaving it out.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import bench.documents.hard  # noqa: F401 - adds its cases to CASES
from bench.documents.corpus import CASES, Case, Fact

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Characters per part. Small, so the long documents are cut many times.
PART_CHARS = 4_000


@dataclass(frozen=True)
class CaseResult:
    id: str
    right: int
    total: int
    failures: list[str]


def _squash(text: str) -> str:
    return " ".join(text.split())


def _find(text: str, fact: Fact, start: int) -> int:
    """Where ``fact`` ends in ``text``, looking from ``start``; -1 if nowhere."""
    if fact.kind == "line":
        # Leading blanks matter (an empty first column); trailing ones do not.
        found = re.compile(rf"^{re.escape(fact.text.rstrip())}[ \t]*$", re.MULTILINE).search(
            text, start
        )
    else:
        words = r"\s+".join(re.escape(w) for w in fact.text.split())
        found = re.compile(words).search(text, start)
    return found.end() if found else -1


def check(text: str, facts: Iterable[Fact]) -> list[str]:
    """One message per fact that does not hold."""
    failures: list[str] = []
    at = 0
    for fact in facts:
        if fact.kind == "absent":
            # A tab in the fact means "not as separate cells": compare as it is.
            tabbed = "\t" in fact.text
            if fact.text in text if tabbed else _squash(fact.text) in _squash(text):
                failures.append(f"should not be there: {fact.text!r}")
            continue
        end = _find(text, fact, at)
        if end >= 0:
            at = end
        elif _find(text, fact, 0) >= 0:
            failures.append(f"out of order: {fact.text!r}")
        else:
            failures.append(f"missing {fact.kind}: {fact.text!r}")
    return failures


def read_all(case: Case) -> tuple[str, list[int]]:
    """The document's whole text, joined from its parts, and its scanned pages."""
    from robothor.engine.documents import read_document

    raw = case.build()
    parts: list[str] = []
    scanned: set[int] = set()
    cursor: str | None = None
    while True:
        part = read_document(
            raw,
            case.filename,
            cursor=cursor,
            max_chars=PART_CHARS,
            allow_macros=case.allow_macros,
        )
        parts.append(part.text)
        scanned.update(part.scanned_pages)
        if part.next_cursor is None:
            return "".join(parts), sorted(scanned)
        cursor = part.next_cursor


def run_case(case: Case) -> CaseResult:
    total = len(case.facts) + 1  # the scanned pages are one fact, also when there are none
    try:
        text, scanned = read_all(case)
    except Exception as exc:  # noqa: BLE001 - a reader that raises scores zero, loudly
        return CaseResult(case.id, 0, total, [f"{type(exc).__name__}: {exc}"])
    failures = check(text, case.facts)
    if scanned != case.scanned_pages:
        failures.append(f"scanned pages {scanned}, expected {case.scanned_pages}")
    return CaseResult(case.id, total - len(failures), total, failures)


def run(cases: Iterable[Case] = CASES) -> dict[str, Any]:
    results = [run_case(c) for c in cases]
    right = sum(r.right for r in results)
    total = sum(r.total for r in results)
    clean = sum(not r.failures for r in results)
    return {
        "documents": len(results),
        "documents_right": clean,
        "documents_percent": round(100 * clean / len(results), 1),
        "facts": total,
        "facts_right": right,
        "facts_percent": round(100 * right / total, 1),
        "failures": {r.id: r.failures for r in results if r.failures},
    }


def main(argv: list[str] | None = None) -> int:
    """Print the score; exit 1 when it is under the target."""
    parser = argparse.ArgumentParser(description="Score the document reader.")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    parser.add_argument("--target", type=float, default=95.0, help="documents right, in percent")
    args = parser.parse_args(argv)
    score = run()
    if args.json:
        print(json.dumps(score, indent=2, ensure_ascii=False))
    else:
        print(
            f"documents {score['documents_right']}/{score['documents']} "
            f"({score['documents_percent']}%)  "
            f"facts {score['facts_right']}/{score['facts']} ({score['facts_percent']}%)"
        )
        for name, failures in score["failures"].items():
            for failure in failures:
                print(f"  {name}: {failure}")
    return 0 if score["documents_percent"] >= args.target else 1
