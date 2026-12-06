"""Durable USD spend accounting against a disposable PostgreSQL cluster."""

import pytest

from robothor.goals import store
from robothor.goals.provider_ledger import DurableAttemptBudget
from robothor.goals.tests import test_store

create = test_store.create
db = test_store.db
private_database = test_store.private_database


def ledger(tenant, *, cost_budget_usd=None):
    goal = create(tenant, cost_budget_usd=cost_budget_usd)
    _, attempt = store.claim(tenant)
    return DurableAttemptBudget(tenant, goal["id"], attempt)


def test_unbounded_ledger_has_no_limit_and_records_actual_usd_spend(db):
    budget = ledger(db)
    assert budget.limit_usd is None
    budget.check_admitted()
    budget.record_cost(0.0)
    budget.record_cost(None)
    assert budget.charged_usd == pytest.approx(0.0)
    budget.record_cost(1.25)
    restored = DurableAttemptBudget(db, budget.goal_id, budget.attempt)
    assert restored.charged_usd == pytest.approx(1.25)
    restored.check_admitted()


def test_monetary_budget_enforces_actual_usd_spend_not_tokens(db):
    budget = ledger(db, cost_budget_usd=1.0)
    assert budget.limit_usd == pytest.approx(1.0)
    budget.check_admitted()
    # Local $0.00 models never trip a monetary budget.
    budget.record_cost(0.0)
    budget.check_admitted()
    budget.record_cost(0.6)
    budget.check_admitted()
    budget.record_cost(0.4)
    assert budget.charged_usd == pytest.approx(1.0)
    with pytest.raises(ValueError, match="budget"):
        budget.check_admitted()


def test_expired_worker_lease_blocks_further_admission_and_survives_recovery(db):
    budget = ledger(db, cost_budget_usd=5.0)
    budget.record_cost(0.75)
    with store.transaction() as cur:
        cur.execute(
            "UPDATE pursuit_goals SET lease_until=now()-interval '1 second' WHERE tenant_id=%s",
            (db,),
        )
    with pytest.raises(ValueError, match="lease"):
        budget.check_admitted()
    store.claim(db)  # recovery bills the interrupted attempt's cost to the goal
    goal = store.get(db, budget.goal_id)
    assert goal["cost_usd"] == pytest.approx(0.75)
    with pytest.raises(ValueError, match="reconciliation"):
        budget.record_cost(0.10)


def test_parent_monetary_budget_and_tenant_authority_apply(db):
    parent = create(db, cost_budget_usd=1.0, kind="long")
    child = create(db, parent_goal_id=parent["id"], cost_budget_usd=10.0, priority=10)
    claimed, attempt = store.claim(db)
    assert claimed["id"] == child["id"]
    budget = DurableAttemptBudget(db, child["id"], attempt)
    assert budget.limit_usd == pytest.approx(1.0)
    budget.record_cost(1.0)
    with pytest.raises(ValueError, match="family"):
        budget.check_admitted()
    other = DurableAttemptBudget("other-tenant", child["id"], attempt)
    with pytest.raises(ValueError, match="not found"):
        other.check_admitted()
    assert budget.charged_usd == pytest.approx(1.0)
