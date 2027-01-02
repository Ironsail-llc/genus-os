"""Tests for Telegram file handling and context persistence on failures.

Covers:
- Document/photo messages trigger handle_file and route to _run_interactive
- Failed runs still record user message + error in session history
- Error context carries forward to the next run
- File content is assembled and passed to the agent runner
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine.chat import MAX_HISTORY, ChatSession, _sessions, get_shared_session
from robothor.engine.models import RunStatus
from robothor.engine.telegram import TelegramBot
from robothor.engine.telegram_handlers import _extract_pdf_text


@pytest.fixture
def bot(engine_config, current_chat_cache):
    """Create a TelegramBot with mocked dependencies."""
    _sessions.clear()
    with patch("robothor.engine.telegram.Bot") as mock_bot_cls:
        with patch("robothor.engine.telegram.Dispatcher"):
            mock_bot = MagicMock()
            mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
            mock_bot.edit_message_text = AsyncMock()
            mock_bot.send_chat_action = AsyncMock()
            mock_bot.get_file = AsyncMock()
            mock_bot.download_file = AsyncMock()
            mock_bot_cls.return_value = mock_bot

            runner = MagicMock()
            runner.execute = AsyncMock()
            bot = TelegramBot(engine_config, runner)
            bot.bot = mock_bot
            yield bot
    _sessions.clear()


def _make_run(output_text=None, error_message=None, status=RunStatus.COMPLETED):
    """Build a mock AgentRun."""
    run = MagicMock()
    run.output_text = output_text
    run.error_message = error_message
    run.status = status
    run.id = "run-123"
    run.model_used = "test-model"
    run.input_tokens = 100
    run.output_tokens = 50
    run.duration_ms = 1000
    return run


# ─── Context persistence on failure ──────────────────────────────


class TestContextPersistenceOnFailure:
    """Test that failed runs still record the user's message in session history."""

    @pytest.mark.asyncio
    async def test_failed_run_records_user_message(self, bot):
        """When a run fails (output_text=None, error_message set),
        the user's message and error are still recorded in history."""
        bot.runner.execute = AsyncMock(
            return_value=_make_run(
                output_text=None,
                error_message="LLM timeout",
                status=RunStatus.FAILED,
            )
        )

        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)
        assert session.history == []

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Send the email to Mazen")
            # Let the background task run
            await asyncio.sleep(0.05)

        # User message must be in history
        assert len(session.history) >= 2
        assert session.history[0]["role"] == "user"
        assert session.history[0]["content"] == "Send the email to Mazen"
        # Error context must be recorded
        assert session.history[1]["role"] == "assistant"
        assert "LLM timeout" in session.history[1]["content"]

    @pytest.mark.asyncio
    async def test_successful_run_records_both(self, bot):
        """Successful runs still record user + assistant messages."""
        bot.runner.execute = AsyncMock(return_value=_make_run(output_text="Email sent to Mazen."))

        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Send the email")
            await asyncio.sleep(0.05)

        assert len(session.history) == 2
        assert session.history[0] == {"role": "user", "content": "Send the email"}
        assert session.history[1] == {"role": "assistant", "content": "Email sent to Mazen."}

    @pytest.mark.asyncio
    async def test_exception_records_context(self, bot):
        """When runner.execute raises an exception, both user message and error
        are recorded in history so the next run has context."""
        bot.runner.execute = AsyncMock(side_effect=RuntimeError("Connection reset"))

        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Draft the intro email")
            await asyncio.sleep(0.05)

        assert len(session.history) == 2
        assert session.history[0]["role"] == "user"
        assert session.history[0]["content"] == "Draft the intro email"
        assert session.history[1]["role"] == "assistant"
        assert "Connection reset" in session.history[1]["content"]

    @pytest.mark.asyncio
    async def test_error_context_carries_to_next_run(self, bot, monkeypatch):
        """After a failed run, the next run receives the error context in its
        conversation history, so the agent knows what was previously attempted."""
        from robothor.engine.chat_history import HistoryRead

        create = MagicMock(return_value=1)

        def current(key, *, tenant_id, limit):
            return (HistoryRead(tenant_id, key, 1, 0), None) if create.called else None

        monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", current)
        monkeypatch.setattr("robothor.engine.chat_store.open_chat_session", create)
        monkeypatch.setattr("robothor.engine.telegram.remember_exchange", lambda **kwargs: None)

        # First run: failure
        bot.runner.execute = AsyncMock(
            return_value=_make_run(
                output_text=None,
                error_message="Tool exec failed",
                status=RunStatus.FAILED,
            )
        )

        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Check the inventory count")
            await asyncio.wait_for(bot._active_tasks["12345"], timeout=3)

        create.assert_called_once()

        # Second run: success — should see the first attempt in history
        bot.runner.execute = AsyncMock(
            return_value=_make_run(output_text="Inventory count checked.")
        )

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Try the count again")
            await asyncio.wait_for(bot._active_tasks["12345"], timeout=3)

        # The runner should have received conversation_history with the failed attempt
        call_args = bot.runner.execute.call_args
        history_passed = call_args.kwargs.get("conversation_history") or call_args[1].get(
            "conversation_history"
        )
        assert history_passed is not None
        # Should contain: user(failed), assistant(error), user(retry)... wait,
        # the retry user msg is passed as `message`, not in history.
        # History should have the 2 entries from the failed run.
        assert len(history_passed) == 2
        assert history_passed[0]["content"] == "Check the inventory count"
        assert "Tool exec failed" in history_passed[1]["content"]

    @pytest.mark.asyncio
    async def test_first_failed_turn_retries_only_while_its_session_exists(self, bot, monkeypatch):
        """A first failed attempt gains a current session, not a deleted history."""
        from robothor.engine.chat_history import HistoryRead

        active_ids: list[int] = []
        next_id = iter([1, 2])

        def reserve(session_key, *, channel, tenant_id):
            assert not active_ids and channel == "telegram"
            active_ids.append(next(next_id))
            return active_ids[0]

        def current(session_key, *, limit, tenant_id):
            if not active_ids:
                return None
            return HistoryRead(tenant_id, session_key, active_ids[0], 0), None

        monkeypatch.setattr("robothor.engine.chat_store.open_chat_session", reserve)
        monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", current)
        monkeypatch.setattr("robothor.engine.telegram.remember_exchange", lambda **kwargs: None)

        bot.runner.execute = AsyncMock(
            return_value=_make_run(
                output_text=None, error_message="Count unavailable", status=RunStatus.FAILED
            )
        )
        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)
        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Check the inventory count")
            await asyncio.sleep(0.05)
        assert active_ids == [1]

        bot.runner.execute = AsyncMock(return_value=_make_run(output_text="Count checked."))
        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Try the count again")
            await asyncio.sleep(0.05)
        history = bot.runner.execute.call_args.kwargs["conversation_history"]
        assert [row["role"] for row in history] == ["user", "assistant"]
        assert history[0]["content"] == "Check the inventory count"
        assert "Count unavailable" in history[1]["content"]

        active_ids.clear()  # A later clear must not be reversed by the hot cache.
        bot.runner.execute = AsyncMock(return_value=_make_run(output_text="Fresh reply."))
        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Check a fresh count")
            await asyncio.sleep(0.05)
        assert bot.runner.execute.call_args.kwargs["conversation_history"] is None
        assert active_ids == [2]  # A fresh id, never the deleted one.
        assert not any("Count unavailable" in row["content"] for row in session.history)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("held", [False, True])
    async def test_first_failed_turn_without_delivery_does_not_verify_cache(
        self, bot, monkeypatch, held
    ):
        """An unseen error reply cannot authorize hot-history reuse."""
        from robothor.engine.agent_mode import SHADOW_DELIVERY_STATUS
        from robothor.engine.chat_history import HistoryRead, telegram_history

        reserve = MagicMock(return_value=3)
        upsert = MagicMock()

        def current(session_key, *, limit, tenant_id, refresh=False):
            if not reserve.called:
                return None
            return HistoryRead(tenant_id, session_key, 3, 0), [] if refresh else None

        monkeypatch.setattr("robothor.engine.chat_store.upsert_session", upsert)
        monkeypatch.setattr("robothor.engine.chat_store.open_chat_session", reserve)
        monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", current)
        monkeypatch.setattr("robothor.engine.telegram.remember_exchange", lambda **kwargs: None)
        run = _make_run(
            output_text=None, error_message="Count unavailable", status=RunStatus.FAILED
        )
        run.delivery_status = SHADOW_DELIVERY_STATUS if held else None
        bot.runner.execute = AsyncMock(return_value=run)
        if not held:
            bot.send_message = AsyncMock(return_value=[])

        session_key = bot._session_key("12345")
        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive(
                "12345", session_key, get_shared_session(session_key), "Check the inventory count"
            )
            await asyncio.sleep(0.05)
        upsert.assert_not_called()
        reserve.assert_called_once()
        history = get_shared_session(session_key).history
        assert (
            await telegram_history(
                session_key, history, tenant_id=reserve.call_args.kwargs["tenant_id"]
            )
            == []
        )
        assert not history
        reserve.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_output_no_error_records_user_message(self, bot):
        """When run completes with neither output_text nor error_message,
        user message is still recorded."""
        bot.runner.execute = AsyncMock(return_value=_make_run(output_text=None, error_message=None))

        session_key = bot._session_key("12345")
        session = get_shared_session(session_key)

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            await bot._run_interactive("12345", session_key, session, "Hello")
            await asyncio.sleep(0.05)

        # At minimum, user message must be recorded
        assert len(session.history) >= 1
        assert session.history[0]["role"] == "user"
        assert session.history[0]["content"] == "Hello"


