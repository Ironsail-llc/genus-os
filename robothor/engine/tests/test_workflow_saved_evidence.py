"""Verify stored facts, article choices and observed agent evidence against native records."""

from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from robothor.engine.tools.handlers.memory import _format_results
from robothor.knowledge import team


def _three_tools() -> dict:
    return {
        "id": "example-flow",
        "steps": [{"id": f"s{i}", "type": "tool", "tool_name": "example"} for i in range(1, 4)],
    }


@pytest.mark.integration
def test_resume_checks_the_article_and_active_fact_in_a_shared_result(db_conn, db_cursor):

    from robothor.engine.models import WorkflowRun
    from robothor.engine.workflow import parse_workflow
    from robothor.engine.workflow_resume import saved_memory_current

    tenant = "work-" + uuid4().hex
    article = {"id": str(uuid4()), "version": 1, "title": "Packing", "body": "Use the side door."}
    db_cursor.execute(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,)
    )
    db_cursor.execute(
        "INSERT INTO team_knowledge_items "
        "(tenant_id, id, title, body, version, staff_only, updated_by, source) "
        "VALUES (%s, %s, %s, %s, 1, FALSE, 'editor', 'knowledge_page')",
        (tenant, article["id"], article["title"], article["body"]),
    )
    db_cursor.execute(
        "INSERT INTO memory_facts (tenant_id, fact_text, category, source_type) "
        "VALUES (%s, 'Use the cedar shelf.', 'preference', 'manual') "
        "RETURNING id, fact_text, category, confidence, origin, metadata",
        (tenant,),
    )
    fact = dict(db_cursor.fetchone())
    guidance = {
        "knowledge_id": article["id"],
        "version": 1,
        "source": "team_knowledge",
        "fact_text": "Current staff guidance — Packing (v1)\nUse the side door.",
    }
    output = _format_results([guidance, fact], "default")
    run = WorkflowRun(
        tenant_id=tenant,
        context={"steps": {"s1": {"status": "completed", "tool_output": output}}},
    )
    data = _three_tools()
    data["steps"][0]["tool_name"] = "search_memory"
    workflow = parse_workflow(data)
    with (
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch("robothor.engine.services.get_service", return_value=team.team_knowledge),
    ):
        assert saved_memory_current(run, workflow)
        db_cursor.execute("UPDATE memory_facts SET valid_to = now() WHERE id = %s", (fact["id"],))
        assert not saved_memory_current(run, workflow)
        db_cursor.execute(
            "UPDATE memory_facts SET valid_to = NULL, valid_from = now() + interval '1 day' "
            "WHERE id = %s",
            (fact["id"],),
        )
        assert not saved_memory_current(run, workflow)
        db_cursor.execute("UPDATE memory_facts SET valid_from = now() WHERE id = %s", (fact["id"],))
        assert saved_memory_current(run, workflow)
        db_cursor.execute(
            "UPDATE team_knowledge_items SET version = 2 WHERE tenant_id = %s AND id = %s",
            (tenant, article["id"]),
        )
        assert not saved_memory_current(run, workflow)


