"""One private turn through the real runner, tools, permissions and database.

Only the model is a stand-in: it tries to remember something, looks someone up,
then answers.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.assistant import store
from robothor.assistant.agent import ensure_assistant_agent
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.engine.models import RunStatus, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.task_registry import get_task_registry
from robothor.engine.tests.conftest import engine_config  # noqa: F401 - pytest fixture
from robothor.identity import resolve_identity

pytestmark = pytest.mark.integration

SECRET = "the-word-only-alice-knows"
#: Where a finished turn of any other chat may leave something behind.
SHARED = (
    "agent_memory_blocks",
    "crm_tasks",
    "memory_episodes",
    "memory_facts",
    "memory_segments",
    "memory_write_jobs",
    "timeline_activity",
)


def _reply(text: str = "", *calls: tuple[str, dict]) -> MagicMock:
    made = [
        SimpleNamespace(
            id=f"call-{i}",
            type="function",
            function=SimpleNamespace(name=name, arguments=json.dumps(args)),
        )
        for i, (name, args) in enumerate(calls)
    ]
    reply = MagicMock(model="openrouter/test/model")
    reply.choices = [MagicMock(finish_reason="tool_calls" if made else "stop", message=MagicMock())]
    reply.choices[0].message.content = text
    reply.choices[0].message.tool_calls = made or None
    reply.choices[0].message.reasoning_content = None
    # Plain numbers: a mock in a count is a step the database refuses to store.
    reply.usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return reply


@pytest.mark.parametrize("role", ["member", "owner"])
async def test_it_answers_and_leaves_no_words_behind(
    ours,
    db_conn,
    engine_config,  # noqa: F811
    role,  # noqa: F811
) -> None:
    def rows(table: str) -> int:
        with db_conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {table}")
            return int(cur.fetchone()[0])

    engine_config = replace(engine_config, tenant_id=ours.tenant)  # noqa: F811
    (engine_config.manifest_dir / "_defaults.yaml").write_text(
        "model:\n  primary: openrouter/test/model\n"
    )
    assert ensure_assistant_agent(engine_config.workspace, engine_config.manifest_dir)
    alice = ours.actor(role)
    key = assistant_session_key(store.create_chat(alice)["id"])
    before = {table: rows(table) for table in SHARED}

    model = AsyncMock(
        side_effect=[
            _reply("", ("store_memory", {"content": SECRET, "content_type": "conversation"})),
            _reply("", ("search_records", {"query": "Alice"})),
            _reply(f"Done: {SECRET}"),
        ]
    )
    with patch("litellm.acompletion", model), private_chat():
        run = await AgentRunner(engine_config).execute(
            agent_id="assistant",
            message=SECRET,
            typed_message=SECRET,
            trigger_type=TriggerType.WEBCHAT,
            trigger_detail=f"webchat:{key}",
            conversation_history=[],
            tenant_id=ours.tenant,
            user_id=alice.user_id,
            user_role=role,
            identity=resolve_identity("webchat", alice.user_id, ours.tenant),
        )
        await get_task_registry().drain(timeout=10)

    assert (run.status, run.output_text) == (RunStatus.COMPLETED, f"Done: {SECRET}")
    told = json.dumps(model.call_args_list[-1].kwargs["messages"], default=str)
    assert "North" in told, "the lookup was allowed and answered"
    assert {table: rows(table) for table in SHARED} == before

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT private, user_id, trigger_type FROM agent_runs WHERE id = %s", (run.id,)
        )
        assert cur.fetchone() == (True, alice.user_id, "webchat")
        cur.execute("SELECT to_jsonb(r)::text FROM agent_runs r WHERE id = %s", (run.id,))
        assert SECRET not in cur.fetchone()[0]
        cur.execute("SELECT to_jsonb(s)::text FROM agent_run_steps s WHERE run_id = %s", (run.id,))
        steps = [row[0] for row in cur.fetchall()]
        assert any("search_records" in step for step in steps)
        assert SECRET not in "".join(steps) and "North" not in "".join(steps)
    assert store.owner_of_session_key(run.trigger_detail.removeprefix("webchat:"), ours.tenant) == (
        alice.user_id
    )
