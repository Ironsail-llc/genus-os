"""A private turn, and one that fails every way it can, then a search of every
table and every log record for a word that was in them."""

from __future__ import annotations

import logging
import random
import traceback
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from robothor.assistant import store
from robothor.assistant.agent import ensure_assistant_agent
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.assistant.tests.test_a_real_turn import _reply
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.task_registry import get_task_registry
from robothor.engine.tests.conftest import engine_config  # noqa: F401 - pytest fixture
from robothor.identity import resolve_identity

pytestmark = pytest.mark.integration

#: A new one each time: the audit trail is written outside the test's transaction.
WORD = "zanzibar" + "".join(random.choices("bcdfghjklm", k=8))
#: The chat itself, which is where the words belong.
THE_CHAT = {"assistant_chats", "chat_messages"}


class ProviderError(Exception):
    """A provider that quotes the request it refused."""

    def __init__(self, status: int) -> None:
        super().__init__(f"cannot answer: {WORD}")
        self.status_code = status


def _tables_with_the_word(db_conn: Any) -> set[str]:
    found = set()
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT format('%I.%I', schemaname, tablename), tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
        )
        for name, table in cur.fetchall():
            cur.execute(
                f"SELECT EXISTS (SELECT 1 FROM {name} t WHERE t::text ILIKE %s)", (f"%{WORD}%",)
            )
            if cur.fetchone()[0]:
                found.add(table)
    return found - THE_CHAT


def _logged_with_the_word(records: list[logging.LogRecord]) -> list[str]:
    out = []
    for record in records:
        text = record.getMessage() + (record.exc_text or "")
        if record.exc_info:
            text += "".join(traceback.format_exception(*record.exc_info))
        if WORD in text.lower():
            out.append(f"{record.name}:{record.lineno} {text[:200]}")
    return out


@pytest.fixture
def logged(monkeypatch) -> list[logging.LogRecord]:
    """Every record of every logger, one that keeps its lines to itself included."""
    records: list[logging.LogRecord] = []
    handle = logging.Logger.handle

    def seen(self: logging.Logger, record: logging.LogRecord) -> None:
        records.append(record)
        handle(self, record)

    monkeypatch.setattr(logging.Logger, "handle", seen)
    monkeypatch.setattr(logging.getLogger(), "level", logging.DEBUG)
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if name.startswith("robothor") and isinstance(logger, logging.Logger):
            monkeypatch.setattr(logger, "level", logging.NOTSET)
            logger.manager._clear_cache()
    return records


@pytest.fixture
def turn(ours, db_conn, engine_config, monkeypatch, logged):  # noqa: F811
    """One turn about the word, by a member, with every alert let through."""
    config = replace(engine_config, tenant_id=ours.tenant)
    (config.manifest_dir / "_defaults.yaml").write_text(
        "model:\n  primary: openrouter/test/model\n  fallbacks: [openrouter/test/second]\n"
        "auto_task: true\n"
    )
    assert ensure_assistant_agent(config.workspace, config.manifest_dir)
    alice = ours.actor("member")
    key = assistant_session_key(store.create_chat(alice)["id"])
    paged: list[str] = []
    monkeypatch.setattr("robothor.engine.model_breaker._in_pytest", lambda: False)
    monkeypatch.setattr("robothor.engine.model_breaker._should_alert", lambda *a: True)
    monkeypatch.setattr("robothor.engine.model_breaker._mark_alerted", lambda *a: None)
    monkeypatch.setattr(
        "robothor.engine.feature_flags._post_telegram", lambda text, *a, **k: paged.append(text)
    )
    monkeypatch.setattr(
        "robothor.crm.dal.send_notification", lambda *a, **k: paged.append(f"{a} {k}") or "1"
    )
    monkeypatch.setattr("robothor.engine.model_breaker._BREAKER._models", {})
    monkeypatch.setattr("robothor.engine.llm_client._retry_delay", lambda *a, **k: 0)
    monkeypatch.setattr("robothor.engine.llm_client.STREAM_RETRY_DELAY_SECONDS", 0)

    async def run(model: AsyncMock, *, history: Any = (), streamed: bool = True) -> AgentRun:
        async def on_content(_text: str) -> None: ...

        # Streaming and not: the two paths tell of a failure separately.
        extra = {"on_content": on_content} if streamed else {}
        with patch("litellm.acompletion", model), private_chat():
            done = await AgentRunner(config).execute(
                agent_id="assistant",
                message=f"What is {WORD}?\n[REMEMBER] {WORD}",
                typed_message=f"What is {WORD}?",
                trigger_type=TriggerType.WEBCHAT,
                trigger_detail=f"webchat:{key}",
                conversation_history=list(history),
                tenant_id=ours.tenant,
                user_id=alice.user_id,
                user_role="member",
                identity=resolve_identity("webchat", alice.user_id, ours.tenant),
                **extra,
            )
            await get_task_registry().drain(timeout=10)
        return done

    run.paged = paged
    yield run
    assert [line for line in paged if WORD in line] == []
    assert _logged_with_the_word(logged) == []
    assert _tables_with_the_word(db_conn) == set()


