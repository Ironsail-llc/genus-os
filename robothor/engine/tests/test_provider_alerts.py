"""The credential outage must reach the operator.

2026-08-27: a single OpenRouter key hit its weekly cap. For 48 hours the
fleet emitted 949 x 403, 278 x "Key limit exceeded", 452 x "every
configured credential for it is retired", and 18 agents' worth of
"Primary model unreached" — and the operator was never paged about the
credential, because ``llm_client.py`` imports nothing from ``alerts`` and
every credential branch deliberately skips ``breaker.record_failure()``.

These tests pin the seam that closes that gap.
"""

from __future__ import annotations

import robothor.engine.provider_alerts as pa
from robothor.engine.key_pool import KeyPool, Retirement


def _capture(monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(pa, "_in_pytest", lambda: False)
    monkeypatch.setattr(
        pa, "_deliver", lambda level, title, body: sent.append((level, title, body))
    )
    return sent


def test_provider_exhaustion_pages_at_critical(monkeypatch):
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.CREDIT_EXHAUSTED, pool_size=1)
    assert len(sent) == 1
    level, _title, _body = sent[0]
    assert level == "critical", (
        "a fleet-wide credential outage that only reaches the digest is the "
        "exact failure being fixed - alerts.py only pages on 'critical'"
    )


def test_the_page_names_the_env_var_and_never_the_key(monkeypatch):
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.AUTH_FAILED, pool_size=2)
    _level, title, body = sent[0]
    assert "OPENROUTER_API_KEY" in title + body
    assert "sk-" not in body


def test_the_page_states_the_consequence_not_just_the_fact(monkeypatch):
    """A page that says only 'a thing failed' reads as routine noise."""
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.CREDIT_EXHAUSTED, pool_size=1)
    _level, _title, body = sent[0]
    lowered = body.lower()
    assert "no model" in lowered or "every model" in lowered or "fleet" in lowered


def test_a_pool_of_one_says_so(monkeypatch):
    """The precondition for the outage must be named in the page itself."""
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.CREDIT_EXHAUSTED, pool_size=1)
    _level, _title, body = sent[0]
    assert "no spare" in body.lower() or "only key" in body.lower()


def test_a_periodic_cap_explains_that_a_top_up_will_not_fix_it(monkeypatch):
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted(
        "OPENROUTER_API_KEY", Retirement.QUOTA_EXHAUSTED_PERIODIC, pool_size=1
    )
    _level, _title, body = sent[0]
    assert "window" in body.lower() or "top-up" in body.lower() or "top up" in body.lower()


def test_the_page_names_the_exact_recovery(monkeypatch):
    """2026-09-16: the operator raised the cap and nothing changed, because the
    engine holds a retired key for its own cooldown and this page did not say
    what clears it."""
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted(
        "OPENROUTER_API_KEY", Retirement.QUOTA_EXHAUSTED_PERIODIC, pool_size=1
    )
    _level, _title, body = sent[0]
    assert "genus secrets reload" in body
    assert "6h" in body, "the reset window is the fact that makes the reload urgent"


def test_a_revoked_key_is_told_a_different_remedy(monkeypatch):
    sent = _capture(monkeypatch)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.AUTH_FAILED, pool_size=1)
    _level, _title, body = sent[0]
    assert "genus secrets reload" in body
    assert "top up" not in body.lower(), "a rejected key is not a spending problem"


def test_nothing_is_sent_from_a_test_session(monkeypatch):
    sent: list = []
    monkeypatch.setattr(pa, "_deliver", lambda *a: sent.append(a))
    monkeypatch.setattr(pa, "_in_pytest", lambda: True)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.CREDIT_EXHAUSTED, pool_size=1)
    assert sent == []


def test_a_delivery_failure_never_propagates(monkeypatch):
    def boom(*_a):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(pa, "_in_pytest", lambda: False)
    monkeypatch.setattr(pa, "_deliver", boom)
    pa.alert_provider_exhausted("OPENROUTER_API_KEY", Retirement.CREDIT_EXHAUSTED, pool_size=1)


def test_the_pool_hook_is_wired_end_to_end(monkeypatch):
    """A real KeyPool going exhausted must reach the alert function."""
    seen: list = []
    monkeypatch.setattr(pa, "_in_pytest", lambda: False)
    monkeypatch.setattr(pa, "_deliver", lambda level, title, body: seen.append(title))

    pool = KeyPool(
        ["sk-only"],
        on_exhausted=pa.exhaustion_hook("OPENROUTER_API_KEY", pool_size=1),
    )
    pool.retire("sk-only", Retirement.CREDIT_EXHAUSTED)

    assert len(seen) == 1


def test_deliver_never_posts_telegram_for_info_or_warning(monkeypatch):
    """_deliver must respect level: info/warning go to digest/logs, never Telegram sirens."""
    tg_sent: list[str] = []
    notifs: list[dict] = []
    monkeypatch.setattr(
        "robothor.engine.feature_flags._post_telegram", lambda text: tg_sent.append(text) or True
    )
    monkeypatch.setattr(
        "robothor.crm.dal.send_notification", lambda **kw: notifs.append(kw) or "notif-1"
    )

    pa._deliver("info", "Execution mode: left LOCAL", "Recovered cleanly.")
    pa._deliver("warning", "Execution mode: LOCAL", "No action is required.")

    assert tg_sent == [], f"info/warning must never send Telegram sirens: {tg_sent}"
    assert len(notifs) == 2
    assert all(n["notification_type"] == "alert_digest" for n in notifs)


def test_deliver_posts_telegram_only_for_critical(monkeypatch):
    tg_sent: list[str] = []
    notifs: list[dict] = []
    monkeypatch.setattr(
        "robothor.engine.feature_flags._post_telegram", lambda text: tg_sent.append(text) or True
    )
    monkeypatch.setattr(
        "robothor.crm.dal.send_notification", lambda **kw: notifs.append(kw) or "notif-1"
    )

    pa._deliver("critical", "Credential pool exhausted: OPENROUTER_API_KEY", "All keys retired.")

    assert len(tg_sent) == 1
    assert "OPENROUTER_API_KEY" in tg_sent[0]
    assert len(notifs) == 1
    assert notifs[0]["notification_type"] == "escalation"
