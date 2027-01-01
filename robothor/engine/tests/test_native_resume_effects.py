"""Checkpoint continuation is still the same work, even under a new request ID."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.runtime import effect_dispatch, effects
from robothor.engine.runtime.current import active_context, run_identity, runtime_entrypoint
from robothor.engine.tests.test_runtime_effects import effect_db, private_database  # noqa: F401
from robothor.engine.tools.dispatch import ToolContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Worker:
    def __init__(self):
        self.config = SimpleNamespace(tenant_id=str(uuid4()))
        self.saved = {}
        self.writes = []
        self.answers = []
        self.requests = []

    @runtime_entrypoint
    async def execute(
        self,
        agent_id,
        message,
        *,
        user_id="",
        tenant_id=None,
        correlation_id=None,
        resume_from_run_id=None,
        trigger_type=TriggerType.EVENT,
        confirmed=True,
        delegates=(),
        spawn_context=None,
    ):
        context = active_context.get()
        self.requests.append(context.request_id)
        run = AgentRun(
            agent_id=agent_id,
            tenant_id=tenant_id,
            user_id=user_id,
            resume_from_run_id=resume_from_run_id,
            parent_run_id=getattr(spawn_context, "parent_run_id", None),
            status=RunStatus.CANCELLED,
            trigger_type=trigger_type,
        )
        # The checkpoint predates this iteration's write. Do not include its
        # result in the saved messages: only the real journal can supply it.
        self.saved[run.id] = {"messages": [], "runtime_context": run_identity(run)}
        if delegates:
            await self.execute(
                delegates[0],
                message,
                user_id=user_id,
                tenant_id=tenant_id,
                trigger_type=TriggerType.SUB_AGENT,
                correlation_id=correlation_id,
                spawn_context=SimpleNamespace(parent_run_id=run.id),
                delegates=delegates[1:],
                confirmed=confirmed,
            )
            return run
        tool = ToolContext(agent_id=agent_id, tenant_id=tenant_id, user_id=user_id, run_id=run.id)

        async def write():
            self.writes.append(run.id)
            return {"id": "original-note"} if not confirmed else {"outcome_unknown": True}

        answer = await effect_dispatch.invoke(
            "append_fixture_entry", {"body": message}, tool, write
        )
        if answer.get("outcome_unknown") and run.id in self.writes:
            assert effects.resolve(
                context,
                answer["effect_id"],
                lambda _: effects.Verification(
                    "applied", True, "receipt:original", {"id": "original-note"}
                ),
            )
        self.answers.append(answer)
        return run


@pytest.fixture
def worker(effect_db, monkeypatch):  # noqa: F811
    worker = Worker()
    monkeypatch.setattr("robothor.engine.runtime.controls.stopped", lambda *args: False)
    monkeypatch.setattr(
        "robothor.engine.checkpoint.CheckpointManager.load_latest",
        lambda run_id, *, tenant_id: (
            worker.saved[run_id] if tenant_id == worker.config.tenant_id else None
        ),
    )
    return worker


@pytest.mark.parametrize("confirmed", [True, False])
async def test_resume_recovers_the_same_write_across_two_restarts(worker, confirmed):
    first = await worker.execute("worker", "one", confirmed=confirmed)
    second = await worker.execute("worker", "one", resume_from_run_id=first.id)
    await worker.execute("worker", "one", resume_from_run_id=second.id)
    assert len(set(worker.requests)) == 3
    assert worker.writes == [first.id]
    for answer in worker.answers[1:]:
        assert answer["recovered"] and answer["id"] == "original-note"
        assert (answer.get("verification") == "reported") is not confirmed


@pytest.mark.parametrize("change", ["principal", "agent"])
async def test_changed_identity_must_reconcile_without_receipt_or_dispatch(worker, change):
    first = await worker.execute("worker", "one", user_id="owner")
    await worker.execute(
        "other" if change == "agent" else "worker",
        "one",
        user_id="other" if change == "principal" else "owner",
        resume_from_run_id=first.id,
    )
    assert worker.writes == [first.id]
    refusal = worker.answers[-1]
    assert refusal["not_sent"] and not refusal["retryable"]
    assert "reconcil" in refusal["error"].lower()
    assert "original-note" not in str(refusal)


async def test_other_work_and_other_arguments_still_run(worker):
    first = await worker.execute("worker", "one")
    second = await worker.execute("worker", "two", resume_from_run_id=first.id)
    independent = await worker.execute("worker", "one")
    assert worker.writes == [first.id, second.id, independent.id]


@pytest.mark.parametrize("delegates", [("writer",), ("other",), ("lead", "writer"), ()])
async def test_resumed_family_reconciles_a_child_action_without_disclosing_it(worker, delegates):
    first = await worker.execute("parent", "one", user_id="person", delegates=("writer",))
    assert len(worker.writes) == 1
    second = await worker.execute(
        "parent", "one", user_id="person", delegates=delegates, resume_from_run_id=first.id
    )
    await worker.execute(
        "parent", "one", user_id="person", delegates=delegates, resume_from_run_id=second.id
    )
    assert len(worker.writes) == 1
    for refusal in worker.answers[1:]:
        assert refusal["not_sent"] and not refusal["retryable"]
        assert "reconcil" in refusal["error"].lower()
        assert "original-note" not in str(refusal)


async def test_new_delegated_job_and_new_arguments_still_run(worker):
    first = await worker.execute("parent", "one", delegates=("worker",))
    await worker.execute("parent", "two", delegates=("worker",), resume_from_run_id=first.id)
    await worker.execute("parent", "one", delegates=("worker",))
    assert len(worker.writes) == 3
