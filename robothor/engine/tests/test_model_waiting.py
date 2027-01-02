"""A model that refuses for a moment, in a private chat and everywhere else.

One model and no fallback, and a person watching: a private chat keeps asking for
about half a minute and says it is waiting. Any other run does what it did before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import litellm
import pytest

from robothor.assistant.privacy import private_chat
from robothor.engine import llm_client, model_waiting
from robothor.engine.llm_client import LLMClient
from robothor.engine.model_breaker import ModelBreaker, _current_run_id_var
from robothor.engine.run_status import register_status_sink, unregister_status_sink

RUN_ID = "run-model-waiting"
ONE = ["openrouter/test/only"]


class RefusedError(Exception):
    def __init__(self, status_code: int, text: str = "no", **headers: str) -> None:
        super().__init__(text)
        self.status_code = status_code
        self.response = SimpleNamespace(
            headers={k.replace("_", "-"): v for k, v in headers.items()}
        )


def _unreachable() -> Exception:
    """A refused connection as the provider library reports it: a 500 around it."""
    try:
        try:
            raise ConnectionRefusedError("Connection refused")
        except ConnectionRefusedError as cause:
            raise RefusedError(500, "Connection error.") from cause
    except RefusedError as error:
        return error


def _answer(*parts: str, then: BaseException | None = None) -> Any:
    async def chunks() -> Any:
        for part in parts:
            delta = SimpleNamespace(content=part, tool_calls=None, reasoning_content=None)
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None
            )
        if then is not None:
            raise then

    return chunks()


class Clock:
    """Pauses take no time here, and are written down."""

    def __init__(self) -> None:
        self.now, self.pauses = 1000.0, []

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> Clock:
    made = Clock()
    monkeypatch.setattr(model_waiting, "_sleep", made.sleep)
    monkeypatch.setattr(model_waiting, "_now", lambda: made.now)
    return made


@pytest.fixture
def breaker(monkeypatch) -> ModelBreaker:
    made = ModelBreaker(on_open=None)
    monkeypatch.setattr(llm_client, "get_model_breaker", lambda: made)
    return made


@pytest.fixture
def told():
    """What the run's page is told."""
    events: list[dict[str, Any]] = []

    async def sink(event: dict[str, Any]) -> None:
        events.append(event)

    register_status_sink(RUN_ID, sink)
    token = _current_run_id_var.set(RUN_ID)
    yield events
    _current_run_id_var.reset(token)
    unregister_status_sink(RUN_ID)


async def ask(
    model: Any, models: list[str] = ONE, *, private: bool = True, said: list[str] | None = None
) -> Any:
    async def on_content(text: str) -> None:
        if said is not None:
            said.append(text)

    whole = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="x", tool_calls=None))]
    )
    with (
        patch.object(LLMClient, "_prepare_llm_call", new=AsyncMock(return_value=100)),
        patch("robothor.engine.llm_client.litellm.acompletion", model),
        patch("robothor.engine.llm_client.litellm.stream_chunk_builder", return_value=whole),
        private_chat() if private else contextlib.nullcontext(),
    ):
        return await LLMClient()._call_llm_streaming(
            [{"role": "user", "content": "hi"}],
            models,
            [],
            on_content=on_content,
            broken_models=set(),
        )


BUSY = [
    *(pytest.param(RefusedError(status), id=str(status)) for status in (429, 502, 503, 504, 529)),
    pytest.param(_unreachable(), id="connection refused"),
]


@pytest.mark.parametrize("error", BUSY)
async def test_a_private_chat_waits_for_the_model(clock, breaker, told, error) -> None:
    model = AsyncMock(side_effect=[error, error, error, _answer("Here")])
    assert await ask(model) is not None
    assert model.await_count == 4
    assert [e["event"] for e in told] == ["model_waiting"] * 3
    assert [e["seconds"] for e in told] == [round(p) for p in clock.pauses]


async def test_it_waits_longer_each_time_and_about_half_a_minute(clock, breaker, told) -> None:
    model = AsyncMock(side_effect=RefusedError(503))
    assert await ask(model) is None
    assert clock.pauses == sorted(set(clock.pauses)) and 20 <= sum(clock.pauses) <= 30
    assert told[-1] == {"event": "model_unavailable"}
    assert not breaker.is_open(ONE[0])


