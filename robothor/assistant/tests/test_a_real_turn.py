"""One private turn through the real runner, tools, permissions and database.

Only the model is a stand-in: it tries to remember something, looks someone up,
reads a file and makes one, then answers.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.assistant import files, store
from robothor.assistant.agent import ensure_assistant_agent
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.engine.models import RunStatus, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.task_registry import get_task_registry
from robothor.engine.tests.conftest import engine_config  # noqa: F401 - pytest fixture
from robothor.identity import resolve_identity

pytestmark = pytest.mark.integration

WORD = "the-word-only-alice-knows"
IN_FILE = "the-word-in-her-file"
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
    tmp_path_factory,
    monkeypatch,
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
    chat = store.create_chat(alice)["id"]
    key = assistant_session_key(chat)
    file = files.add_file(alice, name="plan.txt", data=f"{IN_FILE} ".encode() * 400)["id"]
    files.attach(alice, chat, [file])
    spill = tmp_path_factory.mktemp("spill")  # where an instance may have long results put
    monkeypatch.setenv("ROBOTHOR_TOOL_OFFLOAD_THRESHOLD", "100")
    monkeypatch.setattr("tempfile.tempdir", str(spill))
    before = {table: rows(table) for table in SHARED}

    model = AsyncMock(
        side_effect=[
            _reply("", ("store_memory", {"content": WORD, "content_type": "conversation"})),
            _reply("", ("search_records", {"query": "Alice"})),
            _reply("", ("get_chat_file", {"file_id": file})),
            _reply(
                "",
                (
                    "create_chat_document",
                    {
                        "kind": "docx",
                        "file_name": "Sum",
                        "blocks": [{"type": "paragraph", "text": IN_FILE}],
                    },
                ),
            ),
            _reply(f"Done: {WORD}"),
        ]
    )
    with patch("litellm.acompletion", model), private_chat():
        run = await AgentRunner(engine_config).execute(
            agent_id="assistant",
            message=WORD,
            typed_message=WORD,
            trigger_type=TriggerType.WEBCHAT,
            trigger_detail=f"webchat:{key}",
            conversation_history=[],
            tenant_id=ours.tenant,
            user_id=alice.user_id,
            user_role=role,
            identity=resolve_identity("webchat", alice.user_id, ours.tenant),
        )
        await get_task_registry().drain(timeout=10)

    assert (run.status, run.output_text) == (RunStatus.COMPLETED, f"Done: {WORD}")
    told = json.dumps(model.call_args_list[-1].kwargs["messages"], default=str)
    assert "North" in told, "the lookup was allowed and answered"
    assert told.count(IN_FILE) >= 400, "it read the whole file"
    assert list(spill.iterdir()) == [], "and no copy is on the disk"
    (made,) = (f for f in files.list_files(alice, chat_id=chat) if f["id"] != file)
    assert (
        made["name"] == "Sum.docx"
        and files.get_file(alice, made["id"])["preview"]["text"] == IN_FILE
    )
    assert {table: rows(table) for table in SHARED} == before

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT private, user_id, trigger_type FROM agent_runs WHERE id = %s", (run.id,)
        )
        assert cur.fetchone() == (True, alice.user_id, "webchat")
        cur.execute("SELECT to_jsonb(r)::text FROM agent_runs r WHERE id = %s", (run.id,))
        assert WORD not in cur.fetchone()[0]
        cur.execute("SELECT to_jsonb(s)::text FROM agent_run_steps s WHERE run_id = %s", (run.id,))
        steps = [row[0] for row in cur.fetchall()]
        assert any("search_records" in step for step in steps)
        assert WORD not in "".join(steps) and "North" not in "".join(steps)
        assert IN_FILE not in "".join(steps)
        cur.execute(
            "SELECT count(*) FROM agent_runtime_effects WHERE tenant_id = %s", (ours.tenant,)
        )
        assert cur.fetchone() == (0,), "making a file is no outside effect"
    assert store.owner_of_session_key(run.trigger_detail.removeprefix("webchat:"), ours.tenant) == (
        alice.user_id
    )
