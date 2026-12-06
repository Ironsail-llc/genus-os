from datetime import UTC, datetime, timedelta

import pytest

from robothor.goals.model import (
    CreateGoal,
    GoalUpdate,
    cost_budget_of,
    deadline_of,
    exceeded,
    new_goal,
    transition,
)


def goal(**kwargs):
    return new_goal(
        CreateGoal(
            objective="Prepare the report", success_criteria=["Report is delivered"], **kwargs
        ),
        "operator",
    )


def update(g, action, **kwargs):
    return transition(g, GoalUpdate(action=action, version=g["version"], **kwargs), operator=True)


def test_completion_requires_observed_criteria_not_git():
    g = goal()
    with pytest.raises(ValueError, match="unsatisfied"):
        update(g, "complete", note="Done")
    g = update(
        g,
        "evidence",
        criterion=0,
        reference="artifact:report",
        satisfied=True,
        note="Verified report receipt",
    )
    g = update(g, "complete", note="Delivered")
    assert g["status"] == "complete"


def test_failed_tests_and_stale_evidence_cannot_complete():
    g = goal()
    with pytest.raises(ValueError, match="failed test"):
        update(
            g, "evidence", criterion=0, reference="pytest:failed:1", satisfied=True, note="Failure"
        )
    g = update(g, "evidence", criterion=0, reference="artifact:report", satisfied=True, note="Seen")
    g = update(
        g,
        "evidence",
        criterion=0,
        reference="artifact:report",
        satisfied=False,
        note="Receipt withdrawn",
    )
    with pytest.raises(ValueError, match="unsatisfied"):
        update(g, "complete", note="Done")


def test_wait_promotes_only_standalone_short_goal():
    wake = datetime.now(UTC) + timedelta(days=1)
    g = update(goal(), "wait", wake_at=wake, note="Wait for response")
    assert g["kind"] == "long" and g["status"] == "waiting"
    assert g["wait"]["wake_at"] == wake.isoformat()
    child = update(
        goal(parent_goal_id="11111111-1111-4111-8111-111111111111"),
        "wait",
        note="Wait for response",
    )
    assert child["kind"] == "short"


def test_three_repeated_blockers_stop_but_progress_resets():
    g = goal()
    for _ in range(2):
        g = update(g, "block", note="Missing access")
    assert g["status"] == "queued"
    g = update(g, "progress", note="Obtained access", next_action="Read report")
    assert g["blocker_count"] == 0
    for _ in range(3):
        g = update(g, "block", note="Missing report")
    assert g["status"] == "blocked"


def test_pause_stale_updates_and_operator_resume():
    g = goal()
    with pytest.raises(ValueError, match="stale"):
        transition(g, GoalUpdate(action="pause", version=2))
    g = update(g, "pause")
    with pytest.raises(ValueError, match="inactive"):
        update(g, "progress", note="Ignore pause")
    with pytest.raises(ValueError, match="operator"):
        transition(g, GoalUpdate(action="resume", version=g["version"]))
    assert update(g, "resume")["status"] == "queued"


def test_monetary_budget_can_be_raised_or_cleared_on_resume():
    g = goal(cost_budget_usd=5.0)
    g.update(status="blocked", cost_usd=5.25)
    with pytest.raises(ValueError, match="increase"):
        update(g, "resume")
    raised = update(g, "resume", cost_budget_usd=10.0)
    assert raised["status"] == "queued" and raised["cost_budget_usd"] == 10.0
    cleared = update(g, "resume", cost_budget_usd=None)
    assert cleared["status"] == "queued" and cleared["cost_budget_usd"] is None


def test_ongoing_assessment_needs_fresh_evidence_each_period():
    g = goal(kind="long", mode="ongoing", human_review=True)
    with pytest.raises(ValueError, match="assessed"):
        update(g, "complete", note="Done")
    g = update(
        g, "evidence", criterion=0, reference="metric:today", satisfied=True, note="Measured"
    )
    g = update(g, "assess", assessment="meeting", note="Target met today")
    assert g["status"] == "review" and g["assessment"]["status"] == "meeting"
    g = update(g, "approve")
    assert g["status"] == "waiting" and g["assessment"]["approved_by_operator"]
    assert not g["evidence"]
    with pytest.raises(ValueError, match="requires evidence"):
        update(g, "assess", assessment="meeting", note="Still met")


