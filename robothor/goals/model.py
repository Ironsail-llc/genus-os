"""Goal contracts and deterministic lifecycle transitions (no I/O)."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TERMINAL = {"complete", "canceled"}
INACTIVE = TERMINAL | {"paused", "blocked", "review"}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def future(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def deadline_of(goal: dict[str, Any]) -> datetime | None:
    """A goal's optional wall-clock deadline, or ``None`` when unlimited."""
    stamp = goal.get("deadline_at")
    if stamp:
        return datetime.fromisoformat(stamp)
    return None


def cost_budget_of(goal: dict[str, Any]) -> float | None:
    """This goal's optional monetary spending cap in USD, or ``None`` when unlimited."""
    raw = goal.get("cost_budget_usd")
    if raw is None:
        return None
    return float(raw)


def exceeded(goal: dict[str, Any]) -> str:
    """The first explicit ceiling this goal has reached, or ``""``.

    Goals are unbounded by default: unset ceilings (``None``) are unlimited.
    ``token_budget`` is deprecated and never enforced; ``tokens_used`` is
    read-only usage telemetry.
    """
    cost_budget = cost_budget_of(goal)
    if cost_budget is not None and float(goal.get("cost_usd", 0.0)) >= cost_budget:
        return f"cost ceiling reached (${float(goal.get('cost_usd', 0.0)):.2f}/${cost_budget:.2f})"
    attempts = goal.get("max_attempts")
    if attempts is not None and goal.get("attempts", 0) >= attempts:
        return f"attempt ceiling reached ({goal.get('attempts', 0)}/{attempts} runs)"
    deadline = deadline_of(goal)
    if deadline is not None and datetime.now(UTC) >= deadline:
        return f"deadline reached ({deadline.isoformat()})"
    return ""


class CreateGoal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: str = Field(min_length=1, max_length=12000)
    success_criteria: list[str] = Field(min_length=1, max_length=50)
    kind: Literal["short", "long"] = "short"
    mode: Literal["finite", "ongoing"] = "finite"
    parent_goal_id: str | None = None
    request_key: str | None = Field(default=None, max_length=200)
    # Optional limits; leaving a field unset (None) means unlimited.
    # token_budget is accepted for backward compatibility with legacy callers
    # and is never enforced.
    token_budget: int | None = Field(
        default=None, gt=0, description="Deprecated (ignored; token budgets are not enforced)."
    )
    cost_budget_usd: float | None = Field(
        default=None,
        gt=0,
        description="Optional monetary spending cap in USD. Omit or pass null for unlimited.",
    )
    max_attempts: int | None = Field(
        default=None,
        gt=0,
        description="Optional maximum number of runs. Omit or pass null for unlimited.",
    )
    deadline_seconds: int | None = Field(
        default=None,
        ge=60,
        description="Optional wall-clock deadline in seconds from now. Omit or pass null for unlimited.",
    )
    review_seconds: int = Field(default=86400, ge=60)
    human_review: bool = False
    independent_evidence_required: bool = False
    priority: int = Field(default=0, ge=0, le=10)

    @field_validator("parent_goal_id")
    @classmethod
    def parent_uuid(cls, value: str | None) -> str | None:
        return str(UUID(value)) if value is not None else None

    @model_validator(mode="after")
    def validate_contract(self) -> CreateGoal:
        self.objective = self.objective.strip()
        self.success_criteria = [s.strip() for s in self.success_criteria]
        if not self.objective or any(not s for s in self.success_criteria):
            raise ValueError("objective and criteria must not be blank")
        if self.mode == "ongoing" and self.kind != "long":
            raise ValueError("ongoing goals must be long-term")
        return self


class GoalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "progress",
        "evidence",
        "wait",
        "block",
        "complete",
        "assess",
        "pause",
        "resume",
        "cancel",
        "approve",
        "steer",
        "link_task",
        "unlink_task",
        "reconciled",
        "revise",
    ]
    version: int = Field(ge=1)
    note: str = Field(default="", max_length=20000)
    next_action: str = Field(default="", max_length=12000)
    objective: str | None = Field(default=None, min_length=1, max_length=12000)
    success_criteria: list[str] | None = Field(default=None, min_length=1, max_length=50)
    criterion: int | None = Field(default=None, ge=0)
    reference: str = Field(default="", max_length=4000)
    satisfied: bool | None = None
    wake_at: datetime | None = None
    event_type: str | None = Field(default=None, max_length=200)
    event_match: dict[str, str] = Field(default_factory=dict)
    task_id: str | None = None
    assessment: Literal["meeting", "missing", "insufficient"] | None = None
    # Optional ceiling updates on resume. Passing null explicitly clears an
    # existing ceiling to unlimited. token_budget is deprecated and ignored.
    token_budget: int | None = Field(
        default=None, gt=0, description="Deprecated (ignored; token budgets are not enforced)."
    )
    cost_budget_usd: float | None = Field(
        default=None,
        gt=0,
        description="Optional monetary spending cap in USD on resume. Pass null to clear to unlimited.",
    )
    max_attempts: int | None = Field(
        default=None,
        gt=0,
        description="Optional maximum number of runs on resume. Pass null to clear to unlimited.",
    )
    deadline_seconds: int | None = Field(
        default=None,
        ge=60,
        description="Optional wall-clock deadline in seconds on resume. Pass null to clear to unlimited.",
    )

    @field_validator("task_id")
    @classmethod
    def task_uuid(cls, value: str | None) -> str | None:
        return str(UUID(value)) if value is not None else None

    @model_validator(mode="after")
    def aware_date(self) -> GoalUpdate:
        if self.wake_at is not None and self.wake_at.tzinfo is None:
            raise ValueError("wake_at must include a timezone")
        return self


