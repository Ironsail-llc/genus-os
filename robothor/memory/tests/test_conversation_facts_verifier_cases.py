"""Every case of the verifier's scripts (passes one to three), replayed.

``data/conversation_facts_verifier_cases.json`` holds each call the scripts
made: the model's raw answer, the window and its context, and the facts the
parse returned when they were ported. A change to trust, spans or dates that
moves any of them fails here, named by its case. Cases marked ``limit`` are
documented limits (see the module docstring of ``conversation_facts``): they
pin a label known to be wrong, so a fix shows up too, as a case to re-record.
The timing cases are left to the timing tests. No database and no model.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from robothor.memory.conversation_facts import ConversationTurn, parse_conversation_response

CASES = json.loads(
    (Path(__file__).parent / "data" / "conversation_facts_verifier_cases.json").read_text(
        encoding="utf-8"
    )
)


def _at(value: dict[str, Any] | None) -> datetime | None:
    if value is None:
        return None
    at = datetime.fromisoformat(value["iso"])
    return at.replace(tzinfo=ZoneInfo(value["tz"])) if value["tz"] else at


def _turn(t: dict[str, Any]) -> ConversationTurn:
    return ConversationTurn(
        t["ref"],
        t["role"],
        t["text"],
        _at(t["at"]),
        speaker=t["speaker"],
        author_is_owner=t["author_is_owner"],
    )


def _seen(out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("speaker_role", "about_user", "event_time", "turn_refs", "fact_text")
    return [
        {k: (f[k] if k != "event_time" or f[k] is None else str(f[k])) for k in keys} for f in out
    ]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_a_verifier_case_keeps_its_result(case: dict[str, Any]) -> None:
    out = parse_conversation_response(
        case["raw"],
        [_turn(t) for t in case["window"]],
        context=[_turn(t) for t in case["context"]],
    )
    assert _seen(out) == case["expected"], case["note"]


def test_the_documented_limits_are_the_ones_marked() -> None:
    limits = [c for c in CASES if c["limit"]]
    assert limits, "the limits are pinned, not dropped"
    assert all(any(f["speaker_role"] == "user" for f in c["expected"]) for c in limits)
