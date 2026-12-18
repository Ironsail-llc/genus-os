# robothor/engine/

- Provider and dispatch changes (fallback, streaming, cost, prompt-cache kwargs, message hygiene) go in `llm_client.LLMClient`; `runner.py` stays orchestration and the tool loop.
- Reasoning belongs to the model that produced it, because a thinking-mode provider rejects a replayed history that lost its `reasoning_content` and other providers reject one that carries it. `reasoning_replay.py` stores the provider's reasoning verbatim with a `_model` tag and strips it for any other target model; signed `thinking` content blocks follow the same rule. Never hand-build an assistant message from a response's `content` and `tool_calls` alone.
- Delivery status comes from the sender's return value (`delivered = bool(sent)`), never from the next line having run. Scheduled, workflow and hook runs go through `delivery.deliver()`; interactive Telegram turns record theirs in `telegram.TelegramBot._record_interactive_delivery()`.
- No blocking call on the event loop: DB, file and HTTP calls from a coroutine go through `asyncio.to_thread`, and audit and guardrail event rows through `event_writer.get_event_writer().submit(...)`. Each new site gets a regression test like `tests/test_offloop_sync_calls.py`.
- Tests: `pytest robothor/engine/tests/ -v --tb=short -m "not slow and not llm and not e2e"`.