async def test_slow_refusals_do_not_make_it_longer(clock, breaker, told) -> None:
    async def slow(**_: Any) -> Any:
        clock.now += 20
        raise RefusedError(503)

    model = AsyncMock(side_effect=slow)
    assert await ask(model) is None
    assert model.await_count <= 3


async def test_it_waits_as_long_as_the_provider_asks_within_that(clock, breaker, told) -> None:
    model = AsyncMock(side_effect=[RefusedError(429, retry_after="12"), _answer("Here")])
    assert await ask(model) is not None
    assert clock.pauses == [12]
    clock.pauses.clear()
    assert await ask(AsyncMock(side_effect=RefusedError(429, retry_after="600"))) is None
    assert sum(clock.pauses) <= 30


@pytest.mark.parametrize(
    "error",
    [
        *(RefusedError(status) for status in (400, 401, 402, 403, 404, 500)),
        RefusedError(429, "insufficient_quota"),
    ],
    ids=lambda e: f"{e.status_code} {e}",
)
async def test_what_waiting_does_not_mend_is_asked_once(clock, breaker, told, error) -> None:
    model = AsyncMock(side_effect=error)
    assert await ask(model) is None
    assert model.await_count == 1 and clock.pauses == [] and told == []


async def test_a_model_that_says_nothing_is_not_asked_again(clock, breaker, told) -> None:
    """It took its whole time already. The person is told the same."""
    model = AsyncMock(side_effect=TimeoutError())
    assert await ask(model) is None
    assert model.await_count == 1 and told == [{"event": "model_unavailable"}]


async def test_an_answer_that_broke_off_is_not_begun_again(clock, breaker, told) -> None:
    """Its first words are on the page already."""
    said: list[str] = []
    model = AsyncMock(side_effect=[_answer("Half", then=RefusedError(503)), _answer("Whole")])
    assert await ask(model, said=said) is None
    assert said == ["Half"] and told == [{"event": "model_unavailable"}]


async def test_another_model_is_asked_before_waiting(clock, breaker, told) -> None:
    both = ["openrouter/test/first", "openrouter/test/second"]
    model = AsyncMock(side_effect=[RefusedError(503), RefusedError(503), _answer("Here")])
    assert await ask(model, both) is not None
    assert [c.kwargs["model"] for c in model.call_args_list] == [both[0], both[1], both[1]]


async def test_a_model_others_gave_up_on_is_still_asked_when_it_is_the_only_one(
    clock, breaker, told
) -> None:
    """Its cooldown says what to ask instead, and here there is nothing else."""
    for _ in range(3):
        breaker.record_failure(ONE[0])
    assert breaker.is_open(ONE[0])
    model = AsyncMock(side_effect=lambda **_: _answer("Here"))
    assert await ask(model, private=False) is None
    assert await ask(model) is not None
    assert not breaker.is_open(ONE[0])


async def test_any_other_run_moves_on_at_once_as_before(clock, breaker, told) -> None:
    model = AsyncMock(side_effect=RefusedError(503))
    assert await ask(model, private=False) is None
    assert model.await_count == 1 and clock.pauses == [] and told == []


async def test_stopping_ends_the_wait_at_once(breaker, told) -> None:
    model = AsyncMock(side_effect=RefusedError(503))
    asked = asyncio.create_task(ask(model))
    async with asyncio.timeout(5):
        while not told:
            await asyncio.sleep(0.01)
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asked
    assert model.await_count == 1


async def test_what_the_provider_library_really_raises(clock, breaker, told) -> None:
    """Its own errors, from a server on this machine: nothing here is made up."""
    answers = iter([502, 503, 504, 429])
    asked: list[int] = []

    class Server(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            asked.append(status := next(answers, 401))
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "no"}}).encode())

        def log_message(self, *_: Any) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    Thread(target=server.serve_forever, daemon=True).start()
    real = litellm.acompletion

    def at(url: str) -> Any:
        async def call(**_: Any) -> Any:
            return await real(
                model="openai/test",
                messages=[{"role": "user", "content": "hi"}],
                api_base=url,
                api_key="none",
                stream=True,
                max_retries=0,
            )

        return call

    url = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        assert await ask(at(url)) is None
        assert asked == [502, 503, 504, 429, 401]
    finally:
        server.shutdown()
        server.server_close()
    told.clear()
    assert await ask(at(url)) is None  # nobody listens there now
    assert len(told) > 3 and told[-1] == {"event": "model_unavailable"}
