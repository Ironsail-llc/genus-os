"""A workflow that waits for a person, seen and answered from the Inbox.

The engine saves the question with the waiting run and lets one worker continue
each answer. These tests run that engine on real Postgres and check that the
Inbox agrees with it: while the run waits the question is listed and counted,
one answer counts, and the run goes on once.
"""

from __future__ import annotations

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine import approvals
from robothor.engine.models import RunStatus
from robothor.engine.workflow import WorkflowEngine, parse_workflow

pytestmark = pytest.mark.integration

APPROVED = approvals.ApprovalDecision.APPROVED
REJECTED = approvals.ApprovalDecision.REJECTED


class Waiting:
    """One workflow stopped at its approval step."""

    def __init__(self, tenant: str, workspace: Any, **gate: Any):
        self.tenant, self.workspace = tenant, workspace
        self.sent: list[str] = []
        self.data = {
            "id": f"weekly-report-{uuid.uuid4().hex[:8]}",
            "name": "Weekly report",
            "steps": [
                {"id": "prepare", "type": "transform", "expression": "ready"},
                {"id": "gate", "type": "approval", "prompt": "Send the report?", **gate},
                {"id": "send", "type": "transform", "expression": "sent"},
            ],
        }
        self.run_id = ""

    def engine(self) -> WorkflowEngine:
        """A new engine, as after a restart: nothing is carried over in memory."""
        config = MagicMock()
        config.tenant_id, config.workspace = self.tenant, self.workspace
        engine = WorkflowEngine(config, runner=MagicMock())
        engine._workflows[self.data["id"]] = parse_workflow(self.data)
        transform = engine._run_transform_step

        def counted(step: Any, run: Any, result: Any) -> Any:
            if step.id == "send":
                self.sent.append(run.id)
            return transform(step, run, result)

        engine._run_transform_step = counted  # type: ignore[method-assign]
        return engine

    async def start(self) -> str:
        engine = self.engine()
        with patch.object(engine, "_notify_approval_request"):
            run = await engine.execute(self.data["id"], trigger_type="cron")
        assert run.status == RunStatus.AWAITING_APPROVAL
        self.run_id = run.id
        request = approvals.get_approval(run.id, "gate", tenant_id=self.tenant)
        assert request is not None
        return request.id

    def sql(self, statement: str) -> Any:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(statement, (self.run_id,))
            row = cur.fetchone() if cur.description else None
            conn.commit()
        return row

    def status(self) -> str:
        return str(self.sql("SELECT status FROM workflow_runs WHERE id = %s")[0])

    def let_time_run_out(self) -> None:
        self.sql(
            "UPDATE workflow_approvals SET expires_at = now() - interval '1 minute' "
            "WHERE run_id = %s"
        )

    def decide(self, item: str, decision: Any, by: str = "user:alice") -> bool:
        """What ``POST /api/approvals/workflow/{id}`` does."""
        return approvals.decide_approval_by_id(item, decision, decided_by=by, tenant_id=self.tenant)


@pytest.fixture
def waiting(db, tmp_path):
    made: list[Waiting] = []

    def make(**gate: Any) -> Waiting:
        made.append(Waiting(db.tenant, tmp_path, **gate))
        return made[-1]

    with patch.object(WorkflowEngine, "_notify_run_failure"):
        yield make
    for one in made:
        for statement in (
            "DELETE FROM workflow_approvals WHERE run_id = %s",
            "DELETE FROM workflow_run_steps WHERE run_id = %s",
            "DELETE FROM workflow_runs WHERE id = %s",
        ):
            if one.run_id:
                one.sql(statement)


def _where(decisions: Any, item: str) -> tuple[list[str], int, int]:
    """The lists that show ``item``, how many are open, how many expired."""
    lists = [
        state
        for state in ("open", "expired")
        if item in [r["id"] for r in decisions.page(state=state)["rows"]]
    ]
    counts = decisions.counts()
    assert decisions.open_by_kind().get("workflow", 0) == counts["open"]
    return lists, counts["open"], counts["expired"]


WAITS = (["open"], 1, 0)
EXPIRED = (["expired"], 0, 1)
SETTLED: tuple[list[str], int, int] = ([], 0, 0)