def test_human_review_and_recovery():
    g = goal(human_review=True)
    g = update(g, "evidence", criterion=0, reference="receipt:1", satisfied=True, note="Verified")
    g["recovery_required"] = True
    with pytest.raises(ValueError, match="reconcile"):
        update(g, "complete", note="Done")
    g = update(g, "reconciled", note="Inspected prior ledger; report delivered once")
    g = update(g, "complete", note="Delivered")
    assert g["status"] == "review"
    assert update(g, "approve")["status"] == "complete"


@pytest.mark.parametrize(
    "kwargs",
    [{"objective": " "}, {"success_criteria": [" "]}, {"mode": "ongoing"}, {"token_budget": 0}],
)
def test_invalid_contracts(kwargs):
    data = {"objective": "Report", "success_criteria": ["Delivered"]}
    data.update(kwargs)
    with pytest.raises(ValueError):
        CreateGoal(**data)


def test_goals_are_unbounded_by_default():
    """Leaving limits unset produces an unbounded goal with no forced ceilings."""
    g = goal()
    assert g["token_budget"] is None
    assert g["cost_budget_usd"] is None
    assert g["max_attempts"] is None
    assert g["deadline_at"] is None
    assert cost_budget_of(g) is None
    assert deadline_of(g) is None
    assert not exceeded(g)

    # Arbitrary token counts and attempts do not block an unbounded goal.
    g["tokens_used"] = 100_000_000
    g["attempts"] = 10_000
    g["cost_usd"] = 500.0
    assert not exceeded(g)


def test_legacy_token_budget_rows_never_block_or_require_renewal():
    """Existing DB JSONB rows with token_budget load cleanly and are never enforced."""
    g = goal()
    g["token_budget"] = 100
    g["tokens_used"] = 50_000_000
    assert not exceeded(g)
    g["status"] = "blocked"
    # Resuming a legacy row does not force supplying any ceiling.
    resumed = update(g, "resume")
    assert resumed["status"] == "queued"


def test_legacy_create_payload_with_token_budget_is_accepted_but_not_enforced():
    """Legacy callers sending token_budget are accepted without error, and never capped."""
    g = goal(token_budget=100)
    assert g["token_budget"] is None
    g["tokens_used"] = 10_000
    assert not exceeded(g)


@pytest.mark.parametrize(
    "create_kw,field,hit,raised,cleared",
    [
        (
            {"cost_budget_usd": 5.0},
            "cost_usd",
            5.0,
            {"cost_budget_usd": 10.0},
            {"cost_budget_usd": None},
        ),
        (
            {"max_attempts": 10},
            "attempts",
            10,
            {"max_attempts": 20},
            {"max_attempts": None},
        ),
    ],
)
def test_optional_ceilings_block_only_when_set_and_resume_raises_or_clears(
    create_kw, field, hit, raised, cleared
):
    g = goal(**create_kw)
    g[field] = hit
    assert exceeded(g)
    g["status"] = "blocked"
    with pytest.raises(ValueError, match="increase"):
        update(g, "resume")
    assert update(g, "resume", **raised)["status"] == "queued"
    unlimited = update(g, "resume", **cleared)
    assert unlimited["status"] == "queued"
    assert not exceeded(unlimited)


def test_local_zero_cost_models_never_trip_monetary_budget():
    g = goal(cost_budget_usd=5.0)
    g["tokens_used"] = 50_000_000
    g["cost_usd"] = 0.0
    assert not exceeded(g)