def new_goal(spec: CreateGoal, actor: str) -> dict[str, Any]:
    fields = spec.model_dump()
    deadline = fields.pop("deadline_seconds")
    return {
        **fields,
        "token_budget": None,
        "cost_budget_usd": spec.cost_budget_usd,
        "max_attempts": spec.max_attempts,
        "deadline_at": future(deadline) if deadline is not None else None,
        "id": str(uuid4()),
        "owner": "main",
        "created_by": actor,
        "status": "queued",
        "version": 1,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "ready_at": now_iso(),
        "checkpoint": "",
        "next_action": "Start pursuing the objective",
        "evidence": [],
        "independent_evidence_required": spec.independent_evidence_required,
        "wait": None,
        "blocker": "",
        "blocker_count": 0,
        "failures": 0,
        "consecutive_crash_recoveries": 0,
        "tokens_used": 0,
        "cost_usd": 0.0,
        "attempts": 0,
        "assessment": None,
        "recovery_required": False,
    }


def completion_missing(goal: dict[str, Any]) -> list[str]:
    missing = []
    for i, criterion in enumerate(goal["success_criteria"]):
        evidence = [e for e in goal["evidence"] if e["criterion"] == i]
        if not evidence or not evidence[-1]["satisfied"]:
            missing.append(criterion)
    return missing


def requires_review(g: dict[str, Any]) -> bool:
    if g["human_review"]:
        return True
    if not g.get("independent_evidence_required", False):
        return False
    for criterion in range(len(g["success_criteria"])):
        evidence = [e for e in g["evidence"] if e["criterion"] == criterion]
        check = evidence[-1].get("verification", {}) if evidence else {}
        if not (check.get("independent") and check.get("criterion_verified")):
            return True
    return False


