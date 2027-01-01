"""The quote and code-block scanners share the same original line boundaries."""

from __future__ import annotations

from unittest.mock import patch

from robothor.memory import conversation_facts as facts


def test_a_long_quoted_turn_only_builds_one_list_of_lines() -> None:
    splits = 0

    class Window(str):
        def splitlines(self, keepends: bool = False) -> list[str]:
            nonlocal splits
            splits += 1
            return super().splitlines(keepends)

    quoted = "> a\n" * 2900
    reply = "My answer.\r\n"
    block = "```\r\nexample\n```\r\n"
    text = quoted + reply + block + "My next answer."
    window = Window(facts._normalised(text))
    with patch.object(facts, "_normalised", return_value=window):
        spans = facts.relayed_spans(text)

    start = len(quoted) + len(reply)
    expected = [(i, i + 4) for i in range(0, len(quoted), 4)]
    assert spans == [*expected, (start, start + len(block))]
    assert splits == 1


def test_fences_after_a_forwarded_header_keep_their_own_offsets() -> None:
    intro = "＞ note\r\n"
    lead = "From: sender\n"
    block = "  ```\nmessage\r\n"
    text = intro + lead + block
    assert facts.relayed_spans(text) == [
        (0, len(intro)),
        (len(intro), len(text)),
        (len(intro + lead), len(text)),
    ]