async def test_a_turn_whose_tools_fail(turn, monkeypatch) -> None:
    from robothor.engine.tools.dispatch import _get_handlers

    async def broken(args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
        raise RuntimeError(f"no such thing: {args}")

    async def refused(args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
        return {"error": f"nothing found for {args}"}

    monkeypatch.setitem(_get_handlers(), "search_records", broken)
    monkeypatch.setitem(_get_handlers(), "list_tasks", refused)
    model = AsyncMock(
        side_effect=[
            _reply("", ("search_records", {"query": WORD})),
            _reply("", ("list_tasks", {"status": WORD}), ("store_memory", {"content": WORD})),
            _reply(f"It is {WORD}."),
            *[_reply(f"It is {WORD}.")] * 5,
        ]
    )
    run = await turn(model, streamed=False)
    assert run.status == RunStatus.COMPLETED and WORD in run.output_text


async def test_a_long_chat_that_is_shortened(turn) -> None:
    """Past the compression threshold, which looks for lines to remember."""
    long = [
        {"role": role, "content": f"[REMEMBER] {WORD}\n" + "and so on " * 8000}
        for role in ("user", "assistant") * 6
    ]
    run = await turn(AsyncMock(return_value=_reply(f"It is {WORD}.")), history=long, streamed=False)
    assert run.status == RunStatus.COMPLETED


@pytest.mark.parametrize("streamed", [True, False])
@pytest.mark.parametrize("status", [400, 403, 429, 503])
async def test_a_provider_that_quotes_the_question(turn, status, streamed) -> None:
    run = await turn(AsyncMock(side_effect=ProviderError(status)), streamed=streamed)
    assert run.status != RunStatus.COMPLETED


async def test_a_model_that_keeps_failing_is_reported_without_the_question(turn) -> None:
    """Three in a row open its circuit, which is logged and put in the alert digest."""
    for _ in range(3):
        await turn(AsyncMock(side_effect=ProviderError(503)), streamed=False)
    assert any("circuit open" in page for page in turn.paged)


async def test_every_model_failing_is_still_paged(turn) -> None:
    await turn(AsyncMock(side_effect=ProviderError(503)))
    assert any("All LLM models unavailable" in page for page in turn.paged)
    assert any("ProviderError" in page and "503" in page for page in turn.paged)


def test_an_ordinary_chats_errors_are_logged_in_full(caplog) -> None:
    from robothor.sanitize import sanitize_log

    log = logging.getLogger("robothor.example")
    log.warning("failed: %s", ProviderError(503))
    log.warning("failed: %s", sanitize_log(ProviderError(503)))
    assert caplog.text.count("cannot answer") == 2
    with private_chat():
        log.warning("failed again: %s", ProviderError(503))
        log.warning("failed again: %s", sanitize_log(ProviderError(503)))
        try:
            raise ProviderError(500)
        except ProviderError:
            log.exception("and again")
    assert caplog.text.count("cannot answer") == 2
    assert "failed again: ProviderError (status 503)" in caplog.text
    assert "and again: ProviderError (status 500)" in caplog.text