def transition(
    goal: dict[str, Any], change: GoalUpdate, *, operator: bool = False
) -> dict[str, Any]:
    """Apply a versioned command.

    Evidence assesses criteria; prose alone never completes. By default
    ``independent_evidence_required`` and ``human_review`` are ``False``, so
    goals with satisfied criteria auto-complete (or continue for ongoing
    goals). Setting ``human_review=True`` or
    ``independent_evidence_required=True`` opts into operator review before
    completion.
    """
    g = deepcopy(goal)
    if change.version != g["version"]:
        raise ValueError("stale goal version; reload before updating")
    action = change.action
    if g["status"] in TERMINAL:
        raise ValueError("goal is already closed")
    if g["status"] in {"paused", "review", "blocked"} and action not in {
        "resume",
        "cancel",
        "approve",
        "steer",
        "pause",
        "revise",
        "reconciled",
        # Held states are exactly when a linked task is hidden from its
        # agent's inbox, so releasing one has to be reachable from here.
        "unlink_task",
    }:
        raise ValueError("goal is inactive; resume it before recording work")
    if (
        action in {"resume", "approve", "steer", "revise"}
        or (action == "reconciled" and g["status"] in {"paused", "review", "blocked"})
    ) and not operator:
        raise ValueError("this action requires the operator")
    if (
        action in {"progress", "block", "complete", "assess", "steer", "reconciled"}
        and not change.note.strip()
    ):
        raise ValueError("a concrete note is required")
    # Ceilings and the deadline are resume-only: they are the levers that lift a
    # block, and `resume` is operator-gated. Accepting them on any other action
    # would be a silent no-op at best (the trap this guards) and, at worst, let a
    # non-operator run raise its own ceiling. Reject them explicitly.
    resume_only = {
        name: getattr(change, name)
        for name in ("token_budget", "cost_budget_usd", "max_attempts", "deadline_seconds")
        if getattr(change, name) is not None
    }
    if resume_only and action != "resume":
        raise ValueError(
            "budget ceilings and deadline can only be changed with action=resume; "
            f"got {', '.join(sorted(resume_only))} on action={action}"
        )
    if action == "progress":
        if change.note != g["checkpoint"]:
            g["blocker_count"] = 0
            g["progress_revision"] = g.get("progress_revision", 0) + 1
        g.update(checkpoint=change.note, next_action=change.next_action)
    elif action == "evidence":
        if change.criterion is None or change.criterion >= len(g["success_criteria"]):
            raise ValueError("criterion must identify an existing success criterion")
        if not change.note.strip() or not change.reference.strip() or change.satisfied is None:
            raise ValueError("evidence requires a reference, assessment, and explanation")
        if change.satisfied and "pytest:failed:" in change.reference:
            raise ValueError("a failed test cannot establish satisfaction")
        g["progress_revision"] = g.get("progress_revision", 0) + 1
        g["evidence"].append(
            {
                "criterion": change.criterion,
                "summary": change.note,
                "reference": change.reference,
                "satisfied": change.satisfied,
                "recorded_at": now_iso(),
            }
        )
    elif action == "wait":
        if not change.note.strip():
            raise ValueError("waiting requires a reason")
        if change.wake_at and change.wake_at <= datetime.now(UTC):
            raise ValueError("wake_at must be in the future")
        wake_at = change.wake_at.isoformat() if change.wake_at else future(g["review_seconds"])
        if g["kind"] == "short" and not g["parent_goal_id"]:
            g["kind"] = "long"
        g.update(
            status="waiting",
            ready_at=wake_at,
            wait={
                "registered_at": now_iso(),
                "reason": change.note,
                "event_type": change.event_type,
                "event_match": change.event_match,
                "task_id": change.task_id,
                "wake_at": wake_at,
            },
        )
    elif action == "block":
        g["blocker_count"] = g["blocker_count"] + 1 if g["blocker"] == change.note else 1
        g["blocker"] = change.note
        if g["blocker_count"] >= 3:
            g["status"] = "blocked"
    elif action == "complete":
        if g["mode"] == "ongoing":
            raise ValueError("ongoing goals are assessed, not completed")
        if g["recovery_required"]:
            raise ValueError("reconcile the interrupted execution before completing")
        missing = completion_missing(g)
        if missing:
            raise ValueError("unsatisfied criteria: " + "; ".join(missing))
        g.update(status="review" if requires_review(g) else "complete", completion_note=change.note)
    elif action == "approve":
        if g["status"] != "review" or completion_missing(g):
            raise ValueError("goal is not ready for approval")
        if g["mode"] == "ongoing":
            g.update(status="waiting", ready_at=future(g["review_seconds"]), evidence=[])
            g["assessment"]["approved_by_operator"] = True
        else:
            g["status"] = "complete"
    elif action == "assess":
        if g["mode"] != "ongoing" or change.assessment is None:
            raise ValueError("ongoing assessments require meeting, missing, or insufficient")
        if change.assessment == "meeting" and completion_missing(g):
            raise ValueError("meeting target requires evidence for every criterion")
        g["assessment"] = {"status": change.assessment, "note": change.note, "at": now_iso()}
        g.update(
            status="waiting",
            ready_at=future(g["review_seconds"]),
            wait={"reason": "Next assessment"},
        )
        if change.assessment == "meeting" and requires_review(g):
            g["status"] = "review"
        else:
            g["evidence"] = []
    elif action in {"pause", "cancel"}:
        g["status"] = "paused" if action == "pause" else "canceled"
    elif action == "resume":
        for ceiling in ("cost_budget_usd", "max_attempts"):
            if ceiling in change.model_fields_set:
                g[ceiling] = getattr(change, ceiling)
        if "deadline_seconds" in change.model_fields_set:
            g["deadline_at"] = (
                future(change.deadline_seconds) if change.deadline_seconds is not None else None
            )
        reached = exceeded(g)
        if reached:
            raise ValueError(f"increase or clear the ceiling that stopped this goal: {reached}")
        g.update(
            status="queued",
            ready_at=now_iso(),
            blocker="",
            blocker_count=0,
            failures=0,
            no_progress_runs=0,
            consecutive_crash_recoveries=0,
        )
    elif action == "steer":
        g.update(checkpoint=change.note, next_action=change.next_action or change.note)
    elif action == "revise":
        if not change.note.strip():
            raise ValueError("revising criteria requires a reason")
        spec = CreateGoal(
            objective=change.objective or g["objective"],
            success_criteria=change.success_criteria or g["success_criteria"],
        )
        g.update(
            objective=spec.objective,
            success_criteria=spec.success_criteria,
            evidence=[],
            criteria_revised_at=now_iso(),
        )
        if g["status"] == "review":
            g["status"] = "paused"
    elif action == "reconciled":
        if operator:
            g["recovery_required"] = False
        else:
            g.update(recovery_required=False, checkpoint=change.note)
    if action in {"steer", "revise"}:
        g["steer_version"] = g["version"] + 1
    if action in {"pause", "cancel", "resume"}:
        g.pop("paused_by_parent", None)
        g.pop("before_parent_pause", None)
    g["version"] += 1
    g["updated_at"] = now_iso()
    return g
