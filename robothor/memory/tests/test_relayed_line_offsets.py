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


def test_facts_share_clause_analysis_only_within_the_current_window() -> None:
    import json

    text = "I bought a road bike. I live in Lakeside."
    question = "Do I live in Lakeside?"
    window = [
        facts.ConversationTurn(31, "user", text, None),
        facts.ConversationTurn(32, "user", question, None),
    ]
    proposals = [
        ("The user bought a road bike.", 1),
        ("The user purchased a bicycle.", 1),
        ("The user lives in Lakeside.", 1),
        ("The user lives in Lakeside.", 2),
    ]
    proposals_json = [
        {"fact_text": claim, "turns": [turn], "speaker": "user", "about_user": True}
        for claim, turn in proposals
    ]
    raw = json.dumps({"facts": proposals_json})
    with patch.object(facts, "_clauses", wraps=facts._clauses) as split:
        for call in (1, 2):
            rows = facts.parse_conversation_response(raw, window)
            assert len(rows) == 4
            assert rows[0]["speaker_role"] == "user"
            assert rows[1]["speaker_role"] == "assistant"
            assert rows[1]["unconfirmed_statement"] is True
            assert rows[2]["speaker_role"] == "user"
            assert rows[3]["speaker_role"] != "user"
            assert not rows[3].get("unconfirmed_statement")
            analyzed = [request.args[0] for request in split.call_args_list]
            assert analyzed.count(text) == call
            assert analyzed.count(question) == call
