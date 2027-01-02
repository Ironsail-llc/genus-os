"""What the engine adds to a private chat's turn: who is asking and where, nothing remembered."""

from __future__ import annotations

from robothor.assistant.privacy import private_chat
from robothor.engine import runner
from robothor.engine.models import TriggerType


def test_no_shared_memory_is_warmed_into_a_private_chat() -> None:
    assert runner.should_warm_interactive(history_len=0, seconds_since_warmup=None)
    with private_chat():
        assert not runner.should_warm_interactive(history_len=0, seconds_since_warmup=None)
        assert not runner.should_warm_interactive(history_len=3, seconds_since_warmup=90_000)


def test_every_private_turn_says_who_is_asking_the_first_one_too() -> None:
    said = [{"role": "user", "content": "hi"}]
    due = runner.follow_up_preamble_due
    assert due(said, TriggerType.WEBCHAT)
    assert not due([], TriggerType.WEBCHAT)
    assert not due(said, TriggerType.CRON)
    with private_chat():
        assert due([], TriggerType.WEBCHAT)
        assert not due([], TriggerType.SUB_AGENT)
