"""Tests for the outbound-mail preference guard and thread-aware dedup.

Spun out of the Plaid send (task 85a7f440): a 0.95-confidence preference said
Philip takes no vendor check-in meetings, a task's next_action said "send the
meeting times", and the task text won. These tests pin both halves of the fix —
the preference is read by the engine rather than remembered by the agent, and a
second reply can no longer escape the duplicate guard by wearing a "Re:" subject.
"""

from __future__ import annotations

import pytest

from robothor.engine import mail_preference_guard as guard

# The preference that was in the store on 2026-12-10, verbatim in shape.
VENDOR_PREF = {
    "preference": "The operator does not take vendor check-in or sales-warming meetings.",
    "confidence": 0.95,
    "last_confirmed": "2026-12-08T14:00:00+00:00",
}

VENDOR_MAIL = {
    "subject": "Re: Widget Co / vendor next steps",
    "body": (
        "Hi there,\n\nThanks for bearing with us. Would Tuesday 2pm ET or "
        "Wednesday 10am work for a quick check-in meeting?\n\nBest, Robothor"
    ),
    "recipients": ["vendor@example.com"],
}


def _blocked(**kw) -> dict | None:
    prefs = kw.pop("preferences", [VENDOR_PREF])
    return guard.refusal(preferences=prefs, **kw)


# ---------------------------------------------------------------- (a) blocks


def test_matching_preference_blocks_and_names_it():
    """The vendor send, replayed: it must not go out, and the refusal must quote
    the preference so the agent can act on it instead of guessing."""
    result = _blocked(**VENDOR_MAIL)
    assert result is not None
    assert result["status"] == "refused"
    assert result["sent"] is False
    assert result["guardrail"] == "outbound_mail_preference"
    assert VENDOR_PREF["preference"] in result["error"]
    assert "0.95" in result["error"]
    assert "vendor@example.com" in result["error"]
    # It says how to proceed, so the answer is not to open a new thread.
    assert "preference_override" in result["error"]


def test_payment_act_blocks():
    blocked = _blocked(
        preferences=[
            {
                "preference": "The operator does not approve a payment without reviewing it.",
                "confidence": 0.9,
            }
        ],
        subject="Vendor invoice",
        body="Please approve the payment and send the wire today.",
        recipients=["ap@example.com"],
    )
    assert blocked is not None
    assert "payment" in blocked["matched_acts"]


# ------------------------------------------------------------ (b) override


def test_explicit_human_override_lets_it_through():
    """A person can grant it; the guard records who, rather than vanishing."""
    allowed = guard.refusal(
        **VENDOR_MAIL,
        preferences=[VENDOR_PREF],
        override="Philip approved in Telegram 16:20 ET: 'tell them Tuesday works'",
    )
    assert allowed is None


def test_blank_override_does_not_count_as_override():
    assert _blocked(**VENDOR_MAIL, override="   ") is not None


# ------------------------------------------------- (c) answered-thread dedup


def test_continuation_of_an_answered_thread_is_found(monkeypatch):
    """The workaround: a beat told not to reply again opened a NEW thread titled
    "Re: <same subject>". The guard only saw thread_id, so it saw nothing. This
    keys the same check on the normalised subject."""
    pytest.importorskip("robothor.engine.tools.handlers.gws")
    from robothor.engine.tools import handlers

    gws = handlers.gws

    class FakeMail:
        def search(self, query, *, max_results):  # noqa: ARG002
            return {"messages": [{"id": "m1", "threadId": "thread-88"}]}

        def get_thread(self, tid, *, fmt):  # noqa: ARG002
            return {
                "messages": [
                    {"payload": {"headers": [{"name": "From", "value": "them@example.com"}]}},
                    {"payload": {"headers": [{"name": "From", "value": "ROBOTHOR@ironsail.ai"}]}},
                ]
            }

    monkeypatch.setattr(gws, "_mail", lambda: FakeMail())
    monkeypatch.setattr(gws, "ROBOTHOR_EMAIL", "robothor@ironsail.ai")
    assert gws._answered_continuation("Re: Widget Co / vendor next steps") == "thread-88"


