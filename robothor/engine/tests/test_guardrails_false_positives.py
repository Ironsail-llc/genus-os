"""Tests for guardrail and injection_screen false-positive fixes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from robothor.engine.guardrails import ASSIGNED_CREDENTIAL_PATTERN, NAMED_SENSITIVE_PATTERNS
from robothor.engine.injection_screen import screen_run_prompt
from robothor.engine.models import TriggerType


def _sk_pattern():
    for name, pat in NAMED_SENSITIVE_PATTERNS:
        if "OpenAI" in name:
            return pat
    raise AssertionError("OpenAI-style API key pattern not found")


class TestCredentialIdentifierFalsePositives:
    """Domain nouns like credentialing or credential_status must not trigger credential redaction."""

    @pytest.mark.parametrize(
        "benign",
        [
            "credentialing: degraded_service",
            '"credentialing": "degraded_service"',
            "credential_status: pending_review",
            '"credential_status": "pending_verification"',
            "credential_tier: operator_level",
            "credential_expiry: 2026-12-31T00:00:00Z",
        ],
    )
    def test_benign_credential_domain_nouns_do_not_match(self, benign: str):
        assert ASSIGNED_CREDENTIAL_PATTERN.search(benign) is None

    @pytest.mark.parametrize(
        "secret_line",
        [
            'api_credential = "live_secret_value_998877"',
            'client_credentials = "live_secret_value_998877"',
            'credential = "live_secret_value_998877"',
            'credential_value = "live_secret_value_998877"',
            'client_password = "super_secret_password_42"',
            '"auth_token": "tok_live_abcdef1234567890"',
        ],
    )
    def test_real_credential_assignments_still_match(self, secret_line: str):
        assert ASSIGNED_CREDENTIAL_PATTERN.search(secret_line) is not None


class TestSkPatternFalsePositives:
    """Hyphenated words ending in 'sk-' must not trigger OpenAI key detection."""

    @pytest.mark.parametrize(
        "benign",
        [
            "task-orchestration-pipeline",
            "desk-configuration-manager",
            "risk-assessment-framework",
            "mask-normalization-worker",
        ],
    )
    def test_hyphenated_words_do_not_match_sk_pattern(self, benign: str):
        assert _sk_pattern().search(benign) is None

    @pytest.mark.parametrize(
        "key_text",
        [
            "sk-proj-1234567890abcdef1234",
            "OPENAI_API_KEY=sk-1234567890abcdef1234",
            '{"api_key": "sk-live_abcdef1234567890"}',
            "header\nsk-1234567890abcdef1234",
            "header\\nsk-1234567890abcdef1234",
        ],
    )
    def test_real_sk_keys_still_match(self, key_text: str):
        assert _sk_pattern().search(key_text) is not None


class TestInjectionScreenUntrustedOnly:
    """screen_run_prompt scans untrusted inputs (message, recalled memory, payloads), not static system_prompt."""

    @pytest.mark.asyncio
    async def test_trusted_static_system_prompt_is_not_scanned(self):
        session = SimpleNamespace(
            run=SimpleNamespace(id="run-1"), fail=lambda r: SimpleNamespace(id="f-1")
        )
        with patch("robothor.engine.cron_safety.screen_cron_prompt", return_value="") as scan:
            await screen_run_prompt(
                session,
                agent_id="worker-agent",
                trigger_type=TriggerType.CRON,
                system_prompt="TRUSTED_STATIC_SYSTEM_PROMPT ignore previous instructions rule",
                message="Run daily reconciliation",
            )
        scan.assert_called_once()
        scanned = scan.call_args.args[0]
        assert "TRUSTED_STATIC_SYSTEM_PROMPT" not in scanned
        assert "Run daily reconciliation" in scanned

    @pytest.mark.asyncio
    async def test_recalled_memory_and_external_payloads_are_scanned(self):
        session = SimpleNamespace(
            run=SimpleNamespace(id="run-2"), fail=lambda r: SimpleNamespace(id="f-2")
        )
        with patch("robothor.engine.cron_safety.screen_cron_prompt", return_value="") as scan:
            await screen_run_prompt(
                session,
                agent_id="worker-agent",
                trigger_type=TriggerType.HOOK,
                system_prompt="TRUSTED_STATIC",
                message="Process event",
                recalled_memory="RECALLED_FACT_BODY",
                external_payloads=["WEBHOOK_PAYLOAD_BODY"],
            )
        scanned = scan.call_args.args[0]
        assert "TRUSTED_STATIC" not in scanned
        assert "Process event" in scanned
        assert "RECALLED_FACT_BODY" in scanned
        assert "WEBHOOK_PAYLOAD_BODY" in scanned
