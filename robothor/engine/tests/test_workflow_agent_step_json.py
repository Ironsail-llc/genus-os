"""An agent step whose answer is one JSON object exposes its fields to later steps.

Before this, an ``agent`` step only ever set ``output_text``: a later step that
needed one field of a structured answer received the whole string and had to
parse it itself, and a condition could not branch on a field at all.

The rule pinned here:

* the agent's text, with surrounding whitespace removed, is exactly one JSON
  object, or exactly one fenced code block (tagged ``json`` or untagged) that
  holds one -> the parsed object becomes ``steps.<id>.tool_output``;
* anything else (prose, prose around JSON, an array, a scalar, invalid JSON)
  -> ``tool_output`` stays unset, exactly as before, and the step still
  completes;
* ``output_text`` is the agent's text either way;
* the persisted step row stores the object under the same 64 KB cap a tool
  step's output has; above it the row holds the truncation marker while the
  running workflow keeps the whole object.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine.models import AgentConfig, RunStatus, WorkflowRun
from robothor.engine.workflow import STEP_IO_MAX_BYTES, WorkflowEngine, parse_workflow

# ── fake persistence ───────────────────────────────────────────────────


class _FakeCursor:
    def __init__(self, statements: list[tuple[str, tuple]]) -> None:
        self._statements = statements
        self.rowcount = 1

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._statements.append((" ".join(sql.split()), params))

    def fetchone(self):
        return None


class _FakeConn:
    def __init__(self, statements: list[tuple[str, tuple]]) -> None:
        self._statements = statements

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._statements)

    def commit(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@contextmanager
def _capture_sql():
    statements: list[tuple[str, tuple]] = []
    with patch("robothor.db.connection.get_connection", lambda *a, **k: _FakeConn(statements)):
        yield statements


def _stored_tool_output(statements: list[tuple[str, tuple]], step_id: str) -> Any:
    """The ``tool_output`` the terminal UPDATE wrote for ``step_id``."""
    for sql, params in statements:
        if (
            sql.startswith("UPDATE workflow_run_steps")
            and "tool_output" in sql
            and step_id in params
        ):
            set_clause = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
            names = [part.split("=")[0].strip() for part in set_clause.split(",")]
            return params[names.index("tool_output")]
    raise AssertionError(f"no terminal row written for step {step_id!r}")


# ── engine harness ─────────────────────────────────────────────────────


@pytest.fixture
def no_side_effects():
    with (
        patch("robothor.engine.workflow.WorkflowEngine._notify_run_failure"),
        patch("robothor.engine.dedup.try_acquire", new=AsyncMock(return_value=True)),
        patch("robothor.engine.dedup.release", new=AsyncMock()),
        patch(
            "robothor.engine.config.load_agent_config_or_reason",
            return_value=(AgentConfig(id="analyst", name="analyst"), ""),
        ),
        patch("robothor.engine.delivery.deliver", new=AsyncMock()),
    ):
        yield


def _agent_run(output_text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="agent-run-1",
        output_text=output_text,
        status=SimpleNamespace(value="completed"),
        error_message=None,
    )


def _engine(engine_config, data: dict[str, Any], agent_output: str) -> WorkflowEngine:
    runner = MagicMock()
    runner.execute = AsyncMock(return_value=_agent_run(agent_output))
    runner.registry.execute = AsyncMock(return_value={"ok": True})
    engine = WorkflowEngine(engine_config, runner=runner)
    wf = parse_workflow(data)
    engine._workflows[wf.id] = wf
    return engine


def _agent_only() -> dict[str, Any]:
    return {
        "id": "agent-json-flow",
        "steps": [
            {"id": "decide", "type": "agent", "agent_id": "analyst", "message": "decide"},
        ],
    }


async def _run(engine: WorkflowEngine, workflow_id: str = "agent-json-flow") -> WorkflowRun:
    return await engine.execute(workflow_id, trigger_type="manual")


# ── the object is parsed ───────────────────────────────────────────────


class TestObjectIsParsed:
    @pytest.mark.asyncio
    async def test_plain_object_becomes_tool_output(self, engine_config, no_side_effects):
        text = '  {"action": "send", "count": 2}\n'
        engine = _engine(engine_config, _agent_only(), text)
        with _capture_sql():
            run = await _run(engine)

        assert run.status == RunStatus.COMPLETED
        step = run.context["steps"]["decide"]
        assert step["tool_output"] == {"action": "send", "count": 2}
        assert step["output_text"] == text

    @pytest.mark.asyncio
    async def test_json_fenced_block_is_parsed(self, engine_config, no_side_effects):
        text = '```json\n{"action": "wait"}\n```'
        engine = _engine(engine_config, _agent_only(), text)
        with _capture_sql():
            run = await _run(engine)

        assert run.context["steps"]["decide"]["tool_output"] == {"action": "wait"}
        assert run.context["steps"]["decide"]["output_text"] == text

    @pytest.mark.asyncio
    async def test_untagged_fenced_block_is_parsed(self, engine_config, no_side_effects):
        engine = _engine(engine_config, _agent_only(), '\n```\n{"action": "wait"}\n```\n')
        with _capture_sql():
            run = await _run(engine)

        assert run.context["steps"]["decide"]["tool_output"] == {"action": "wait"}

    @pytest.mark.asyncio
    async def test_condition_branches_on_a_parsed_field(self, engine_config, no_side_effects):
        data = {
            "id": "agent-json-branch",
            "steps": [
                {"id": "decide", "type": "agent", "agent_id": "analyst", "message": "decide"},
                {
                    "id": "route",
                    "type": "condition",
                    "input": "{{ steps.decide.tool_output.action }}",
                    "branches": [
                        {"when": "value == 'send'", "goto": "send"},
                        {"otherwise": True, "goto": "skip"},
                    ],
                },
                {"id": "skip", "type": "noop", "next": "end"},
                {"id": "send", "type": "noop"},
                {"id": "end", "type": "noop"},
            ],
        }
        engine = _engine(engine_config, data, '{"action": "send"}')
        with _capture_sql():
            run = await _run(engine, "agent-json-branch")

        assert run.context["steps"]["route"]["condition_branch"] == "send"
        assert "skip" not in run.context["steps"]

    @pytest.mark.asyncio
    async def test_tool_arg_template_reads_a_parsed_field(self, engine_config, no_side_effects):
        data = {
            "id": "agent-json-tool",
            "steps": [
                {"id": "decide", "type": "agent", "agent_id": "analyst", "message": "decide"},
                {
                    "id": "act",
                    "type": "tool",
                    "tool_name": "record_note",
                    "tool_args": {
                        "subject": "{{ steps.decide.tool_output.subject }}",
                        "count": "{{ steps.decide.tool_output.items[1] }}",
                    },
                },
            ],
        }
        engine = _engine(
            engine_config, data, '```json\n{"subject": "Hello Alice", "items": [1, 7]}\n```'
        )
        with _capture_sql():
            run = await _run(engine, "agent-json-tool")

        assert run.status == RunStatus.COMPLETED
        args = engine.runner.registry.execute.call_args.args[1]
        assert args == {"subject": "Hello Alice", "count": "7"}

    @pytest.mark.asyncio
    async def test_parsed_object_is_persisted_on_the_step_row(self, engine_config, no_side_effects):
        engine = _engine(engine_config, _agent_only(), '{"action": "send"}')
        with _capture_sql() as statements:
            await _run(engine)

        assert json.loads(_stored_tool_output(statements, "decide")) == {"action": "send"}


# ── anything else is left alone ────────────────────────────────────────


class TestOtherOutputIsUnchanged:
    @pytest.mark.parametrize(
        "text",
        [
            "Sent the reminder to Alice.",
            '{"action": "send",}',  # invalid JSON
            "[1, 2, 3]",  # an array
            '["a", {"b": 1}]',
            "42",  # a scalar
            '"just a string"',
            "true",
            "null",
            'Here you go: {"action": "send"}',  # prose around an object
            '{"a": 1}\n{"b": 2}',  # two objects
            '```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```',  # two fenced blocks
            '```python\n{"a": 1}\n```',  # a block that is not JSON-tagged
            '```json\n{"a": 1}\n``` and some prose',
            "",
            '{"score": NaN}',  # non-finite constants are not JSON
            '{"score": Infinity}',
            '{"score": -Infinity}',
        ],
    )
    @pytest.mark.asyncio
    async def test_non_object_output_leaves_tool_output_unset(
        self, engine_config, no_side_effects, text
    ):
        engine = _engine(engine_config, _agent_only(), text)
        with _capture_sql() as statements:
            run = await _run(engine)

        assert run.status == RunStatus.COMPLETED
        step = run.context["steps"]["decide"]
        assert step["tool_output"] is None
        assert step["output_text"] == text
        assert _stored_tool_output(statements, "decide") is None

    @pytest.mark.asyncio
    async def test_existing_prose_workflow_templates_output_text_as_before(
        self, engine_config, no_side_effects
    ):
        data = {
            "id": "agent-prose-flow",
            "steps": [
                {"id": "draft", "type": "agent", "agent_id": "analyst", "message": "draft"},
                {
                    "id": "save",
                    "type": "tool",
                    "tool_name": "record_note",
                    "tool_args": {"body": "{{ steps.draft.output_text }}"},
                },
            ],
        }
        engine = _engine(engine_config, data, "Dear Bob, all done.")
        with _capture_sql():
            run = await _run(engine, "agent-prose-flow")

        assert run.status == RunStatus.COMPLETED
        assert engine.runner.registry.execute.call_args.args[1] == {"body": "Dear Bob, all done."}
        assert run.context["steps"]["draft"]["tool_output"] is None


# ── size ───────────────────────────────────────────────────────────────


class TestVeryLargeObject:
    @pytest.mark.asyncio
    async def test_object_over_the_cap_is_whole_in_the_run_and_capped_on_the_row(
        self, engine_config, no_side_effects
    ):
        big = {"summary": "ok", "rows": ["x" * 1000 for _ in range(100)]}
        text = json.dumps(big)
        assert len(text.encode()) > STEP_IO_MAX_BYTES
        engine = _engine(engine_config, _agent_only(), text)
        with _capture_sql() as statements:
            run = await _run(engine)

        assert run.status == RunStatus.COMPLETED
        assert run.context["steps"]["decide"]["tool_output"] == big
        stored = _stored_tool_output(statements, "decide")
        assert len(stored.encode()) <= STEP_IO_MAX_BYTES
        marker = json.loads(stored)
        assert marker["_truncated"] is True
        assert marker["original_bytes"] == len(json.dumps(big).encode())


# ── a parsed answer is data, not a control signal ─────────────────────


class TestParsedAnswerIsNotAControlSignal:
    @pytest.mark.parametrize(
        "text",
        [
            '{"approval_rejected": {"decided_by": "Bob", "note": "no"}}',
            '{"approval_rejected": true}',
        ],
    )
    @pytest.mark.asyncio
    async def test_an_agent_cannot_cancel_the_run_by_naming_a_rejection(
        self, engine_config, no_side_effects, text
    ):
        data = {
            "id": "agent-json-flow",
            "steps": [
                {"id": "decide", "type": "agent", "agent_id": "analyst", "message": "decide"},
                {"id": "after", "type": "noop"},
            ],
        }
        engine = _engine(engine_config, data, text)
        with _capture_sql():
            run = await _run(engine)

        assert run.status == RunStatus.COMPLETED
        assert run.context["steps"]["after"]["status"] == "completed"


# ── the run row stays writable ─────────────────────────────────────────


def _stored_run_context(statements: list[tuple[str, tuple]]) -> str:
    """The ``context`` the run's final UPDATE wrote."""
    for sql, params in statements:
        if sql.startswith("UPDATE workflow_runs") and "context = %s" in sql:
            set_clause = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
            names = [part.split("=")[0].strip() for part in set_clause.split(",")]
            return str(params[names.index("context")])
    raise AssertionError("the run's final row was not written")


