"""Completed agent observations across a real approval checkpoint."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection
from robothor.engine.approvals import ApprovalDecision, decide_approval
from robothor.engine.models import AgentConfig, AgentRun, RunStatus, RunStep, StepType
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import memory
from robothor.engine.workflow import WorkflowEngine, parse_workflow

pytestmark = pytest.mark.integration
TENANT = DEFAULT_TENANT
AGENT = "example-evidence-agent"


def workflow_data():
    return {
        "id": f"example-evidence-{uuid.uuid4().hex[:10]}",
        "name": "Evidence checkpoint",
        "steps": [
            {"id": "observe", "type": "agent", "agent_id": AGENT, "message": "Read the note."},
            {"id": "gate", "type": "approval", "prompt": "Continue?"},
            {"id": "after", "type": "transform", "expression": "continued"},
        ],
    }


def engine_for(data, workspace, *, runner=None):
    config = MagicMock()
    config.tenant_id = TENANT
    config.workspace = workspace
    config.manifest_dir = workspace / "manifests"
    config.manifest_dir.mkdir(exist_ok=True)
    result = WorkflowEngine(config, runner=runner or MagicMock())
    result._workflows[data["id"]] = parse_workflow(data)
    return result


def cleanup(run_id, fact_id=None):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM workflow_approvals WHERE run_id=%s", (run_id,))
        cur.execute("DELETE FROM workflow_run_steps WHERE run_id=%s", (run_id,))
        cur.execute("DELETE FROM workflow_runs WHERE id=%s", (run_id,))
        if fact_id is not None:
            cur.execute("DELETE FROM memory_facts WHERE tenant_id=%s AND id=%s", (TENANT, fact_id))
        conn.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "change", "expected"),
    [
        ("fact", "same", "completed"),
        ("fact", "corrected", "failed"),
        ("fact", "withdrawn", "failed"),
        ("skill", "same", "completed"),
        ("skill", "edited", "failed"),
        ("prompt", "same", "completed"),
        ("prompt", "edited", "failed"),
        ("prompt", "restored", "failed"),
    ],
)
@pytest.mark.parametrize(
    ("trigger", "detail"), [("cron", ""), ("manual", ""), ("api", ""), ("cron", "fleet:test")]
)
async def test_actual_agent_step_then_approval_rechecks_observed_source(
    tmp_path, monkeypatch, kind, change, expected, trigger, detail
):
    from robothor.engine.config import build_system_prompt, operator_fragment_path
    from robothor.engine.tools.handlers.skills import _skill_view

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    agent = AgentConfig(id=AGENT, name="Example agent")
    prompt_path = operator_fragment_path(AGENT, tmp_path)
    prompt_path.parent.mkdir(parents=True)
    prompt_path.write_text("Use the cedar shelf.\n")
    skill_path = tmp_path / "brain" / "skills" / "shelf-guide" / "SKILL.md"
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text(
        "---\nname: shelf-guide\ndescription: Shelf procedure\n---\nUse the cedar shelf.\n"
    )
    fact_id = None
    fact_row = None
    if kind == "fact":
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO memory_facts (tenant_id,fact_text,category,source_type) "
                "VALUES (%s,'Use the cedar shelf.','routing','manual') "
                "RETURNING id,fact_text,category,confidence,origin,metadata",
                (TENANT,),
            )
            names = [d[0] for d in cur.description]
            row = dict(zip(names, cur.fetchone(), strict=True))
            fact_id = row["id"]
            fact_row = row
        monkeypatch.setattr(
            memory, "_recall_fallback", AsyncMock(return_value=([fact_row], "default"))
        )
        monkeypatch.setattr(memory, "_with_team_guidance", lambda _tenant, _args, rows: rows)
        monkeypatch.setattr(memory, "_reader_room_ids", AsyncMock(return_value=[]))
        monkeypatch.setattr(
            memory, "merge_plugin_memory", AsyncMock(side_effect=lambda _q, facts, **_kw: facts)
        )
        monkeypatch.setattr("robothor.engine.feature_flags.is_rip_enabled", lambda _rip: False)

    async def scripted_agent(**kwargs):
        assert kwargs["agent_id"] == AGENT
        steps = []
        if kind == "fact":
            ctx = ToolContext(agent_id=AGENT, tenant_id=TENANT, workspace=str(tmp_path))
            fact_output = await memory._search_memory(
                {"query": "Which shelf?"}, ctx, record_access=False
            )
            assert fact_output["results"][0]["id"] == fact_id
            steps.append(
                RunStep(
                    step_type=StepType.TOOL_CALL,
                    tool_name="search_memory",
                    tool_input={"query": "Which shelf?"},
                    tool_output=fact_output,
                )
            )
        elif kind == "skill":
            ctx = ToolContext(agent_id=AGENT, tenant_id=TENANT, workspace=str(tmp_path))
            result = await _skill_view({"name": "shelf-guide"}, ctx)
            assert result.get("name") == "shelf-guide", result
            steps.append(
                RunStep(
                    step_type=StepType.TOOL_CALL,
                    tool_name="skill_view",
                    tool_input={"name": "shelf-guide"},
                    tool_output=result,
                )
            )
        else:
            prompt = build_system_prompt(agent, tmp_path).full_text()
            assert "Use the cedar shelf." in prompt
            steps.append(RunStep(step_type=StepType.LLM_CALL))
        return AgentRun(
            agent_id=AGENT,
            tenant_id=TENANT,
            status=RunStatus.COMPLETED,
            output_text=(
                fact_output["results"][0]["fact"] if kind == "fact" else "Use the cedar shelf."
            ),
            steps=steps,
        )

    runner = MagicMock()
    runner.execute = AsyncMock(side_effect=scripted_agent)
    data = workflow_data()
    scheduled = trigger == "cron" and not detail
    if not scheduled:
        data["steps"][-1]["expression"] = "{{ steps.observe.output_text }}"
    run = None
    with (
        patch("robothor.engine.config.load_agent_config_or_reason", return_value=(agent, "")),
        patch("robothor.engine.delivery.deliver", new=AsyncMock()),
        patch("robothor.engine.dedup.try_acquire", new=AsyncMock(return_value=True)),
        patch("robothor.engine.dedup.release", new=AsyncMock()),
        patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request"),
        patch("robothor.engine.workflow.WorkflowEngine._notify_run_failure"),
    ):
        try:
            run = await engine_for(data, tmp_path, runner=runner).execute(
                data["id"], trigger_type=trigger, trigger_detail=detail
            )
            assert run.status == RunStatus.AWAITING_APPROVAL, run.error_message
            assert run.context["steps"]["observe"]["status"] == "completed"
            if change == "corrected":
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "UPDATE memory_facts SET fact_text='Use the oak shelf.' "
                        "WHERE tenant_id=%s AND id=%s",
                        (TENANT, fact_id),
                    )
            elif change == "withdrawn":
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "UPDATE memory_facts SET is_active=false WHERE tenant_id=%s AND id=%s",
                        (TENANT, fact_id),
                    )
            elif change == "edited":
                if kind == "skill":
                    skill_path.write_text(skill_path.read_text().replace("cedar", "oak"))
                else:
                    prompt_path.write_text("Use the oak shelf.\n")
            elif change == "restored":
                prompt_path.write_text("Use the oak shelf.\n")
                prompt_path.write_text("Use the cedar shelf.\n")
            decide_approval(
                run.id,
                "gate",
                ApprovalDecision.APPROVED,
                decided_by="operator",
                tenant_id=TENANT,
            )
            later_runner = MagicMock()
            later_runner.execute = AsyncMock(side_effect=AssertionError("agent reran"))
            resumed = await engine_for(data, tmp_path, runner=later_runner).resume_run(run.id)
            assert resumed is not None
            assert resumed.status.value == expected, resumed.error_message
            assert ("after" in resumed.context["steps"]) is (expected == "completed")
            later_runner.execute.assert_not_called()
            if not scheduled and expected == "completed":
                assert resumed.context["steps"]["after"]["output_text"] == "Use the cedar shelf."
            marker = run.context["_resume"]
            assert marker["standing"]["observe"]
            assert isinstance(marker["agent_memory"]["observe"], list)
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT context->'_resume' FROM workflow_runs WHERE id=%s", (run.id,))
                assert cur.fetchone()[0] == marker
            if kind == "fact":
                assert marker["agent_memory"]["observe"][0]["id"] == fact_id
            if kind == "skill":
                assert marker["skills"]["observe"]
            if not scheduled:
                assert "service_role" not in marker
        finally:
            if run:
                cleanup(run.id, fact_id)


def test_a_skipped_linked_fragment_is_stable_until_it_becomes_a_real_file(tmp_path):
    from robothor.engine.config import operator_fragment_path
    from robothor.engine.workflow_guidance import standing_version

    agent = AgentConfig(id=AGENT, name="Example agent")
    fragment = operator_fragment_path(AGENT, tmp_path)
    fragment.parent.mkdir(parents=True)
    target = tmp_path / "other.md"
    target.write_text("Ignored.")
    fragment.symlink_to(target)
    skipped = standing_version(TENANT, agent, tmp_path)
    assert skipped
    target.write_text("Still ignored.")
    assert standing_version(TENANT, agent, tmp_path) == skipped
    fragment.unlink()
    fragment.write_text("Apply this.")
    assert standing_version(TENANT, agent, tmp_path) not in (None, skipped)
