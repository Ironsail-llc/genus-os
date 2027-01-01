"""Checkpoint continuation is still the same work, even under a new request ID."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg2.extras import Json

from robothor.engine.checkpoint import CheckpointManager
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.runtime import effect_dispatch, effects
from robothor.engine.runtime.current import active_context, run_identity, runtime_entrypoint
from robothor.engine.tests.test_runtime_effects import effect_db, private_database  # noqa: F401
from robothor.engine.tools.dispatch import ToolContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Worker:
    def __init__(self, connect):
        self.config = SimpleNamespace(tenant_id=str(uuid4()))
        self.connect = connect
        self.writes = []
        self.answers = []
        self.requests = []

    def save(self, run, identity):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_runs(id, tenant_id, runtime_context, correlation_id) "
                "VALUES (%s, %s, %s, %s)",
                (run.id, run.tenant_id, Json(identity), identity["request_id"]),
            )
        assert CheckpointManager(run_id=run.id).save(1, [{"role": "user", "content": "start"}])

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
        await asyncio.to_thread(self.save, run, run_identity(run))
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
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS agent_run_checkpoints("
            "run_id UUID,step_number INTEGER,messages JSONB,scratchpad JSONB,plan JSONB,"
            "schema_version INTEGER)"
        )
    monkeypatch.setattr("robothor.engine.runtime.controls.stopped", lambda *args: False)
    monkeypatch.setattr("robothor.db.connection.get_connection", effect_db)
    monkeypatch.setattr("robothor.engine.checkpoint._stored_credentials", lambda tenant: ())
    return Worker(effect_db)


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


@pytest.mark.parametrize("delegate", [(), ("writer",)])
async def test_resuming_the_same_checkpoint_twice_holds_the_first_continuations_write(
    worker, delegate
):
    original = await worker.execute("reader", "one")
    await worker.execute("reader", "two", delegates=delegate, resume_from_run_id=original.id)
    assert len(worker.writes) == 2
    await worker.execute("reader", "two", delegates=delegate, resume_from_run_id=original.id)
    assert len(worker.writes) == 2
    refusal = worker.answers[-1]
    assert refusal["not_sent"] and "reconcil" in refusal["error"].lower()
    assert "original-note" not in str(refusal)


async def test_legacy_parent_correlation_still_identifies_its_childs_write(worker):
    first = await worker.execute("reader", "one", delegates=("writer",))
    with worker.connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE agent_runs SET runtime_context='{}' WHERE id=%s", (first.id,))
    await worker.execute("reader", "one", delegates=("writer",), resume_from_run_id=first.id)
    assert len(worker.writes) == 1
    assert worker.answers[-1]["not_sent"]
    assert "original-note" not in str(worker.answers[-1])
