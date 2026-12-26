"""Exercise the real benchmark entry point, including judge calibration and credentials."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from robothor.memory import eval_bench as eb
from robothor.memory import eval_hosted as eh
from robothor.memory.tests.test_eval_bench import _bench, _fake_ingest, _FakeChat

BASE = "https://gateway.example.invalid/v1"
MODEL = "openai/pinned-eval-model"


@pytest.mark.asyncio
async def test_sampling_and_both_judge_stages_use_the_fingerprinted_endpoint(monkeypatch):
    calls = []
    fake = _FakeChat()

    async def hosted(messages, **kwargs):
        calls.append(kwargs)
        return await fake(messages, **kwargs)

    ambient = _FakeChat()
    monkeypatch.setattr(eh, "hosted_chat", hosted)
    monkeypatch.setattr(eb, "_default_chat", lambda _: ambient)
    config = eh.EndpointConfig(
        model=MODEL, api_base=BASE, api_key_env="EXPLICIT_KEY", temperature=0.7
    )
    original = _bench(20)
    bench = replace(
        original,
        questions=tuple(
            replace(q, answer=f"instrument-{n:02d}") for n, q in enumerate(original.questions)
        ),
    )
    run = await eb.run_benchmark(
        bench,
        systems=["no_memory"],
        endpoint_config=config,
        ingest_fn=_fake_ingest([]),
        cleanup_fn=lambda _t: {},
    )
    assert len(calls) >= 42
    assert not ambient.calls
    assert all(
        c["temperature"] == run["params"]["endpoint_config"]["temperature"] == 0.7 for c in calls
    )
    assert all(c["api_base"] == BASE and c["model"] == MODEL for c in calls)
    assert all(c["api_key_env"] == "EXPLICIT_KEY" for c in calls)
    assert run["params"]["endpoint_config"]["transport_version"] >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [None, "", "   "])
async def test_missing_named_key_cannot_fall_through_to_ambient_credentials(
    monkeypatch, configured
):
    import litellm

    if configured is None:
        monkeypatch.delenv("EXPLICIT_KEY", raising=False)
    else:
        monkeypatch.setenv("EXPLICIT_KEY", configured)
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-test-placeholder")
    send = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="response"))], usage=None
        )
    )
    monkeypatch.setattr(litellm, "acompletion", send)
    with pytest.raises(ValueError, match="credential"):
        await eh.make_endpoint_chat(
            eh.EndpointConfig(model=MODEL, api_base=BASE, api_key_env="EXPLICIT_KEY")
        )([])
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_anonymous_custom_base_never_receives_a_pooled_or_ambient_key(monkeypatch):
    import litellm

    pool = Mock(return_value="pooled-placeholder")
    monkeypatch.setattr("robothor.engine.key_pool.api_key_for_model", pool)
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-placeholder")
    send = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="response"))], usage=None
        )
    )
    monkeypatch.setattr(litellm, "acompletion", send)
    await eh.make_endpoint_chat(eh.EndpointConfig(model=MODEL, api_base=BASE))([])
    pool.assert_not_called()
    assert send.await_args.kwargs["api_key"] == "anonymous"


@pytest.mark.asyncio
async def test_pinned_model_mismatch_fails_before_any_transport(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(eh, "hosted_chat", send)
    cfg = eh.EndpointConfig(model=MODEL, api_base=BASE)
    with pytest.raises(ValueError, match="model"):
        await eh.make_endpoint_chat(cfg)([], model="another")
    send.assert_not_awaited()
