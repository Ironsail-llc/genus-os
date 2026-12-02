"""Whose name the interactive warm-up greets: the sender, else the operator."""

from __future__ import annotations

from robothor.engine.warmup import sender_name_for


def test_the_sender_in_the_trigger_detail_wins() -> None:
    assert sender_name_for("chat:123|sender:Alice", "Bob") == "Alice"


def test_without_a_sender_it_is_the_operator() -> None:
    assert sender_name_for("chat:123", "Bob") == "Bob"
    assert sender_name_for(None, "Bob") == "Bob"


def test_with_neither_it_is_empty() -> None:
    assert sender_name_for(None, "") == ""
    assert sender_name_for("chat:123", None) == ""


def test_only_the_first_marker_splits() -> None:
    assert sender_name_for("chat:1|sender:A|sender:B", "") == "A|sender:B"