@pytest.mark.integration
@pytest.mark.parametrize("sibling_title", ["Tool checklist", "TOOL   checklist"])
def test_resume_holds_a_saved_article_when_a_new_title_match_appears(db_conn, sibling_title):

    from robothor.engine.models import WorkflowRun
    from robothor.engine.tools.handlers.memory import _with_team_guidance
    from robothor.engine.workflow import parse_workflow
    from robothor.engine.workflow_resume import saved_memory_current

    tenant = "work-" + uuid4().hex
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,))

    def teach(title, body):
        return team.team_knowledge(
            tenant_id=tenant,
            actor="editor",
            action="create",
            params={"title": title, "body": body, "staff_only": False, "reason": "Training"},
        )["body"]["item"]

    def search(query):
        return _format_results(
            _with_team_guidance(tenant, {"query": query, "limit": 1}, []), "default"
        )

    data = _three_tools()
    data["steps"][0].update(tool_name="search_memory", tool_args={"query": "Tool checklist"})
    workflow = parse_workflow(data)
    with (
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch("robothor.engine.services.get_service", return_value=team.team_knowledge),
        patch.object(team, "get_connection", return_value=nullcontext(db_conn)),
        patch.object(team, "_embed_text", return_value=None),
    ):
        first = teach("Tool checklist", "Bring a rake to the garden.")
        output = search("Tool checklist")
        assert output["results"][0]["knowledge_id"] == first["id"]
        run = WorkflowRun(
            tenant_id=tenant,
            context={"steps": {"s1": {"status": "completed", "tool_output": output}}},
        )
        assert saved_memory_current(run, workflow)
        teach("Studio checklist", "Check the lamp.")
        assert saved_memory_current(run, workflow)
        sibling = teach(sibling_title, "Bring a wrench to the workshop.")
        bare = search("Tool checklist")["results"]
        if sibling_title == "Tool checklist":
            assert bare == []
        else:
            # This provider's literal title lookup does not normalize spaces.
            assert bare[0]["knowledge_id"] == first["id"]
        topic = "Tool checklist for the garden"
        assert search(topic) == output
        assert not saved_memory_current(run, workflow)

        # Identical stored rows can answer two different questions. Only the
        # literal, unambiguous question still selects the same instructions.
        def eligible(*queries, suspended=False, captured=False):
            definition = _three_tools()
            entries = {}
            for step, question in zip(definition["steps"], queries, strict=False):
                step.update(tool_name="search_memory", tool_args={"query": question})
                entries[step["id"]] = {"status": "completed", "tool_output": output}
            checkpoint = WorkflowRun(
                tenant_id=tenant, context={"steps": entries, "place": "garden"}
            )
            parsed = parse_workflow(definition)
            if suspended:
                checkpoint.context["_resume_step"] = "gate"
            if captured:
                import yaml

                from robothor.engine.workflow import STARTED_WITH_KEY

                parsed.source = yaml.safe_dump(definition)
                checkpoint.context[STARTED_WITH_KEY] = parsed.source
            return saved_memory_current(checkpoint, parsed)

        assert eligible(topic)
        assert eligible(topic, topic)
        assert eligible(topic, suspended=True, captured=True)
        assert not eligible(topic, suspended=True)
        assert not eligible(topic, "Tool checklist")
        assert not eligible("Tool checklist", topic)
        assert not eligible("Tool checklist for the {{ place }}")
        assert not eligible("Tool checklist for the workshop")

        team.team_knowledge(
            tenant_id=tenant,
            actor="editor",
            action="remove",
            params={"id": sibling["id"], "expected_version": 1, "reason": "Retired"},
        )
        assert saved_memory_current(run, workflow)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ordinary_fact_edit_invalidates_completed_agent_evidence(db_conn, db_cursor):
    from robothor.engine.models import WorkflowRun
    from robothor.engine.workflow import parse_workflow
    from robothor.engine.workflow_resume import observed_agent_memory, saved_memory_current
    from robothor.memory import facts

    tenant = "work-" + uuid4().hex
    db_cursor.execute(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,)
    )
    db_cursor.execute(
        "INSERT INTO memory_facts (tenant_id, fact_text, category, source_type) "
        "VALUES (%s, 'Use the cedar shelf.', 'routing', 'manual') "
        "RETURNING id, fact_text, category, confidence, origin, metadata",
        (tenant,),
    )
    fact = dict(db_cursor.fetchone())
    output = _format_results([fact], "default")
    agent_run = SimpleNamespace(
        steps=[
            SimpleNamespace(
                step_type="tool_call",
                tool_name="search_memory",
                tool_input={"query": "Which shelf?"},
                tool_output=output,
            )
        ]
    )
    receipt = observed_agent_memory(agent_run)
    assert receipt is not None and fact["fact_text"] not in json.dumps(receipt)
    data = _three_tools()
    data["steps"][0] = {
        "id": "s1",
        "type": "agent",
        "agent_id": "example-agent",
        "message": "Give a short answer.",
    }
    workflow = parse_workflow(data)
    run = WorkflowRun(
        tenant_id=tenant,
        context={
            "_resume": {"agent_memory": {"s1": receipt}},
            "steps": {"s1": {"status": "completed", "output_text": "Use the cedar shelf."}},
        },
    )
    with (
        patch("robothor.engine.workflow_guidance.saved_guidance_current", return_value=True),
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch.object(facts, "get_connection", return_value=nullcontext(db_conn)),
        patch.object(facts.llm_client, "get_embedding_async", new=AsyncMock(return_value=None)),
    ):
        assert saved_memory_current(run, workflow)
        assert (
            await facts.update_fact(fact["id"], fact_text="Use the maple shelf.", tenant_id=tenant)
        )["ok"]
        assert not saved_memory_current(run, workflow)


