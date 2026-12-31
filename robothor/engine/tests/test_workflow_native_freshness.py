"""A saved ordinary memory result remains usable when its source is unchanged."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import psycopg2
import pytest

from robothor.engine.models import RunStep, StepType, WorkflowRun
from robothor.engine.tools.handlers.memory import _format_results
from robothor.engine.workflow import parse_workflow
from robothor.engine.workflow_resume import observed_agent_memory, saved_memory_current
from robothor.memory import facts
from robothor.memory.tests import test_write_path_integration as wp

database = wp.database


@pytest.fixture
def db_conn(database):
    conn = psycopg2.connect(database)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def db_cursor(db_conn):
    cur = db_conn.cursor()
    try:
        yield cur
    finally:
        cur.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_native_fact_output_survives_label_and_feedback_drift(db_conn, db_cursor):
    tenant = "native-" + uuid4().hex
    db_cursor.execute("INSERT INTO crm_tenants(id, display_name) VALUES (%s, 'Example')", (tenant,))
    with (
        patch.object(facts, "get_connection", return_value=nullcontext(db_conn)),
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch("robothor.engine.workflow_guidance.saved_guidance_current", return_value=True),
        patch.object(facts, "_embed_query", new=AsyncMock(return_value=[0.01] * 1024)),
    ):
        fid = await facts.store_fact(
            {"fact_text": "Use the cedar shelf.", "category": "routing", "confidence": 0.8},
            source_content="Use the cedar shelf.",
            source_type="manual",
            tenant_id=tenant,
            embedding=[0.01] * 1024,
        )
        rows = await facts.search_facts(
            "cedar shelf",
            tenant_id=tenant,
            limit=5,
            use_reranker=False,
            expand_entities=False,
            include_graph=False,
            include_segments=False,
            include_insights=False,
            include_episodes=False,
            include_chat_turns=False,
        )
        assert rows and rows[0]["id"] == fid
        assert "origin" not in rows[0]  # This is the native non-graph reader shape.
        output = _format_results([rows[0]], "default")
        assert "origin" not in output["results"][0]

        direct = parse_workflow(
            {
                "id": "native-direct",
                "steps": [
                    {
                        "id": "read",
                        "type": "tool",
                        "tool_name": "search_memory",
                        "tool_args": {"query": "cedar shelf"},
                    },
                    {"id": "after", "type": "transform", "expression": "continued"},
                ],
            }
        )
        direct_run = WorkflowRun(
            tenant_id=tenant,
            context={"steps": {"read": {"status": "completed", "tool_output": output}}},
        )
        step = RunStep(
            step_type=StepType.TOOL_CALL,
            tool_name="search_memory",
            tool_input={"query": "cedar shelf"},
            tool_output=output,
        )
        receipt = observed_agent_memory(SimpleNamespace(steps=[step]))
        assert receipt and receipt[0]["id"] == fid
        agent = parse_workflow(
            {
                "id": "native-agent",
                "steps": [
                    {
                        "id": "observe",
                        "type": "agent",
                        "agent_id": "example",
                        "message": "Read a note.",
                    },
                    {"id": "after", "type": "transform", "expression": "continued"},
                ],
            }
        )
        agent_run = WorkflowRun(
            tenant_id=tenant,
            context={
                "_resume": {"agent_memory": {"observe": receipt}},
                "steps": {
                    "observe": {"status": "completed", "output_text": "Use the cedar shelf."}
                },
            },
        )
        assert saved_memory_current(direct_run, direct)
        assert saved_memory_current(agent_run, agent)
        expanded = _format_results([{**rows[0], "source": "entity_expansion"}], "default")
        assert expanded["results"][0]["source"] == "entity_expansion"
        expanded_direct = WorkflowRun(
            tenant_id=tenant,
            context={"steps": {"read": {"status": "completed", "tool_output": expanded}}},
        )
        expanded_receipt = observed_agent_memory(
            SimpleNamespace(
                steps=[
                    RunStep(
                        step_type=StepType.TOOL_CALL,
                        tool_name="search_memory",
                        tool_input={"query": "cedar shelf"},
                        tool_output=expanded,
                    )
                ]
            )
        )
        assert expanded_receipt and expanded_receipt[0]["source"] == "entity_expansion"
        agent_run.context["_resume"]["agent_memory"]["observe"] = expanded_receipt
        assert (
            saved_memory_current(expanded_direct, direct),
            saved_memory_current(agent_run, agent),
        ) == (True, True)
        agent_run.context["_resume"]["agent_memory"]["observe"] = receipt
        from robothor.memory.recall import truncate_row

        shortened = _format_results([truncate_row(rows[0], 16)], "default")
        assert shortened["results"][0]["fact"] != output["results"][0]["fact"]
        truncated = WorkflowRun(
            tenant_id=tenant,
            context={"steps": {"read": {"status": "completed", "tool_output": shortened}}},
        )
        assert not saved_memory_current(truncated, direct)
        shortened_receipt = observed_agent_memory(
            SimpleNamespace(
                steps=[
                    RunStep(
                        step_type=StepType.TOOL_CALL,
                        tool_name="search_memory",
                        tool_input={"query": "cedar shelf"},
                        tool_output=shortened,
                    )
                ]
            )
        )
        assert shortened_receipt
        agent_run.context["_resume"]["agent_memory"]["observe"] = shortened_receipt
        assert not saved_memory_current(agent_run, agent)
        agent_run.context["_resume"]["agent_memory"]["observe"] = receipt
        db_cursor.execute("UPDATE memory_facts SET confidence = 0.6 WHERE id = %s", (fid,))
        assert saved_memory_current(direct_run, direct)
        assert saved_memory_current(agent_run, agent)
        assert saved_memory_current(expanded_direct, direct)
        agent_run.context["_resume"]["agent_memory"]["observe"] = expanded_receipt
        assert saved_memory_current(agent_run, agent)
        agent_run.context["_resume"]["agent_memory"]["observe"] = receipt
        db_cursor.execute(
            "UPDATE memory_facts SET fact_text = 'Use the oak shelf.' WHERE id = %s", (fid,)
        )
        assert not saved_memory_current(direct_run, direct)
        assert not saved_memory_current(agent_run, agent)
        assert not saved_memory_current(expanded_direct, direct)
        agent_run.context["_resume"]["agent_memory"]["observe"] = expanded_receipt
        assert not saved_memory_current(agent_run, agent)
        agent_run.context["_resume"]["agent_memory"]["observe"] = receipt
        db_cursor.execute("UPDATE memory_facts SET is_active = FALSE WHERE id = %s", (fid,))
        assert not saved_memory_current(direct_run, direct)
        assert not saved_memory_current(agent_run, agent)


def test_completed_spawned_agent_without_child_evidence_is_unverifiable():
    assert (
        observed_agent_memory(
            SimpleNamespace(
                steps=[
                    RunStep(
                        step_type=StepType.SPAWN_AGENT,
                        tool_name="spawn_agent",
                        tool_input={"agent_id": "child"},
                        tool_output={"answer": "Use the cedar shelf."},
                    )
                ]
            )
        )
        is None
    )
    assert (
        observed_agent_memory(
            SimpleNamespace(
                steps=[
                    RunStep(
                        step_type=StepType.TOOL_CALL,
                        tool_name="spawn_agent",
                        tool_input={"agent_id": "child"},
                        tool_output={"answer": "Use the cedar shelf."},
                    )
                ]
            )
        )
        is None
    )


@pytest.mark.integration
def test_related_article_agent_receipt_and_old_receipt_hold(db_conn, db_cursor):
    from robothor.knowledge import team

    tenant = "native-" + uuid4().hex
    article = {
        "id": str(uuid4()),
        "version": 1,
        "title": "Garden packing",
        "body": "Place the rake beside the shed.",
    }
    db_cursor.execute("INSERT INTO crm_tenants(id, display_name) VALUES (%s, 'Example')", (tenant,))
    db_cursor.execute(
        "INSERT INTO team_knowledge_items "
        "(tenant_id,id,title,body,version,staff_only,updated_by,source) "
        "VALUES (%s,%s,%s,%s,1,FALSE,'editor','knowledge_page')",
        (tenant, article["id"], article["title"], article["body"]),
    )
    output = _format_results(
        [
            {
                "source": "team_knowledge",
                "knowledge_id": article["id"],
                "version": 1,
                "fact_text": team.format_search_result(article, related=True),
                "confidence": 0,
            }
        ],
        "default",
    )
    receipt = observed_agent_memory(
        SimpleNamespace(
            steps=[
                RunStep(
                    step_type=StepType.TOOL_CALL,
                    tool_name="search_memory",
                    tool_input={"query": "garden packing"},
                    tool_output=output,
                )
            ]
        )
    )
    assert receipt
    workflow = parse_workflow(
        {
            "id": "article-agent",
            "steps": [
                {
                    "id": "observe",
                    "type": "agent",
                    "agent_id": "example",
                    "message": "Read a note.",
                },
                {"id": "after", "type": "transform", "expression": "continued"},
            ],
        }
    )
    run = WorkflowRun(
        tenant_id=tenant,
        context={
            "_resume": {"agent_memory": {"observe": receipt}},
            "steps": {"observe": {"status": "completed", "output_text": "Beside the shed."}},
        },
    )
    direct = parse_workflow(
        {
            "id": "article-direct",
            "steps": [
                {
                    "id": "read",
                    "type": "tool",
                    "tool_name": "search_memory",
                    "tool_args": {"source": "team_knowledge", "query": "garden packing"},
                },
                {"id": "after", "type": "transform", "expression": "continued"},
            ],
        }
    )
    direct_run = WorkflowRun(
        tenant_id=tenant,
        context={"steps": {"read": {"status": "completed", "tool_output": output}}},
    )
    with (
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch("robothor.engine.workflow_guidance.saved_guidance_current", return_value=True),
        patch("robothor.engine.services.get_service", return_value=team.team_knowledge),
    ):
        assert saved_memory_current(run, workflow)
        assert saved_memory_current(direct_run, direct)
        older = dict(receipt[0])
        older.pop("digest_version", None)
        run.context["_resume"]["agent_memory"]["observe"] = [older]
        assert not saved_memory_current(run, workflow)
        run.context["_resume"]["agent_memory"]["observe"] = receipt
        db_cursor.execute(
            "UPDATE team_knowledge_items SET body = 'Place the rake in the garage.', version = 2 "
            "WHERE tenant_id = %s AND id = %s",
            (tenant, article["id"]),
        )
        assert not saved_memory_current(run, workflow)
        assert not saved_memory_current(direct_run, direct)


def test_unsupported_segment_source_stays_held():
    output = {"results": [{"source": "segment", "id": 1, "fact": "Earlier conversation."}]}
    workflow = parse_workflow(
        {
            "id": "segment-hold",
            "steps": [
                {
                    "id": "read",
                    "type": "tool",
                    "tool_name": "search_memory",
                    "tool_args": {"query": "earlier conversation"},
                },
            ],
        }
    )
    run = WorkflowRun(
        tenant_id="fictional",
        context={"steps": {"read": {"status": "completed", "tool_output": output}}},
    )
    with patch("robothor.engine.workflow_guidance.saved_guidance_current", return_value=True):
        assert not saved_memory_current(run, workflow)


@pytest.mark.parametrize("tool", ["spawn_agent", "spawn_agents"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_child_answers_cannot_stand_in_for_the_childs_memory_receipts(tool, wrapped):
    name, args = tool, {"agent_id": "example"}
    if wrapped:
        name, args = "tool_call", {"name": tool, "arguments": args}
    output = {"answer": "Use the cedar shelf."}
    step = RunStep(
        step_type=StepType.TOOL_CALL, tool_name=name, tool_input=args, tool_output=output
    )
    assert observed_agent_memory(SimpleNamespace(steps=[step])) is None
    workflow = parse_workflow(
        {
            "id": "child-answer",
            "steps": [
                {"id": "ask", "type": "tool", "tool_name": name, "tool_args": args},
                {"id": "after", "type": "transform", "expression": "continued"},
            ],
        }
    )
    run = WorkflowRun(
        tenant_id="sample",
        context={"steps": {"ask": {"status": "completed", "tool_output": output}}},
    )
    assert not saved_memory_current(run, workflow)
