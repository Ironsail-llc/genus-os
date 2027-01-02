"""The approval STEP — suspend, survive, resume.

These run against a real database on purpose. The claim under test is "a
pending question survives the process", and every test here proves it the
only way that means anything: by throwing away the engine that asked and
finishing the run with a different one.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine.approvals import ApprovalDecision, decide_approval, get_approval
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.workflow import WorkflowEngine, parse_workflow

pytestmark = pytest.mark.integration

TENANT = "robothor-primary"


def _wf(**step_overrides) -> dict:
    """A three-step workflow with an approval gate in the middle."""
    gate = {
        "id": "gate",
        "type": "approval",
        "prompt": "Send the report?",
        "approval_timeout_hours": 24,
    }
    gate.update(step_overrides)
    return {
        "id": f"approval-test-{uuid.uuid4().hex[:8]}",
        "name": "Approval test",
        "steps": [
            {"id": "prepare", "type": "transform", "expression": "ready"},
            gate,
            {"id": "send", "type": "transform", "expression": "sent"},
        ],
    }


def _engine(wf_data: dict) -> WorkflowEngine:
    """An engine holding exactly one workflow, with alerting stubbed.

    A fresh engine per call is the point: resuming through a *different*
    instance than the one that suspended is what proves nothing in-process is
    holding the run together.
    """
    config = MagicMock()
    config.tenant_id = TENANT
    engine = WorkflowEngine(config, runner=MagicMock())
    engine._workflows[wf_data["id"]] = parse_workflow(wf_data)
    return engine


def _cleanup(run_id: str) -> None:
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM workflow_approvals WHERE run_id = %s", (run_id,))
        cur.execute("DELETE FROM workflow_run_steps WHERE run_id = %s", (run_id,))
        cur.execute("DELETE FROM workflow_runs WHERE id = %s", (run_id,))
        conn.commit()


@pytest.fixture
def no_alerts():
    """Silence the operator channels; their wiring is tested separately."""
    with (
        patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request"),
        patch("robothor.engine.workflow.WorkflowEngine._notify_run_failure"),
    ):
        yield


async def _run(engine: WorkflowEngine, wf_id: str):
    return await engine.execute(wf_id, trigger_type="cron")


class TestSuspend:
    @pytest.mark.asyncio
    async def test_the_run_stops_at_the_gate_and_says_so(self, no_alerts):
        data = _wf()
        engine = _engine(data)
        run = await _run(engine, data["id"])
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            # The step after the gate must NOT have run.
            assert "send" not in run.context["steps"]
            assert run.context["steps"]["prepare"]["status"] == "completed"
            assert run.context["_resume_step"] == "gate"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_a_suspended_run_carries_no_completion_time(self, no_alerts):
        """It has not completed. Stamping a time would make every duration
        query downstream read the wait as work."""
        data = _wf()
        engine = _engine(data)
        run = await _run(engine, data["id"])
        try:
            assert run.completed_at is None

            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status, completed_at FROM workflow_runs WHERE id = %s", (run.id,)
                )
                status, completed_at = cur.fetchone()
            assert status == "awaiting_approval"
            assert completed_at is None
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_the_question_is_a_row_with_the_rendered_prompt(self, no_alerts):
        data = _wf()
        engine = _engine(data)
        run = await _run(engine, data["id"])
        try:
            req = get_approval(run.id, "gate", tenant_id=TENANT)
            assert req is not None
            assert req.prompt == "Send the report?"
            assert req.status == "pending"
            assert run.id in req.detail  # the operator can find the run
        finally:
            _cleanup(run.id)


class TestResume:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trigger", "detail", "role"),
        [
            ("manual", "user:operator", "service"),
            ("manual", "api", "service"),
            ("agent", "agent:reader", "service"),
            ("cron", "fleet:test", "profile-reader"),
        ],
    )
    async def test_approved_read_keeps_the_workflow_account(self, no_alerts, trigger, detail, role):
        """Account-specific read grants still belong to the workflow after a restart."""
        data = _wf()
        data["steps"][2] = {"id": "check", "type": "tool", "tool_name": "list_tasks"}
        principal = f"service:workflow:{data['id']}"
        run = await _engine(data).execute(
            data["id"],
            trigger_type=trigger,
            trigger_detail=detail,
            user_id=principal,
            user_role=role,
        )
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            assert decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            later = _engine(data)
            call = later.runner.registry.execute = AsyncMock(return_value={"tasks": []})
            resumed = await later.resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.COMPLETED
            call.assert_awaited_once()
            assert call.await_args.kwargs["user_id"] == principal
            assert call.await_args.kwargs["user_role"] == role
            assert await _engine(data).resume_run(run.id) is None
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("origin", ["older", "human", "unrelated"])
    async def test_unverified_account_stops_before_dispatch(self, no_alerts, origin):
        from psycopg2.extras import Json

        from robothor.db.connection import get_connection

        data = _wf()
        data["steps"][2] = {"id": "check", "type": "tool", "tool_name": "list_tasks"}
        principal = f"service:workflow:{data['id']}"
        run = await _engine(data).execute(
            data["id"],
            trigger_type="manual",
            user_id=principal if origin != "unrelated" else "operator",
            user_role="owner" if origin == "human" else "service",
        )
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            if origin == "older":
                # Older manual checkpoints had no host record of the original account.
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "UPDATE workflow_run_steps SET tool_output=NULL "
                        "WHERE run_id=%s AND step_id='gate' AND status='waiting'",
                        (run.id,),
                    )
                    assert cur.rowcount == 1
                    cur.execute(
                        "UPDATE workflow_runs SET context=jsonb_set(context, '{_resume}', %s::jsonb) "
                        "WHERE id=%s",
                        (Json({"service_role": "service"}), run.id),
                    )
            assert decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            later = _engine(data)
            call = later.runner.registry.execute = AsyncMock(return_value={"tasks": []})
            resumed = await later.resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.FAILED
            assert "role" in resumed.error_message.lower()
            assert "check" not in resumed.context["steps"]
            call.assert_not_called()
        finally:
            _cleanup(run.id)

    @pytest.mark.parametrize("trigger", ["hook", "cron"])
    @pytest.mark.asyncio
    async def test_schedule_keeps_the_same_principal_and_role_after_approval(
        self, no_alerts, trigger
    ):
        data = _wf()
        principal = f"service:workflow:{data['id']}"
        run = await _engine(data).execute(
            data["id"],
            trigger_type=trigger,
            user_role="profile-reader",
            initial_context={"_resume": {"service_role": "other-role"}},
        )
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.COMPLETED
            assert (resumed.user_id, resumed.user_role) == (principal, "profile-reader")
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_unrecorded_caller_cannot_take_a_schedule_role_after_approval(self, no_alerts):
        data = _wf()
        run = await _engine(data).execute(
            data["id"],
            trigger_type="hook",
            user_id="other",
            user_role="profile-reader",
            initial_context={"_resume": {"service_role": "other-role"}},
        )
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.FAILED
            assert (
                "role" in resumed.error_message.lower() and "send" not in resumed.context["steps"]
            )
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_approval_finishes_the_run_in_a_brand_new_engine(self, no_alerts):
        """The durability claim, stated as a test.

        The engine that asked is discarded. A second engine — the stand-in
        for the process that comes back after a restart — reads the decision
        out of Postgres and finishes the work.
        """
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL

            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )

            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None
            assert resumed.status == RunStatus.COMPLETED
            assert resumed.context["steps"]["send"]["status"] == "completed"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_rejection_stops_the_run_without_calling_it_a_failure(self, no_alerts):
        """A declined action is the control working, not an error.

        FAILED would page the operator about their own decision — the fastest
        way to get a useful prompt muted.
        """
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.REJECTED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed.status == RunStatus.CANCELLED
            assert "rejected by operator" in resumed.error_message.lower()
            assert "send" not in resumed.context["steps"]
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_a_rejected_cron_run_is_not_paged(self, no_alerts):
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.REJECTED, decided_by="operator", tenant_id=TENANT
            )
            engine = _engine(data)
            with patch.object(engine, "_notify_run_failure") as notify:
                await engine.resume_run(run.id)
            notify.assert_not_called()
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_rejection_routes_to_on_reject_when_declared(self, no_alerts):
        data = _wf(on_reject="cleanup")
        data["steps"].append({"id": "cleanup", "type": "transform", "expression": "cleaned"})
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.REJECTED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed.status == RunStatus.COMPLETED
            assert resumed.context["steps"]["cleanup"]["status"] == "completed"
            assert "send" not in resumed.context["steps"]
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_resuming_an_undecided_run_changes_nothing(self, no_alerts):
        """The driver sweeps; it must not restart a run nobody answered."""
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            engine = _engine(data)
            # Nothing decided, so nothing to resume from — the run stays put.
            resumed = await engine.resume_run(run.id)
            assert resumed is not None
            assert resumed.status == RunStatus.AWAITING_APPROVAL
            assert get_approval(run.id, "gate", tenant_id=TENANT).status == "pending"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_a_terminal_run_is_never_resumed_twice(self, no_alerts):
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            assert (await _engine(data).resume_run(run.id)).status == RunStatus.COMPLETED
            # Second sweep, same decided approval: the run is terminal now.
            assert await _engine(data).resume_run(run.id) is None
        finally:
            _cleanup(run.id)


class TestResumeDoesNotRepeatWork:
    @pytest.mark.asyncio
    async def test_steps_before_the_gate_do_not_run_a_second_time(self, no_alerts):
        """The resume point is load-bearing, and only a side effect proves it.

        Re-entering at step 0 would look identical for idempotent steps and
        would send the email twice for a real one. So the pre-gate step here
        counts its own executions: exactly one across suspend and resume.
        """
        data = _wf()
        data["steps"][0] = {
            "id": "prepare",
            "type": "tool",
            "tool_name": "send_the_thing",
            "tool_args": {},
        }
        calls: list[str] = []

        async def _fake_tool(self, step, run, result):
            calls.append(step.id)
            result.status = WorkflowStepStatus.COMPLETED
            result.output_text = "sent"

        with patch.object(WorkflowEngine, "_run_tool_step", _fake_tool):
            run = await _run(_engine(data), data["id"])
            try:
                assert calls == ["prepare"]

                decide_approval(
                    run.id,
                    "gate",
                    ApprovalDecision.APPROVED,
                    decided_by="operator",
                    tenant_id=TENANT,
                )
                resumed = await _engine(data).resume_run(run.id)

                assert resumed.status == RunStatus.COMPLETED
                assert calls == ["prepare"], (
                    f"pre-gate work repeated on resume: {calls} — a resumed run "
                    "must not re-send what it already sent"
                )
            finally:
                _cleanup(run.id)


class TestTimeout:
    @pytest.mark.asyncio
    async def test_unanswered_by_default_fails_the_run(self, no_alerts):
        """Silence is not consent. A gate that nobody answered did not get
        the decision it was written to require."""
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            _force_expiry(run.id, "gate")
            engine = _engine(data)
            await engine.drive_approvals()

            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (run.id,))
                assert cur.fetchone()[0] == "failed"
            assert get_approval(run.id, "gate", tenant_id=TENANT).status == "expired"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_on_timeout_approve_is_opt_in_and_works(self, no_alerts):
        """Low-stakes gates may treat silence as consent — but only when the
        YAML says so, so the choice is visible where it is made."""
        data = _wf(on_timeout="approve")
        run = await _run(_engine(data), data["id"])
        try:
            _force_expiry(run.id, "gate")
            await _engine(data).drive_approvals()

            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (run.id,))
                assert cur.fetchone()[0] == "completed"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_an_expired_question_is_kept_not_deleted(self, no_alerts):
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            _force_expiry(run.id, "gate")
            await _engine(data).drive_approvals()
            row = get_approval(run.id, "gate", tenant_id=TENANT)
            assert row is not None
            assert row.status == "expired"
            assert row.decided_by == "timeout"
        finally:
            _cleanup(run.id)


class TestDriver:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("older", ["completed", "unloaded", "previous_gate"])
    async def test_old_decisions_cannot_fill_the_page_before_a_ready_run(self, no_alerts, older):
        from robothor.db.connection import get_connection
        from robothor.engine import approvals

        data = _wf()
        earlier = _wf() if older == "unloaded" else data
        if older == "previous_gate":
            earlier["steps"].insert(2, {"id": "next", "type": "approval", "prompt": "Proceed?"})
        old = await _run(_engine(earlier), earlier["id"])
        runs = [old.id]
        try:
            decide_approval(
                old.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            if older != "unloaded":
                prior = await _engine(earlier).resume_run(old.id)
                assert prior is not None
                if older == "previous_gate":
                    assert prior.status == RunStatus.AWAITING_APPROVAL
                    assert prior.context["_resume_step"] == "next"
                else:
                    assert prior.status == RunStatus.COMPLETED

            ready = _wf()
            if older == "completed":
                ready = data
            run = await _run(_engine(ready), ready["id"])
            runs.append(run.id)
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            engine = _engine(ready)
            if older == "previous_gate":
                engine._workflows[earlier["id"]] = parse_workflow(earlier)
            # One older decision fills this whole page on its own.
            with patch.object(approvals, "_DRIVER_BATCH", 1):
                counts = await engine.drive_approvals()

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (run.id,))
                assert cur.fetchone()[0] == "completed"
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (old.id,))
                expected = "completed" if older == "completed" else "awaiting_approval"
                assert cur.fetchone()[0] == expected
            assert counts["resumed"] == 1
        finally:
            for run_id in runs:
                _cleanup(run_id)

    @pytest.mark.asyncio
    async def test_the_sweep_resumes_a_decided_run(self, no_alerts):
        """Nobody calls resume_run by hand in production. If the driver does
        not find the decision, the feature is decoration."""
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            counts = await _engine(data).drive_approvals()
            assert counts["resumed"] >= 1

            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (run.id,))
                assert cur.fetchone()[0] == "completed"
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_legacy_scheduled_wait_with_only_local_steps_can_finish(self, no_alerts):
        """An old wait has no saved service role, but needs no dispatch to finish."""
        from robothor.db.connection import get_connection

        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE workflow_runs SET context=context - '_resume' WHERE id=%s",
                    (run.id,),
                )
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.COMPLETED
            assert resumed.user_role == ""
            assert resumed.context["steps"]["send"]["output_text"] == "sent"
            assert await _engine(data).resume_run(run.id) is None
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "post",
        [
            {"id": "send", "type": "tool", "tool_name": "synthetic_noop"},
            {"id": "send", "type": "agent", "agent_id": "synthetic"},
            {"id": "send", "type": "llm", "prompt": "State a value"},
            {
                "id": "send",
                "type": "parallel",
                "parallel_steps": [{"id": "child", "type": "transform", "expression": "local"}],
            },
        ],
    )
    async def test_legacy_scheduled_wait_does_not_run_nonlocal_steps(self, no_alerts, post):
        from robothor.db.connection import get_connection

        data = _wf()
        data["steps"][2] = post
        run = await _run(_engine(data), data["id"])
        try:
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE workflow_runs SET context=context - '_resume' WHERE id=%s",
                    (run.id,),
                )
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            engine = _engine(data)
            resumed = await engine.resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.FAILED
            assert "send" not in resumed.context["steps"]
            engine.runner.registry.execute.assert_not_called()
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_present_invalid_saved_marker_does_not_get_legacy_local_exception(
        self, no_alerts
    ):
        from psycopg2.extras import Json

        from robothor.db.connection import get_connection

        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE workflow_runs SET context=jsonb_set(context, '{_resume}', %s::jsonb) "
                    "WHERE id=%s",
                    (Json({"resumable": True}), run.id),
                )
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.FAILED
            assert "send" not in resumed.context["steps"]
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_new_noncanonical_scheduled_caller_gets_an_explicit_hold_marker(self, no_alerts):
        data = _wf()
        run = await _engine(data).execute(
            data["id"],
            trigger_type="cron",
            user_id="synthetic-caller",
            initial_context={"_resume": {"service_role": "service"}},
        )
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            assert run.context["_resume"] == {"resumable": False}
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            resumed = await _engine(data).resume_run(run.id)
            assert resumed is not None and resumed.status == RunStatus.FAILED
            assert "send" not in resumed.context["steps"]
        finally:
            _cleanup(run.id)

    @pytest.mark.asyncio
    async def test_a_quiet_sweep_is_harmless(self, no_alerts):
        data = _wf()
        counts = await _engine(data).drive_approvals()
        assert counts["resumed"] == 0

    @pytest.mark.asyncio
    async def test_one_unresumable_run_does_not_stop_the_others(self, no_alerts):
        """A workflow removed from disk while a run waited must not wedge the
        sweep for every other pending decision."""
        data = _wf()
        run = await _run(_engine(data), data["id"])
        try:
            decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            # An engine that no longer knows this workflow: the file was
            # deleted or renamed between suspend and resume.
            engine = _engine(data)
            engine._workflows.clear()
            counts = await engine.drive_approvals()
            assert counts["unresumable"] >= 1
            assert counts["resumed"] == 0
        finally:
            _cleanup(run.id)


class TestParsing:
    def test_an_approval_step_requires_a_prompt(self):
        data = _wf()
        del data["steps"][1]["prompt"]
        with pytest.raises(ValueError, match="require a prompt"):
            parse_workflow(data)

    def test_on_timeout_must_be_a_known_policy(self):
        data = _wf(on_timeout="maybe")
        with pytest.raises(ValueError, match="on_timeout must be"):
            parse_workflow(data)

    def test_approval_cannot_hide_inside_a_parallel_branch(self):
        """One run has one resume point. Suspending a single branch would
        strand its siblings."""
        data = {
            "id": "bad",
            "steps": [
                {
                    "id": "fan",
                    "type": "parallel",
                    "parallel_steps": [
                        {"id": "gate", "type": "approval", "prompt": "?"},
                    ],
                }
            ],
        }
        with pytest.raises(ValueError, match="cannot run inside parallel"):
            parse_workflow(data)


class TestNoDoublePaging:
    @pytest.mark.asyncio
    async def test_the_operator_is_asked_once_across_restarts(self):
        """A crash loop that re-asks every restart is how a prompt gets muted."""
        data = _wf()
        with patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request") as notify:
            run = await _run(_engine(data), data["id"])
            try:
                assert notify.call_count == 1
                # Restart: a new engine re-enters the same waiting step.
                again = await _engine(data).resume_run(run.id)
                assert again.status == RunStatus.AWAITING_APPROVAL
                assert notify.call_count == 1  # still one
            finally:
                _cleanup(run.id)


def _force_expiry(run_id: str, step_id: str) -> None:
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_approvals SET expires_at = %s WHERE run_id = %s AND step_id = %s",
            (datetime.now(UTC) - timedelta(minutes=1), run_id, step_id),
        )
        conn.commit()


def _unused_status_import_guard() -> None:  # pragma: no cover
    """Keeps WorkflowStepStatus imported for readers of this module."""
    assert WorkflowStepStatus.WAITING == "waiting"


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "change", ["same", "corrected", "forgotten", "lost source", "partial", "rejected"]
)
@pytest.mark.parametrize(
    ("trigger", "detail"), [("cron", ""), ("manual", ""), ("api", ""), ("cron", "fleet:test")]
)
async def test_approval_rechecks_completed_memory_before_a_new_step(
    no_alerts, change, wrapped, trigger, detail
):
    """The operator approved the old plan, not using its evidence after withdrawal."""
    from psycopg2.extras import RealDictCursor

    from robothor.db.connection import get_connection
    from robothor.engine.tools.handlers.memory import _format_results

    data = _wf()
    data["steps"][0] = {
        "id": "prepare",
        "type": "tool",
        "tool_name": "search_memory",
        "tool_args": {"query": "preferred delivery shelf"},
    }
    if wrapped:
        data["steps"][0].update(
            tool_name="tool_call",
            tool_args={
                "name": "search_memory",
                "arguments": '{"query":"preferred delivery shelf"}',
            },
        )
    scheduled = trigger == "cron" and not detail
    if not scheduled:
        data["steps"][-1]["expression"] = "{{ steps.prepare.tool_output.results[0].fact }}"
    engine = _engine(data)
    with get_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "INSERT INTO memory_facts (tenant_id, fact_text, category, source_type) "
            "VALUES (%s, 'Use the cedar shelf.', 'preference', 'manual') "
            "RETURNING id, fact_text, category, confidence, origin, metadata",
            (TENANT,),
        )
        fact = dict(cur.fetchone())
    output = _format_results([fact], "default")
    if change == "lost source":
        del output["results"][0]["id"]
    if change == "partial":
        output = {"preview": str(output), "truncated": True}
    engine.runner.registry.execute = AsyncMock(return_value=output)
    run = None
    try:
        run = await engine.execute(data["id"], trigger_type=trigger, trigger_detail=detail)
        assert run.status == RunStatus.AWAITING_APPROVAL
        engine.runner.registry.execute.assert_awaited_once()
        with get_connection() as conn, conn.cursor() as cur:
            if change in ("corrected", "rejected"):
                cur.execute(
                    "UPDATE memory_facts SET fact_text='Use the oak shelf.' WHERE id=%s",
                    (fact["id"],),
                )
            if change == "forgotten":
                cur.execute("UPDATE memory_facts SET is_active=false WHERE id=%s", (fact["id"],))
        decide_approval(
            run.id,
            "gate",
            ApprovalDecision.REJECTED if change == "rejected" else ApprovalDecision.APPROVED,
            decided_by="operator",
            tenant_id=TENANT,
        )
        later = _engine(data)
        with patch.object(later, "_notify_run_failure") as notify:
            resumed = await later.resume_run(run.id)
        assert resumed is not None
        if change == "rejected":
            assert resumed.status == RunStatus.CANCELLED
            assert "send" not in resumed.context["steps"]
            notify.assert_not_called()
        elif change == "same":
            assert resumed.status == RunStatus.COMPLETED
            expected = "sent" if scheduled else fact["fact_text"]
            assert resumed.context["steps"]["send"]["output_text"] == expected
        else:
            assert resumed.status == RunStatus.FAILED
            assert "send" not in resumed.context["steps"]
            assert "evidence" in resumed.error_message.lower()
            assert "shelf" not in resumed.error_message
        later.runner.registry.execute.assert_not_called()
        assert await _engine(data).resume_run(run.id) is None
    finally:
        if run:
            _cleanup(run.id)
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM memory_facts WHERE id=%s AND tenant_id=%s", (fact["id"], TENANT)
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("reader", ["skill_view", "invoke_skill"])
@pytest.mark.parametrize("case", ["current", "prerequisite", "edited", "unrelated"])
async def test_approval_uses_only_the_skill_version_the_workflow_read(
    tmp_path, no_alerts, monkeypatch, reader, case, wrapped
):
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers.skills import _invoke_skill, _skill_view

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))

    def teach(name, line):
        path = tmp_path / "brain" / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        needs = "depends_on: [labels]\n" if name == "packing" else ""
        path.write_text(f"---\nname: {name}\ndescription: Packing test\n{needs}---\n{line}\n")

    async def read(name, args, **kwargs):
        from robothor.engine.wrapped_call import inner_call

        name, args = inner_call(name, args)
        assert name == reader
        ctx = ToolContext(
            agent_id=kwargs["agent_id"], tenant_id=kwargs["tenant_id"], workspace=str(tmp_path)
        )
        handler = _invoke_skill if name == "invoke_skill" else _skill_view
        return await handler(args, ctx)

    teach("packing", "Use the cedar shelf.")
    teach("labels", "Use round labels.")
    data = _wf()
    data["steps"][0] = {
        "id": "prepare",
        "type": "tool",
        "tool_name": reader,
        "tool_args": {"name": "packing"},
    }
    if wrapped:
        data["steps"][0].update(
            tool_name="tool_call", tool_args={"name": reader, "arguments": {"name": "packing"}}
        )
    engine = _engine(data)
    engine.runner.registry.execute = AsyncMock(side_effect=read)
    run = await _run(engine, data["id"])
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert "cedar" in run.context["steps"]["prepare"]["tool_output"]["content"]
        assert "cedar" not in str(run.context["_resume"])
        engine.runner.registry.execute.assert_awaited_once()
        if case == "edited":
            teach("packing", "Use the oak shelf.")
        elif case == "prerequisite":
            teach("labels", "Use square labels.")
        elif case == "unrelated":
            teach("ordering", "Use the back room.")
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        later = _engine(data)
        resumed = await later.resume_run(run.id)
        assert resumed is not None
        if case == "edited" or (case == "prerequisite" and reader == "invoke_skill"):
            assert resumed.status == RunStatus.FAILED
            assert "send" not in resumed.context["steps"]
            assert "cedar" not in resumed.error_message
        else:
            assert resumed.status == RunStatus.COMPLETED
            assert "send" in resumed.context["steps"]
        later.runner.registry.execute.assert_not_called()
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
async def test_restart_does_not_use_missing_checkpoint_values_after_approval(no_alerts):
    import json

    from robothor.db.connection import get_connection

    data = _wf()
    marker = "fictional phrase for storage"
    engine = _engine(data)
    run = await engine.execute(
        data["id"], trigger_type="cron", initial_context={"event": {"password": marker}}
    )
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert run.context["event"]["password"] == marker
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT context FROM workflow_runs WHERE id=%s", (run.id,))
            saved = cur.fetchone()[0]
        assert marker not in json.dumps(saved)
        assert saved["_checkpoint_redacted"]
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        resumed = await _engine(data).resume_run(run.id)
        assert resumed is not None and resumed.status == RunStatus.FAILED
        assert "redact" in resumed.error_message.lower()
        assert "send" not in resumed.context["steps"]
        assert await _engine(data).resume_run(run.id) is None
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
async def test_another_engine_cannot_claim_the_wait_for_source_checks(no_alerts):
    data = _wf()
    run = await _run(_engine(data), data["id"])
    try:
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        other = _engine(data)
        other.config.tenant_id = "separate-workspace"
        with patch.object(other, "_claim_decided_run", return_value="race") as claim:
            assert await other.resume_run(run.id) is None
            claim.assert_not_called()
        assert (await _engine(data).resume_run(run.id)).status == RunStatus.COMPLETED
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
async def test_a_gate_added_while_queued_records_the_service_that_starts_it(no_alerts):
    data = _wf()
    before = {**data, "steps": data["steps"][:1]}
    engine = _engine(before)
    with patch.object(engine, "_as_it_starts", return_value=parse_workflow(data)):
        run = await _run(engine, data["id"])
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert run.context["_resume"] == {"service_role": run.user_role}
        assert run.user_role
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        assert (await _engine(data).resume_run(run.id)).status == RunStatus.COMPLETED
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision",
    [
        "reject",
        "reject_cleanup",
        "reject_using_secret",
        "expired",
        "expired_reject",
        "expired_approve",
    ],
)
async def test_a_settled_decision_survives_missing_context(no_alerts, decision):
    from robothor.db.connection import get_connection
    from robothor.engine.approvals import expire_overdue_approvals

    data = _wf(
        on_timeout={"expired_reject": "reject", "expired_approve": "approve"}.get(decision, "abort")
    )
    if decision in ("reject_cleanup", "reject_using_secret"):
        data["steps"][1]["on_reject"] = "cleanup"
        data["steps"].append(
            {
                "id": "cleanup",
                "type": "transform",
                "expression": "{{event.password}}"
                if decision == "reject_using_secret"
                else "cancelled",
            }
        )
    marker = "fictional phrase for storage"
    run = await _engine(data).execute(
        data["id"], trigger_type="cron", initial_context={"event": {"password": marker}}
    )
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        if decision.startswith("expired"):
            _force_expiry(run.id, "gate")
            expire_overdue_approvals(tenant_id=TENANT)
        else:
            decide_approval(
                run.id, "gate", ApprovalDecision.REJECTED, decided_by="operator", tenant_id=TENANT
            )
        fresh = _engine(data)
        with patch.object(fresh, "_notify_run_failure") as notify:
            resumed = await fresh.resume_run(run.id)
        assert "send" not in resumed.context["steps"]
        if decision in ("reject", "expired_reject"):
            assert resumed.status == RunStatus.CANCELLED
            notify.assert_not_called()
        elif decision == "reject_cleanup":
            assert resumed.status == RunStatus.COMPLETED
            assert resumed.context["steps"]["cleanup"]["output_text"] == "cancelled"
            notify.assert_not_called()
        elif decision == "expired":
            assert resumed.status == RunStatus.FAILED
            assert "expired unanswered" in resumed.error_message
        else:
            assert resumed.status == RunStatus.FAILED
            assert "redact" in resumed.error_message.lower()
            assert "cleanup" not in resumed.context["steps"]
        assert await fresh.resume_run(run.id) is None
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT context::text FROM workflow_runs WHERE id=%s", (run.id,))
            assert marker not in cur.fetchone()[0]
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "detail"), [("manual", ""), ("api", ""), ("cron", "fleet:test")]
)
@pytest.mark.parametrize("dependent", [False, True])
async def test_unrelated_redaction_does_not_stop_a_literal_acknowledgement(
    no_alerts, trigger, detail, dependent
):
    from robothor.db.connection import get_connection

    data = _wf()
    if dependent:
        data["steps"][-1]["expression"] = "{{event.password}}"
    marker = "sensitive example"
    run = await _engine(data).execute(
        data["id"],
        trigger_type=trigger,
        trigger_detail=detail,
        initial_context={"event": {"password": marker}},
    )
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        resumed = await _engine(data).resume_run(run.id)
        assert resumed is not None
        if dependent:
            assert resumed.status == RunStatus.FAILED
            assert "redact" in resumed.error_message.lower()
            assert "send" not in resumed.context["steps"]
        else:
            assert resumed.status == RunStatus.COMPLETED
            assert resumed.context["steps"]["send"]["output_text"] == "sent"
        assert await _engine(data).resume_run(run.id) is None
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT context::text FROM workflow_runs WHERE id=%s", (run.id,))
            assert marker not in cur.fetchone()[0]
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "hook", "cron"])
async def test_ordinary_page_and_issue_fields_survive_a_gate(no_alerts, trigger):
    data = _wf()
    data["steps"][-1]["expression"] = "{{event.issue_key}} in {{event.project_key}}"
    event = {
        "next_page_token": None,
        "previous_token": "",
        "issue_key": "DOC-29",
        "project_key": "DOC",
    }
    run = await _engine(data).execute(
        data["id"], trigger_type=trigger, initial_context={"event": event}
    )
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        resumed = await _engine(data).resume_run(run.id)
        assert resumed.status == RunStatus.COMPLETED
        assert resumed.context["event"] == event
        assert resumed.context["steps"]["send"]["output_text"] == "DOC-29 in DOC"
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_a_removed_read_declaration_does_not_make_a_saved_reply_current(no_alerts, wrapped):
    from unittest.mock import AsyncMock

    data = _wf()
    name = "example_weather_read"
    data["steps"][0] = {
        "id": "prepare",
        "type": "tool",
        "tool_name": "tool_call" if wrapped else name,
        "tool_args": {"name": name, "arguments": "{}"} if wrapped else {},
    }
    before = _engine(data)
    before.runner.registry.execute = AsyncMock(return_value={"result": "clear"})
    with patch("robothor.engine.tools.read_only.declared_read_only_tools", return_value={name}):
        run = await _run(before, data["id"])
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        before.runner.registry.execute.assert_awaited_once()
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        after = _engine(data)
        with patch(
            "robothor.engine.tools.read_only.declared_read_only_tools", return_value=frozenset()
        ):
            resumed = await after.resume_run(run.id)
        assert resumed.status == RunStatus.FAILED
        assert "evidence" in resumed.error_message.lower()
        assert "send" not in resumed.context["steps"]
        assert resumed.context["_resume"]["read_tools"]["prepare"] == name
        after.runner.registry.execute.assert_not_called()
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
async def test_the_original_gate_is_available_when_validating_a_saved_query(no_alerts):
    from dataclasses import replace

    import yaml

    data = _wf()
    original = yaml.safe_dump(data)
    engine = _engine(data)
    definition = replace(engine._workflows[data["id"]], source=original)
    with patch.object(engine, "_as_it_starts", return_value=definition):
        run = await _run(engine, data["id"])
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        observed = []

        def current(saved, wf, config):
            observed.append(
                (saved.context.get("_resume_step"), saved.context.get("_definition"), wf.source)
            )
            return True

        with patch("robothor.engine.workflow_resume.saved_memory_current", side_effect=current):
            resumed = await _engine(data).resume_run(run.id)
        assert resumed.status == RunStatus.COMPLETED
        assert observed == [("gate", original, original)]
        assert "_resume_step" not in resumed.context and "_definition" not in resumed.context
    finally:
        _cleanup(run.id)


@pytest.mark.asyncio
async def test_a_stored_gate_replaced_by_an_action_cannot_run(no_alerts):
    data = _wf()
    run = await _run(_engine(data), data["id"])
    try:
        assert run.status == RunStatus.AWAITING_APPROVAL
        decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        data["steps"][1] = {"id": "gate", "type": "tool", "tool_name": "example_write"}
        after = _engine(data)
        after.runner.registry.execute = AsyncMock(return_value={"ok": True})
        resumed = await after.resume_run(run.id)
        assert resumed.status == RunStatus.FAILED
        assert "approval gate" in resumed.error_message.lower()
        assert "send" not in resumed.context["steps"]
        after.runner.registry.execute.assert_not_awaited()
    finally:
        _cleanup(run.id)