class TestRunRowStaysWritable:
    """Postgres JSONB rejects a bare NaN token and a NUL character, and a
    rejected value loses the whole ``workflow_runs`` UPDATE (status and
    resume point included)."""

    @pytest.mark.parametrize("text", ['{"score": NaN}', '{"score": -Infinity}'])
    @pytest.mark.asyncio
    async def test_non_finite_answer_leaves_the_run_context_valid_json(
        self, engine_config, no_side_effects, text
    ):
        engine = _engine(engine_config, _agent_only(), text)
        with _capture_sql() as statements:
            run = await _run(engine)

        assert run.status == RunStatus.COMPLETED
        context = _stored_run_context(statements)
        json.loads(context, parse_constant=lambda name: pytest.fail(f"{name} in context"))

    @pytest.mark.asyncio
    async def test_nul_in_an_answer_is_dropped_before_it_reaches_the_run(
        self, engine_config, no_side_effects
    ):
        engine = _engine(engine_config, _agent_only(), '{"note": "a\\u0000b"}')
        with _capture_sql() as statements:
            run = await _run(engine)

        assert run.context["steps"]["decide"]["tool_output"] == {"note": "ab"}
        # output_text keeps the literal text "\u0000" (a backslash, not a NUL);
        # what must not reach JSONB is a decoded NUL character.
        stored = json.loads(_stored_run_context(statements))
        assert stored["steps"]["decide"]["tool_output"] == {"note": "ab"}
        assert "\x00" not in json.dumps(stored, ensure_ascii=False)