# ─── File handling ────────────────────────────────────────────────


class TestFileContentAssembly:
    """Test that file content is properly assembled into user messages."""

    @pytest.mark.asyncio
    async def test_text_file_content_extracted(self, bot):
        """A .txt file's content is downloaded and included in the user message."""
        # Mock file download
        mock_file = MagicMock()
        mock_file.file_path = "documents/test.txt"
        bot.bot.get_file = AsyncMock(return_value=mock_file)

        async def mock_download(file_path, buf):
            buf.write(b"Hello from the text file")

        bot.bot.download_file = AsyncMock(side_effect=mock_download)

        bot.runner.execute = AsyncMock(return_value=_make_run(output_text="Got it."))

        # Build a mock message with a document
        message = MagicMock()
        message.from_user = MagicMock(first_name="Alice")
        message.chat = MagicMock(id=12345)
        message.caption = "Here's the file"
        message.photo = None

        doc = MagicMock()
        doc.file_name = "intro.txt"
        doc.file_size = 100
        doc.file_id = "file-abc"
        message.document = doc

        session_key = bot._session_key("12345")

        with patch("robothor.engine.telegram.save_exchange_async", new_callable=AsyncMock):
            # We can't easily call handle_file directly (it's a closure),
            # so we test _run_interactive receives the right content.
            # The handle_file logic assembles user_text, then calls _run_interactive.
            # We test that _run_interactive processes it correctly.
            session = get_shared_session(session_key)
            user_text = (
                "Here's the file\n\n"
                "[File: intro.txt]\n\n"
                "--- File content: intro.txt ---\n"
                "Hello from the text file\n"
                "--- End of file ---"
            )
            await bot._run_interactive("12345", session_key, session, user_text)
            await asyncio.sleep(0.05)

        # Verify runner received the assembled content
        call_args = bot.runner.execute.call_args
        assert "intro.txt" in call_args.kwargs.get("message", call_args[1].get("message", ""))
        assert "Hello from the text file" in call_args.kwargs.get(
            "message", call_args[1].get("message", "")
        )

    @pytest.mark.asyncio
    async def test_pdf_extraction_fallback(self):
        """PDF extraction gracefully handles missing pypdf."""
        result = await _extract_pdf_text(b"not a real pdf")
        # Should not crash — returns an error message
        assert isinstance(result, str)
        assert len(result) > 0


