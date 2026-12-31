"""Tests for conversation extraction prompt hygiene and openai_compat strict schemas (GEN-1500)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.memory import generation
from robothor.memory.conversation_facts import (
    CONVERSATION_EXTRACTION_SCHEMA,
    ConversationTurn,
    build_conversation_prompt,
    parse_conversation_response,
)

AT = datetime(2026, 4, 2, 10, 0, tzinfo=UTC)


def _user(text: str, ref: int = 1) -> ConversationTurn:
    return ConversationTurn(ref=ref, role="user", text=text, at=AT)


def test_prompt_avoids_parrotable_examples_and_guides_pronoun_citations() -> None:
    """Prompt avoids concrete literal example facts/dates and names pronoun citation & skip rules."""
    prompt = build_conversation_prompt([_user("I prefer jasmine tea.", ref=1)])
    instructions = prompt.split("New turns:", 1)[0]
    assert "dark roast coffee" not in instructions.lower()
    assert "2023-05-19" not in instructions
    low = " ".join(instructions.lower().split())
    assert "pronoun" in low and "both" in low
    assert "hypothetical" in low
    assert "uncorroborated assistant guesses" in low


def test_literal_prompt_placeholders_are_dropped_by_echo_guard() -> None:
    """A model echoing '<preference>' or 'YYYY-MM-DD' from the prompt template is dropped."""
    window = [_user("I play the cello in a community orchestra.", ref=1)]
    raw = json.dumps(
        {
            "facts": [
                {
                    "fact_text": "The user prefers <preference>.",
                    "category": "personal",
                    "kind": "preference",
                    "confidence": 0.9,
                    "event_time": None,
                    "date_phrase": None,
                    "quote": None,
                    "about_user": True,
                    "speaker": "user",
                    "turns": [1],
                    "mentions": [],
                    "relations": [],
                },
                {
                    "fact_text": "The user joined the orchestra on YYYY-MM-DD.",
                    "category": "personal",
                    "kind": "event",
                    "confidence": 0.9,
                    "event_time": None,
                    "date_phrase": None,
                    "quote": None,
                    "about_user": True,
                    "speaker": "user",
                    "turns": [1],
                    "mentions": [],
                    "relations": [],
                },
            ]
        }
    )
    assert parse_conversation_response(raw, window) == []


def test_is_strict_schema_fails_closed_on_loose_or_unsupported_nodes() -> None:
    assert generation._is_strict_schema(CONVERSATION_EXTRACTION_SCHEMA) is True
    assert (
        generation._is_strict_schema({"type": "object", "properties": {"a": {"type": "string"}}})
        is False
    )
    assert (
        generation._is_strict_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                "required": ["a"],
            }
        )
        is False
    )
    assert (
        generation._is_strict_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"anyOf": [{"type": "string"}, {"type": "object"}]}},
                "required": ["x"],
            }
        )
        is False
    )
    assert (
        generation._is_strict_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"type": ["object", "null"], "properties": {}}},
                "required": ["x"],
            }
        )
        is False
    )
    assert generation._is_strict_schema({"$ref": "#/$defs/foo"}) is False


@pytest.mark.asyncio
async def test_openai_compat_enables_strict_mode_for_strict_compatible_schemas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CONVERSATION_EXTRACTION_SCHEMA gets strict=True on openai_compat endpoints."""
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "local-gateway-model")
    monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

    posts: list[dict[str, Any]] = []

    class _FakeResp:
        status_code = 200
        text = ""
        headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, Any]:
            return {"choices": [{"message": {"content": '{"facts": []}'}, "finish_reason": "stop"}]}

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_args: Any) -> bool:
            return False

        async def post(self, url: str, json: dict[str, Any], headers: dict[str, str]) -> _FakeResp:
            posts.append({"url": url, "json": json, "headers": headers})
            return _FakeResp()

    monkeypatch.setattr(generation.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(
        generation.ollama, "chat", AsyncMock(side_effect=AssertionError("no fallback"))
    )

    out = await generation.chat(
        [{"role": "user", "content": "hi"}],
        format=CONVERSATION_EXTRACTION_SCHEMA,
        think=False,
    )
    assert out == '{"facts": []}'
    assert posts[0]["json"]["response_format"]["json_schema"]["strict"] is True

    # Loose object schemas stay strict=False for backward compatibility.
    loose = {"type": "object", "properties": {"summary": {"type": "string"}}}
    await generation.chat([{"role": "user", "content": "hi"}], format=loose, think=False)
    assert posts[1]["json"]["response_format"]["json_schema"]["strict"] is False


def test_empty_extraction_is_explicit_and_has_no_sample_claim_to_complete() -> None:
    """A social turn needs a valid empty response, with no fill-in-the-blank facts."""
    prompt = build_conversation_prompt([_user("Thanks for the help.")])
    instructions, turns = prompt.split("New turns:", 1)
    assert "Thanks for the help." in turns
    assert '{"facts": []}' in instructions
    assert "<preference>" not in instructions
    assert "switched from X to Y" not in instructions
    assert "if I buy" not in instructions


def test_grounding_contract_includes_negation_and_an_explicit_source() -> None:
    context = [_user("The cabinet belongs to my neighbor.")]
    prompt = build_conversation_prompt([_user("I do not own it.", ref=2)], context=context)
    rules, turns = prompt.split("New turns:", 1)
    assert "belongs to my neighbor" not in turns
    assert "I do not own it." in turns
    rules = " ".join(rules.lower().split())
    assert "negation" in rules and "ownership" in rules
    assert "quote" in rules and "exact" in rules
