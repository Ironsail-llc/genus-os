"""Reminders before the deadline, once each, and the optional daily summary."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

pytestmark = pytest.mark.integration


def notes(db, user: str) -> list[tuple[str, dict]]:
    db.cur.execute(
        "SELECT subject, metadata FROM crm_agent_notifications "
        "WHERE tenant_id = %s AND to_agent = %s ORDER BY created_at",
        (db.tenant, user),
    )
    return db.cur.fetchall()


def sweep(db, **kw):
    from robothor.decisions.reminders import sweep as run

    return run(db.tenant, **kw)


def assign(decisions, db, action):
    decisions.assign(
        "action", action, "operator:x", owner={"user_id": db.dana}, backup={"user_id": db.owen}
    )
    db.cur.execute("DELETE FROM crm_agent_notifications WHERE tenant_id = %s", (db.tenant,))


def test_the_owner_is_told_first_then_the_backup(db, decisions, seed):
    action = seed.action(created="-10 hours", expires="8 hours")
    assign(decisions, db, action)
    sweep(db)
    assert len(notes(db, db.dana)) == 1
    assert notes(db, db.owen) == []
    link = notes(db, db.dana)[0][1]["link"]
    assert link == f"/?v=inbox&item=action:{action}"
    db.cur.execute(
        "UPDATE operation_actions SET created_at = now() - interval '30 hours', "
        "expires_at = expires_at - interval '5 hours' WHERE id = %s",
        (action,),
    )
    sweep(db)
    assert len(notes(db, db.owen)) == 1


def test_a_restart_or_a_second_engine_sends_nothing_twice(db, decisions, seed):
    assign(decisions, db, seed.action(created="-10 hours", expires="8 hours"))
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: sweep(db), range(3)))
    sweep(db)
    assert len(notes(db, db.dana)) == 1


def test_a_failed_send_is_tried_again(db, decisions, seed, monkeypatch):
    from robothor.decisions import reminders

    assign(decisions, db, seed.action(created="-10 hours", expires="8 hours"))

    def broken(*a, **kw):
        raise RuntimeError("down")

    with monkeypatch.context() as m:
        m.setattr(reminders, "send_notification", broken)
        with pytest.raises(RuntimeError):
            sweep(db)
    sweep(db)
    assert len(notes(db, db.dana)) == 1


def test_many_due_items_make_one_note(db, decisions, seed):
    for _ in range(12):
        assign(decisions, db, seed.action(created="-10 hours", expires="8 hours"))
    sweep(db)
    sent = notes(db, db.dana)
    assert len(sent) == 1
    assert "12" in sent[0][0]


def test_nothing_is_sent_for_what_is_far_off_past_or_practice(db, decisions, seed):
    assign(decisions, db, seed.action(created="-1 hour", expires="6 days"))
    assign(decisions, db, seed.action(created="-9 hours", expires="-1 minute"))
    seed.practice(expires="1 hour")
    seed.question(created="-1 minute", expires="4 minutes")
    sweep(db)
    assert notes(db, db.dana) == notes(db, db.owen) == []


def test_an_unassigned_item_reminds_the_administrators(db, seed):
    seed.approval(created="-10 hours", expires="8 hours")
    sweep(db)
    assert len(notes(db, db.dana)) == 1
    assert notes(db, db.owen) == []
    assert notes(db, db.alice) == []


def test_the_daily_summary_is_opt_in_and_once_a_day(db, decisions, seed):
    seed.task(assignee=db.dana, due="3 days")
    nine = datetime(2026, 6, 15, 9, 5, tzinfo=UTC)
    sweep(db, now=nine)
    assert notes(db, db.dana) == []
    decisions.save_settings(db.dana, daily_summary=True, summary_hour=8, timezone="UTC")
    sweep(db, now=nine.replace(hour=7))
    assert notes(db, db.dana) == []
    sweep(db, now=nine)
    sweep(db, now=nine.replace(hour=15))
    assert len(notes(db, db.dana)) == 1
    assert notes(db, db.dana)[0][1]["link"] == "/?v=inbox"
    sweep(db, now=nine.replace(day=16))
    assert len(notes(db, db.dana)) == 2


def test_the_summary_hour_is_the_persons_own(db, decisions, seed):
    seed.task(assignee=db.dana, due="3 days")
    decisions.save_settings(
        db.dana, daily_summary=True, summary_hour=8, timezone="America/New_York"
    )
    sweep(db, now=datetime(2026, 6, 15, 9, 0, tzinfo=UTC))
    assert notes(db, db.dana) == []
    sweep(db, now=datetime(2026, 6, 15, 13, 0, tzinfo=UTC))
    assert len(notes(db, db.dana)) == 1


def test_an_empty_day_sends_no_summary(db, decisions):
    decisions.save_settings(db.dana, daily_summary=True, summary_hour=0, timezone="UTC")
    sweep(db)
    assert notes(db, db.dana) == []


def test_the_engine_runs_the_sweep_and_survives_its_failure(monkeypatch):
    import inspect

    from robothor.decisions import reminders
    from robothor.engine import daemon

    monkeypatch.setattr(reminders, "sweep", lambda tenant: {"reminders": 2, "summaries": 1})
    assert asyncio.run(daemon._send_decision_reminders("test-tenant")) == 3

    def broken(tenant):
        raise RuntimeError("down")

    monkeypatch.setattr(reminders, "sweep", broken)
    assert asyncio.run(daemon._send_decision_reminders("test-tenant")) == 0
    assert "await _send_decision_reminders(config.tenant_id)" in inspect.getsource(daemon._watchdog)