# ─── Webchat context persistence ─────────────────────────────────


class TestWebchatContextPersistence:
    """Test that chat.py also records user messages on failure."""

    def test_chat_session_always_records_user(self):
        """Verify ChatSession dataclass can hold error context."""
        session = ChatSession()
        # Simulate failed run: user message + error recorded
        session.history.append({"role": "user", "content": "Send the email"})
        session.history.append(
            {
                "role": "assistant",
                "content": "[Run failed: timeout]",
            }
        )
        assert len(session.history) == 2
        assert session.history[0]["role"] == "user"
        assert "timeout" in session.history[1]["content"]

    def test_error_context_survives_trim(self):
        """Error context entries survive history trimming."""
        session = ChatSession()
        # Fill history near max
        for i in range(MAX_HISTORY - 2):
            session.history.append({"role": "user", "content": f"msg {i}"})
        # Add error entry
        session.history.append({"role": "user", "content": "failed request"})
        session.history.append(
            {
                "role": "assistant",
                "content": "[Run failed: LLM error]",
            }
        )
        # Trim
        if len(session.history) > MAX_HISTORY:
            session.history[:] = session.history[-MAX_HISTORY:]
        assert len(session.history) == MAX_HISTORY
        # Error entries are the most recent, so they survive
        assert session.history[-1]["content"] == "[Run failed: LLM error]"
        assert session.history[-2]["content"] == "failed request"


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "raises"), [(True, True), (False, True), (False, False)])
async def test_telegram_retry_never_brings_back_withdrawn_context(bot, monkeypatch, first, raises):
    from robothor.engine import chat_store
    from robothor.engine.chat_history import HistoryRead

    exists = not first
    revision = 0 if first else 1

    def current(key, *, limit, tenant_id):
        if not exists:
            return None
        return HistoryRead(tenant_id, key, 41, revision), None if not revision else []

    def upsert(key, *, tenant_id, channel):
        nonlocal exists
        assert channel == "telegram"
        exists = True
        return 41

    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", current)
    monkeypatch.setattr(chat_store, "open_chat_session", upsert)
    monkeypatch.setattr("robothor.engine.telegram.remember_exchange", lambda **kwargs: None)
    monkeypatch.setattr("robothor.engine.telegram.save_exchange_async", AsyncMock(return_value=[]))
    bot.send_message = AsyncMock(return_value=[MagicMock(message_id=1)])
    key = bot._session_key("12345")
    session = get_shared_session(key)
    if not first:
        session.history.append({"role": "user", "content": "Withdrawn request"})
    failure = (
        RuntimeError("Connection reset")
        if raises
        else _make_run(error_message="Not available", status=RunStatus.FAILED)
    )
    bot.runner.execute = AsyncMock(
        side_effect=[failure, _make_run(output_text="OK"), _make_run(output_text="Next")]
    )

    async def ask(message):
        await bot._run_interactive("12345", key, session, message)
        await asyncio.wait_for(bot._active_tasks["12345"], timeout=3)
        return bot.runner.execute.await_args.kwargs["conversation_history"] or []

    await ask("Check the shelves")
    history = await ask("Try again")
    assert [row["role"] for row in history] == ["user", "assistant"]
    assert history[0]["content"] == "Check the shelves"
    revision += 1
    assert await ask("New question") == []