@pytest.mark.asyncio
async def test_it_waits_through_a_pause_and_a_restart_and_goes_on_once(waiting, decisions):
    flow = waiting()
    item = await flow.start()
    assert _where(decisions, item) == WAITS

    await flow.engine().edits.pause(flow.data["id"], "user:alice")
    restarted = flow.engine()
    assert approvals.recover_undispatched(tenant_id=flow.tenant) == 0
    assert (await restarted.drive_approvals())["resumed"] == 0
    assert _where(decisions, item) == WAITS
    assert flow.status() == "awaiting_approval"

    assert flow.decide(item, APPROVED)
    assert _where(decisions, item) == SETTLED
    await asyncio.gather(*(flow.engine().drive_approvals() for _ in range(2)))
    assert flow.sent == [flow.run_id]
    assert flow.status() == "completed"


@pytest.mark.asyncio
async def test_a_pickup_lost_in_a_restart_does_not_ask_again(waiting, decisions):
    flow = waiting()
    item = await flow.start()
    assert flow.decide(item, APPROVED)
    # A worker took the answer and stopped before it did anything.
    flow.sql("UPDATE workflow_runs SET status = 'running', resume_claimed_at = now() WHERE id = %s")
    assert approvals.recover_undispatched(tenant_id=flow.tenant) == 1
    assert flow.status() == "awaiting_approval"
    assert _where(decisions, item) == SETTLED
    assert decisions.get("workflow", item)["reason"] == "This was approved."
    assert flow.decide(item, REJECTED, "user:bob") is False

    await flow.engine().drive_approvals()
    await flow.engine().drive_approvals()
    assert flow.sent == [flow.run_id]


@pytest.mark.asyncio
async def test_two_people_answering_at_once_settle_it_once(waiting, decisions):
    flow = waiting()
    item = await flow.start()
    together = Barrier(2)

    def answer(who: str, decision: Any) -> bool:
        together.wait(5)
        return flow.decide(item, decision, who)

    with ThreadPoolExecutor(2) as pool:
        alice = pool.submit(answer, "user:alice", APPROVED)
        bob = pool.submit(answer, "user:bob", REJECTED)
        settled = [alice.result(10), bob.result(10)]
    assert sorted(settled) == [False, True]
    winner = "user:alice" if settled[0] else "user:bob"
    recorded = approvals.get_approval_by_id(item, tenant_id=flow.tenant)
    assert recorded is not None and recorded.decided_by == winner
    assert _where(decisions, item) == SETTLED

    await flow.engine().drive_approvals()
    assert flow.sent == ([flow.run_id] if settled[0] else [])


@pytest.mark.asyncio
async def test_past_its_deadline_it_is_expired_before_and_after_the_engine_notices(
    waiting, decisions
):
    flow = waiting()
    item = await flow.start()
    flow.let_time_run_out()

    assert _where(decisions, item) == EXPIRED
    assert flow.decide(item, APPROVED) is False
    assert item not in [r.id for r in approvals.list_pending_approvals(tenant_id=flow.tenant)]

    await flow.engine().drive_approvals()
    assert _where(decisions, item) == EXPIRED
    assert flow.sent == []
    assert flow.status() == "failed"

    decisions.dismiss("workflow", item, "user:alice")
    assert _where(decisions, item) == SETTLED


@pytest.mark.asyncio
async def test_what_an_expired_approval_says_is_true_when_the_workflow_goes_on(waiting, decisions):
    """``on_timeout: approve`` continues without an answer, so the Inbox must
    not say that the workflow stopped or that nothing was done."""
    flow = waiting(on_timeout="approve")
    item = await flow.start()
    flow.let_time_run_out()
    await flow.engine().drive_approvals()
    assert flow.sent == [flow.run_id]

    reason = decisions.get("workflow", item)["reason"]
    assert "stopped" not in reason
    assert "Runs" in reason


@pytest.mark.asyncio
async def test_a_late_answer_is_told_that_time_ran_out(waiting):
    """Not "already decided": nobody decided it."""
    from robothor.engine.tools.handlers.approvals import _handle_approve_workflow_step

    flow = waiting()
    await flow.start()
    flow.let_time_run_out()
    ctx = MagicMock(tenant_id=flow.tenant, agent_id="assistant")
    answer = await _handle_approve_workflow_step({"run_id": flow.run_id, "step_id": "gate"}, ctx)
    assert (answer["settled"], answer["status"]) == (False, "expired")
    assert "expired" in answer["message"]