def test_deadline_blocks_only_when_set_and_can_be_extended_or_cleared():
    g = goal(deadline_seconds=3600)
    assert datetime.fromisoformat(g["deadline_at"]) < datetime.now(UTC) + timedelta(hours=2)
    g["deadline_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    assert "deadline" in exceeded(g)
    g["status"] = "blocked"
    with pytest.raises(ValueError, match="increase"):
        update(g, "resume")
    assert update(g, "resume", deadline_seconds=3600)["status"] == "queued"
    cleared = update(g, "resume", deadline_seconds=None)
    assert cleared["status"] == "queued" and cleared["deadline_at"] is None


def test_a_goal_stored_without_ceiling_keys_is_unbounded():
    """Rows without ceiling keys remain unbounded rather than injecting defaults."""
    legacy = {
        k: v
        for k, v in goal().items()
        if k not in {"token_budget", "cost_budget_usd", "max_attempts", "deadline_at"}
    }
    legacy["tokens_used"] = 10_000_000
    legacy["attempts"] = 500
    assert not exceeded(legacy)


@pytest.mark.parametrize(
    "field,value",
    [
        ("cost_budget_usd", 10.0),
        ("max_attempts", 100),
        ("deadline_seconds", 7200),
    ],
)
def test_ceilings_are_resume_only_not_silently_ignored(field, value):
    """A ceiling or deadline on any action but resume is rejected, not dropped."""
    g = goal()
    with pytest.raises(ValueError, match="resume"):
        update(g, "progress", note="Working", **{field: value})
    g["status"] = "blocked"
    assert update(g, "resume", **{field: value})["status"] == "queued"


def test_default_finite_goal_auto_completes_without_review_deadlock():
    g = goal()
    assert g["independent_evidence_required"] is False
    g = update(
        g,
        "evidence",
        criterion=0,
        reference="artifact:report",
        satisfied=True,
        note="Verified report receipt",
    )
    g = update(g, "complete", note="Delivered")
    assert g["status"] == "complete"


def test_default_ongoing_goal_continues_without_review_deadlock():
    g = goal(kind="long", mode="ongoing")
    assert g["independent_evidence_required"] is False
    g = update(
        g, "evidence", criterion=0, reference="metric:today", satisfied=True, note="Measured"
    )
    g = update(g, "assess", assessment="meeting", note="Target met today")
    assert g["status"] == "waiting"
    assert g["assessment"]["status"] == "meeting"
    assert g["evidence"] == []


def test_independent_evidence_opt_in_still_requires_review():
    g = goal(independent_evidence_required=True)
    assert g["independent_evidence_required"] is True
    g = update(
        g,
        "evidence",
        criterion=0,
        reference="artifact:report",
        satisfied=True,
        note="Verified report receipt",
    )
    g = update(g, "complete", note="Delivered")
    assert g["status"] == "review"
    assert update(g, "approve")["status"] == "complete"


def test_operator_can_reconcile_paused_or_blocked_goal_without_clobbering_checkpoint():
    for status in ("paused", "blocked"):
        g = goal()
        g["status"] = status
        g["recovery_required"] = True
        g["checkpoint"] = "Draft written and awaiting send confirmation"
        reconciled = update(g, "reconciled", note="Verified external state")
        assert reconciled["recovery_required"] is False
        assert reconciled["checkpoint"] == "Draft written and awaiting send confirmation"


def test_agent_reconcile_updates_checkpoint_on_active_goal():
    g = goal()
    g["recovery_required"] = True
    g["checkpoint"] = "Prior checkpoint"
    reconciled = transition(
        g,
        GoalUpdate(action="reconciled", version=g["version"], note="Verified email was sent once"),
        operator=False,
    )
    assert reconciled["recovery_required"] is False
    assert reconciled["checkpoint"] == "Verified email was sent once"


def test_crash_recovery_counter_initializes_zero_and_resets_on_operator_resume():
    g = goal()
    assert g["consecutive_crash_recoveries"] == 0
    g["status"] = "blocked"
    g["consecutive_crash_recoveries"] = 5
    g["blocker"] = "Blocked after 5 consecutive unexpected worker crashes"
    resumed = update(g, "resume")
    assert resumed["status"] == "queued"
    assert resumed["consecutive_crash_recoveries"] == 0
