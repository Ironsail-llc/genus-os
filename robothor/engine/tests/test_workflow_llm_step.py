"""Tests for lightweight workflow `type: llm` and `type: classify` steps."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.config import EngineConfig
from robothor.engine.models import WorkflowStepStatus, WorkflowStepType
from robothor.engine.workflow import WorkflowEngine, parse_workflow


def _fake_llm_resp(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")]
    )


class TestWorkflowLLMStepParsing:
    def test_parse_llm_and_classify_steps_allowed_in_parallel_and_concurrent(self) -> None:
        wf = parse_workflow(
            {
                "id": "triage",
                "name": "Triage",
                "triggers": [{"type": "hook", "stream": "email", "concurrent": True}],
                "steps": [
                    {
                        "id": "fanout",
                        "type": "parallel",
                        "parallel_steps": [
                            {
                                "id": "cls",
                                "type": "classify",
                                "prompt": "Classify: {{ trigger.body }}",
                                "categories": ["billing", "support", "spam"],
                            },
                            {
                                "id": "summ",
                                "type": "llm",
                                "model": "fast",
                                "prompt": "Summarize: {{ trigger.body }}",
                                "max_tokens": 128,
                            },
                        ],
                    }
                ],
            }
        )
        sub = wf.steps[0].parallel_steps
        assert sub[0].type == WorkflowStepType.CLASSIFY
        assert sub[0].categories == ["billing", "support", "spam"]
        assert sub[1].type == WorkflowStepType.LLM
        assert sub[1].model == "fast"
        assert sub[1].max_tokens == 128

    def test_parse_rejects_missing_prompt_or_empty_categories(self) -> None:
        with pytest.raises(ValueError, match="prompt"):
            parse_workflow({"id": "bad1", "steps": [{"id": "s1", "type": "llm"}]})
        with pytest.raises(ValueError, match="categories"):
            parse_workflow(
                {"id": "bad2", "steps": [{"id": "s1", "type": "classify", "prompt": "Hi"}]}
            )


class TestWorkflowLLMStepExecution:
    @pytest.mark.asyncio
    async def test_classify_step_routes_downstream_condition_without_agent_loop(self) -> None:
        wf = parse_workflow(
            {
                "id": "route-msg",
                "name": "Route Message",
                "steps": [
                    {
                        "id": "classify_msg",
                        "type": "classify",
                        "prompt": "Classify this message: {{ trigger.text }}",
                        "categories": ["urgent", "routine"],
                    },
                    {
                        "id": "branch",
                        "type": "condition",
                        "input": "{{ steps.classify_msg.output_text }}",
                        "branches": [
                            {"when": "value == 'urgent'", "goto": "fast_path"},
                            {"otherwise": True, "goto": "normal_path"},
                        ],
                    },
                    {"id": "fast_path", "type": "noop", "next": "done"},
                    {"id": "normal_path", "type": "noop", "next": "done"},
                    {"id": "done", "type": "noop"},
                ],
            }
        )
        engine = WorkflowEngine(config=EngineConfig(), runner=AsyncMock())
        engine._workflows[wf.id] = wf

        mock_pool = AsyncMock(
            return_value=_fake_llm_resp(
                '{"category": "URGENT", "confidence": 0.94, "reasoning": "Production outage"}'
            )
        )
        with (
            patch("robothor.engine.workflow_llm.pooled_acompletion", mock_pool),
            patch(
                "robothor.engine.workflow_llm.resolve_tier_model",
                return_value="vertex_ai/gemini-2.5-flash",
            ),
            patch("robothor.engine.workflow_llm.chain_with_last_resort", side_effect=lambda m: [m]),
            patch.object(engine, "_persist_run_start"),
            patch.object(engine, "_persist_run_end"),
            patch.object(engine, "_persist_step_start"),
            patch.object(engine, "_persist_step"),
        ):
            run = await engine.execute(
                wf.id, trigger_type="manual", initial_context={"trigger": {"text": "Site down!"}}
            )

        # Zero agent invocations!
        engine.runner.execute.assert_not_awaited()
        mock_pool.assert_awaited_once()
        assert run.context["steps"]["classify_msg"]["output_text"] == "urgent"
        assert run.context["steps"]["classify_msg"]["tool_output"]["category"] == "urgent"
        assert run.context["steps"]["branch"]["condition_branch"] == "fast_path"
        assert "fast_path" in run.context["steps"]
        assert "normal_path" not in run.context["steps"]

    @pytest.mark.asyncio
    async def test_llm_step_parses_structured_json_into_tool_output(self) -> None:
        wf = parse_workflow(
            {
                "id": "extract-info",
                "name": "Extract Info",
                "steps": [
                    {
                        "id": "extract",
                        "type": "llm",
                        "prompt": "Extract name from: {{ trigger.text }}",
                        "output_schema": {
                            "type": "object",
                            "properties": {"name": {"type": "string"}},
                            "required": ["name"],
                        },
                    }
                ],
            }
        )
        engine = WorkflowEngine(config=EngineConfig(), runner=AsyncMock())
        engine._workflows[wf.id] = wf

        mock_pool = AsyncMock(return_value=_fake_llm_resp('{"name": "Alice"}'))
        with (
            patch("robothor.engine.workflow_llm.pooled_acompletion", mock_pool),
            patch(
                "robothor.engine.workflow_llm.resolve_tier_model",
                return_value="vertex_ai/gemini-2.5-flash",
            ),
            patch("robothor.engine.workflow_llm.chain_with_last_resort", side_effect=lambda m: [m]),
            patch.object(engine, "_persist_run_start"),
            patch.object(engine, "_persist_run_end"),
            patch.object(engine, "_persist_step_start"),
            patch.object(engine, "_persist_step"),
        ):
            run = await engine.execute(
                wf.id, trigger_type="manual", initial_context={"trigger": {"text": "Hi Alice"}}
            )

        assert run.context["steps"]["extract"]["status"] == WorkflowStepStatus.COMPLETED.value
        assert run.context["steps"]["extract"]["tool_output"] == {"name": "Alice"}