def test_continuation_guard_ignores_a_fresh_subject(monkeypatch):
    pytest.importorskip("robothor.engine.tools.handlers.gws")
    from robothor.engine.tools import handlers

    gws = handlers.gws

    class NoHits:
        def search(self, query, *, max_results):  # noqa: ARG002
            return {"messages": []}

        def get_thread(self, tid, *, fmt):  # noqa: ARG002
            raise AssertionError("must not fetch when the search found nothing")

    monkeypatch.setattr(gws, "_mail", lambda: NoHits())
    monkeypatch.setattr(gws, "ROBOTHOR_EMAIL", "robothor@ironsail.ai")
    # Not a continuation at all — never even searches.
    assert gws._answered_continuation("Q4 renewal question") is None


def test_continuation_guard_is_fail_open(monkeypatch):
    """A Gmail outage must not stop outbound mail; the dedup degrades to the
    pre-existing behaviour instead of blocking everything."""
    pytest.importorskip("robothor.engine.tools.handlers.gws")
    from robothor.engine.tools import handlers

    gws = handlers.gws

    class Broken:
        def search(self, query, *, max_results):  # noqa: ARG002
            raise RuntimeError("gmail unreachable")

    monkeypatch.setattr(gws, "_mail", lambda: Broken())
    assert gws._answered_continuation("Re: anything") is None


# ------------------------------------------------ the guard stays narrow ----


def test_positive_preference_is_a_habit_not_a_veto():
    """ "Usually meets vendors quarterly" is an observation. Blocking on it would
    silence ordinary mail forever."""
    assert (
        _blocked(
            preferences=[
                {
                    "preference": "Philip usually meets vendors quarterly for check-ins.",
                    "confidence": 0.95,
                }
            ],
            **VENDOR_MAIL,
        )
        is None
    )


def test_low_confidence_preference_does_not_block():
    assert _blocked(**VENDOR_MAIL, preferences=[{**VENDOR_PREF, "confidence": 0.6}]) is None


def test_stale_preference_does_not_block():
    """A preference the drift pass flagged is a question for the operator, not a
    veto — it must not silently refuse mail on a rule that may no longer hold."""
    assert _blocked(**VENDOR_MAIL, preferences=[{**VENDOR_PREF, "stale": True}]) is None


def test_different_act_does_not_block():
    """ "Never approve a payment unreviewed" cannot block a meeting proposal —
    that is the false positive that would make agents route round the guard."""
    assert (
        _blocked(
            preferences=[
                {
                    "preference": "The operator does not approve a payment without reviewing it.",
                    "confidence": 0.99,
                }
            ],
            **VENDOR_MAIL,
        )
        is None
    )


def test_unrelated_subject_does_not_block():
    """A negation about one topic must not silence mail about another."""
    assert (
        _blocked(
            preferences=[
                {
                    "preference": "The operator does not take sales calls about cloud hosting.",
                    "confidence": 0.95,
                }
            ],
            subject="Ryker's karate class schedule",
            body="The studio asked whether he can join the Saturday group.",
            recipients=["studio@example.com"],
        )
        is None
    )


def test_mentioning_a_meeting_is_not_proposing_one():
    """A report that contains the word "meeting" performs no act."""
    assert (
        _blocked(
            preferences=[VENDOR_PREF],
            subject="Weekly summary",
            body="The standup meeting ran long on Monday and we shipped two fixes.",
            recipients=["operator@example.com"],
        )
        is None
    )


def test_store_unreadable_falls_open(monkeypatch):
    """Documented choice: a memory outage does not take outbound mail down.

    Patches the store function the loader wraps, not the loader itself — the
    loader is the thing that is supposed to swallow the error.
    """
    import robothor.memory.preferences as store

    def boom(tenant_id=None):  # noqa: ARG001
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(store, "_load_preferences", boom)
    assert guard.load_preferences() == []
    assert guard.refusal(**VENDOR_MAIL) is None


def test_empty_mail_is_not_blocked():
    assert guard.refusal(subject="", body="", recipients=[], preferences=[VENDOR_PREF]) is None


def test_highest_confidence_match_wins():
    blocked = guard.refusal(
        **VENDOR_MAIL,
        preferences=[
            {**VENDOR_PREF, "confidence": 0.88},
            {
                **VENDOR_PREF,
                "preference": "Philip never takes vendor check-in meetings.",
                "confidence": 0.99,
            },
        ],
    )
    assert blocked is not None
    assert blocked["confidence"] == 0.99
    assert blocked["matched_preference"].startswith("Philip never")