@pytest.mark.integration
def test_saved_search_stops_on_a_new_visible_dispute(db_conn, db_cursor):
    """A new conflict can change the meaning without changing the original text."""
    from robothor.engine.models import WorkflowRun
    from robothor.engine.workflow import parse_workflow
    from robothor.engine.workflow_resume import observed_agent_memory, saved_memory_current
    from robothor.memory import conflicts

    tenant = "work-" + uuid4().hex
    db_cursor.execute(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,)
    )

    def store(text):
        db_cursor.execute(
            "INSERT INTO memory_facts (tenant_id, fact_text, category, source_type) "
            "VALUES (%s, %s, 'routing', 'manual') "
            "RETURNING id, fact_text, category, confidence, origin, metadata",
            (tenant, text),
        )
        return dict(db_cursor.fetchone())

    original = store("Use the cedar shelf.")
    output = _format_results([original], "default")
    data = _three_tools()
    data["steps"][0].update(tool_name="search_memory", tool_args={"query": "shelf"})
    direct = parse_workflow(data)
    direct_run = WorkflowRun(
        tenant_id=tenant, context={"steps": {"s1": {"status": "completed", "tool_output": output}}}
    )
    step = SimpleNamespace(
        step_type="tool_call",
        tool_name="search_memory",
        tool_input={"query": "shelf"},
        tool_output=output,
    )
    receipt = observed_agent_memory(SimpleNamespace(steps=[step]))
    assert receipt
    data["steps"][0] = {"id": "s1", "type": "agent", "agent_id": "example", "message": "Read."}
    agent = parse_workflow(data)
    agent_run = WorkflowRun(
        tenant_id=tenant,
        context={
            "_resume": {"agent_memory": {"s1": receipt}},
            "steps": {"s1": {"status": "completed", "output_text": "Read."}},
        },
    )

    def current():
        return saved_memory_current(direct_run, direct), saved_memory_current(agent_run, agent)

    with (
        patch("robothor.engine.workflow_guidance.saved_guidance_current", return_value=True),
        patch("robothor.db.connection.get_connection", return_value=nullcontext(db_conn)),
        patch.object(conflicts, "get_connection", return_value=nullcontext(db_conn)),
    ):
        assert current() == (True, True)
        peer = store("Use the oak shelf.")["id"]
        conflicts._mark_conflicts(peer, [original["id"]], tenant_id=tenant)
        db_cursor.execute(
            "UPDATE memory_facts SET scope_kind='agent', scope_id='agent:other' WHERE id=%s",
            (peer,),
        )
        assert current() == (True, True)
        db_cursor.execute(
            "UPDATE memory_facts SET scope_kind='shared', scope_id=NULL WHERE id=%s", (peer,)
        )
        assert current() == (False, False)
        db_cursor.execute(
            """UPDATE memory_facts SET metadata=metadata || '{"forgotten":true}'::jsonb
               WHERE id=%s""",
            (peer,),
        )
        assert current() == (True, True)
