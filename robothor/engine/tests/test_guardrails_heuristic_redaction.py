"""Heuristic credential assignments redact in place without hard-blocking runs.

High-precision format-based patterns (``NAMED_SENSITIVE_PATTERNS``: AWS
``AKIA``/``ASIA``, OpenAI ``sk-``, GitHub ``ghp_``/``github_pat_``, Slack
``xoxb-``, PEM ``BEGIN PRIVATE KEY``) must continue to hard-block publication
so real leaked keys never slip through.

Heuristic ``ASSIGNED_CREDENTIAL_PATTERN`` matches (``password = ...``,
``api_key: ...``, ``access-token: ...``) have a much higher false-positive rate
on ordinary configs, task bodies, and code. They must still be redacted in place
by ``no_sensitive_data`` (with warning telemetry and ``allowed=True``), without
hard-blocking git publication or killing valid agent runs.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from robothor.engine.guardrails import GuardrailEngine
from robothor.engine.loop_guards import GuardState
from robothor.engine.post_execution import apply_post_execution_guardrails

# Assembled by concatenation so static secret scanners do not trip on test fixtures.
FAKE_AWS_KEY = "AKIA" + "QRSTUVWX9012ZZZZ"
FAKE_AWS_STS_KEY = "ASIA" + "QRSTUVWX9012ZZZZ"
FAKE_OPENAI_KEY = "sk-proj-" + "A1b2C3d4E5f6G7h8i9J0"
FAKE_GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 3 + "A1b2C3"
FAKE_GH_PAT = "github_pat_" + "11ABCDEFG0" + "a" * 30
FAKE_SLACK_TOKEN = "xoxb-" + "1234567890" + "-" + "AbCdEfGhIjKlMnOpQrSt"
FAKE_PEM_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n"


class _Step:
    def __init__(self, tool_name: str, tool_output: object) -> None:
        self.tool_name = tool_name
        self.tool_output = tool_output


HEURISTIC_ASSIGNMENTS: list[tuple[str, str, str]] = [
    ("password assignment", 'client_password = "Tr0ub4dor3-staging-99x"', "Tr0ub4dor3-staging-99x"),
    ("api_key yaml", "api_key: alpha9Beta2Gamma7Delta", "alpha9Beta2Gamma7Delta"),
    (
        "access-token query",
        "https://api.example.com/v1?access-token=Qx9v2LmT7pRz4Kd1wq",
        "Qx9v2LmT7pRz4Kd1wq",
    ),
    ("json db_password", '{"db_password": "s3cr3t-staging-99"}', "s3cr3t-staging-99"),
    ("typed python assignment", 'password: "SecretStr" = "hunter2hunter2ab"', "hunter2hunter2ab"),
]

FORMAT_SECRETS: list[tuple[str, str, str]] = [
    ("aws access key", f"aws_access_key_id={FAKE_AWS_KEY}", FAKE_AWS_KEY),
    ("aws sts key", f"aws_access_key_id={FAKE_AWS_STS_KEY}", FAKE_AWS_STS_KEY),
    ("openai key", f'OPENAI_API_KEY = "{FAKE_OPENAI_KEY}"', FAKE_OPENAI_KEY),
    ("github classic token", f"GITHUB_TOKEN={FAKE_GH_TOKEN}", FAKE_GH_TOKEN),
    ("github fine-grained pat", f"GH_PAT={FAKE_GH_PAT}", FAKE_GH_PAT),
    ("slack bot token", f"SLACK_BOT_TOKEN={FAKE_SLACK_TOKEN}", FAKE_SLACK_TOKEN),
    ("pem private key", FAKE_PEM_KEY, "-----BEGIN RSA " + "PRIVATE KEY-----"),
]


class TestHeuristicCredentialsRedactWithoutBlocking:
    @pytest.mark.parametrize(
        ("label", "text", "secret"),
        HEURISTIC_ASSIGNMENTS,
        ids=[label for label, _, _ in HEURISTIC_ASSIGNMENTS],
    )
    def test_heuristic_assignment_does_not_hard_block_publication(
        self, label: str, text: str, secret: str
    ) -> None:
        engine = GuardrailEngine(enabled_policies=["no_secret_publication"])
        result = engine.check_pre_execution(
            "exec",
            {"command": "git push origin feature"},
            agent_id="worker",
            prior_steps=[_Step("read_file", {"content": text})],
        )
        assert result.allowed is True, f"{label} should not hard-block publication: {result.reason}"
        assert result.action != "blocked"

    @pytest.mark.parametrize(
        ("label", "text", "secret"),
        HEURISTIC_ASSIGNMENTS,
        ids=[label for label, _, _ in HEURISTIC_ASSIGNMENTS],
    )
    def test_heuristic_assignment_redacts_in_place_with_warning_telemetry(
        self, label: str, text: str, secret: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorded: list[tuple[tuple[object, ...], dict[str, object]]] = []
        monkeypatch.setattr(
            "robothor.engine.tracking.log_guardrail_event",
            lambda *args, **kwargs: recorded.append((args, kwargs)),
        )
        engine = GuardrailEngine(enabled_policies=["no_sensitive_data"])
        verdict = engine.check_post_execution("read_file", {"content": text})
        assert verdict.allowed is True
        assert verdict.action == "warned"
        assert verdict.guardrail_name == "no_sensitive_data"
        assert secret not in verdict.reason

        session = SimpleNamespace(
            messages=[],
            run=SimpleNamespace(id="00000000-0000-4000-8000-000000000456", steps=[object()]),
        )
        redacted = apply_post_execution_guardrails(
            session,
            engine,
            tool_name="read_file",
            result={"content": text},
            error_msg=None,
            state=GuardState(),
        )
        assert secret not in str(redacted), f"{label} value leaked through redaction"
        assert "[REDACTED: credential]" in str(redacted)
        assert len(recorded) == 1
        assert recorded[0][0][1:3] == ("no_sensitive_data", "warned")


class TestFormatSecretsStillHardBlock:
    @pytest.mark.parametrize(
        ("label", "text", "secret"),
        FORMAT_SECRETS,
        ids=[label for label, _, _ in FORMAT_SECRETS],
    )
    def test_format_secret_still_hard_blocks_publication(
        self, label: str, text: str, secret: str
    ) -> None:
        engine = GuardrailEngine(enabled_policies=["no_secret_publication"])
        result = engine.check_pre_execution(
            "exec",
            {"command": "git push origin feature"},
            agent_id="worker",
            prior_steps=[_Step("read_file", {"content": text})],
        )
        assert result.allowed is False, f"{label} must still hard-block publication"
        assert result.action == "blocked"
        assert result.guardrail_name == "no_secret_publication"
        assert secret not in result.reason

    def test_mixed_heuristic_and_format_secret_still_hard_blocks(self) -> None:
        engine = GuardrailEngine(enabled_policies=["no_secret_publication"])
        payload = f'client_password = "Tr0ub4dor3-staging-99x"\nAPI_KEY = "{FAKE_OPENAI_KEY}"\n'
        result = engine.check_pre_execution(
            "exec",
            {"command": "git commit -am 'update config'"},
            agent_id="worker",
            prior_steps=[_Step("read_file", {"content": payload})],
        )
        assert result.allowed is False
        assert result.action == "blocked"
        assert FAKE_OPENAI_KEY not in result.reason
