"""Tests for ``genus tenant grant-handoff|list-handoffs|revoke-handoff`` CLI."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from robothor.a2a.grants import HandoffGrant, HandoffGrantError
from robothor.cli import _build_parser
from robothor.cli.tenant import cmd_tenant

if TYPE_CHECKING:
    from argparse import Namespace


def _parse(*argv: str) -> Namespace:
    return _build_parser().parse_args(["tenant", *argv])


def _sample_grant(**overrides: Any) -> HandoffGrant:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    fields: dict[str, Any] = {
        "id": "11111111-1111-4111-8111-111111111111",
        "from_tenant_id": "tenant-a",
        "to_tenant_id": "tenant-root",
        "direction": "child_to_parent",
        "allowed_caller_agents": ("agent-alpha", "agent-gamma"),
        "allowed_target_agents": ("agent-beta",),
        "allowed_skills": ("escalate",),
        "data_classification": "non_phi",
        "required_attestations": ("soc2",),
        "allow_unattended": True,
        "max_rpm": 25,
        "active": True,
        "created_by": "cli:operator",
        "created_at": now,
        "updated_at": now,
    }
    fields.update(overrides)
    return HandoffGrant(**fields)


def test_grant_handoff_parses_exact_kebab_flags_and_calls_upsert(capsys) -> None:
    args = _parse(
        "grant-handoff",
        "--source-tenant",
        "tenant-a",
        "--target-tenant",
        "tenant-root",
        "--direction",
        "child_to_parent",
        "--allowed-caller-agents",
        "agent-alpha,agent-gamma",
        "--allowed-target-agents",
        "agent-beta",
        "--allowed-skills",
        "escalate,triage",
        "--data-classification",
        "non_phi",
        "--allow-unattended",
        "--required-attestations",
        "soc2,baa",
        "--max-rpm",
        "25",
    )
    assert args.tenant_command == "grant-handoff"
    with patch("robothor.a2a.grants.upsert_handoff_grant", return_value=_sample_grant()) as mock_up:
        rc = cmd_tenant(args)

    assert rc == 0
    kw = mock_up.call_args.kwargs
    assert kw["from_tenant_id"] == "tenant-a"
    assert kw["to_tenant_id"] == "tenant-root"
    assert kw["direction"] == "child_to_parent"
    assert kw["allowed_caller_agents"] == ["agent-alpha", "agent-gamma"]
    assert kw["allowed_target_agents"] == ["agent-beta"]
    assert kw["allowed_skills"] == ["escalate", "triage"]
    assert kw["data_classification"] == "non_phi"
    assert kw["allow_unattended"] is True
    assert kw["required_attestations"] == ["soc2", "baa"]
    assert kw["max_rpm"] == 25
    out = capsys.readouterr().out
    assert "tenant-a" in out and "tenant-root" in out


def test_grant_handoff_reports_validation_error(capsys) -> None:
    args = _parse(
        "grant-handoff",
        "--source-tenant",
        "tenant-a",
        "--target-tenant",
        "tenant-a",
        "--direction",
        "sibling",
        "--allowed-caller-agents",
        "agent-alpha",
        "--allowed-target-agents",
        "agent-beta",
    )
    with patch(
        "robothor.a2a.grants.upsert_handoff_grant",
        side_effect=HandoffGrantError("self-grant is not permitted"),
    ):
        rc = cmd_tenant(args)
    assert rc == 1
    assert "self-grant" in capsys.readouterr().err


def test_list_handoffs_table_and_json_output(capsys) -> None:
    g = _sample_grant()
    with patch("robothor.a2a.grants.list_handoff_grants", return_value=[g]) as mock_list:
        rc = cmd_tenant(_parse("list-handoffs", "--source-tenant", "tenant-a", "--json"))
    assert rc == 0
    assert mock_list.call_args.kwargs["from_tenant_id"] == "tenant-a"
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    assert len(payload) == 1
    assert payload[0]["from_tenant_id"] == "tenant-a"
    assert payload[0]["to_tenant_id"] == "tenant-root"
    assert payload[0]["direction"] == "child_to_parent"
    assert payload[0]["active"] is True
    assert payload[0]["allowed_caller_agents"] == ["agent-alpha", "agent-gamma"]

    # Human-readable table mode
    with patch("robothor.a2a.grants.list_handoff_grants", return_value=[g]):
        rc2 = cmd_tenant(_parse("list-handoffs", "--target-tenant", "tenant-root"))
    assert rc2 == 0
    out = capsys.readouterr().out
    assert "tenant-a" in out and "child_to_parent" in out


def test_revoke_handoff_calls_revoke_and_handles_missing(capsys) -> None:
    args = _parse(
        "revoke-handoff",
        "--source-tenant",
        "tenant-a",
        "--target-tenant",
        "tenant-root",
        "--direction",
        "child_to_parent",
    )
    with patch("robothor.a2a.grants.revoke_handoff_grant", return_value=True) as mock_rev:
        rc = cmd_tenant(args)
    assert rc == 0
    assert mock_rev.call_args.kwargs["from_tenant_id"] == "tenant-a"
    assert mock_rev.call_args.kwargs["to_tenant_id"] == "tenant-root"
    assert mock_rev.call_args.kwargs["direction"] == "child_to_parent"
    assert "Revoked" in capsys.readouterr().out

    with patch("robothor.a2a.grants.revoke_handoff_grant", return_value=False):
        rc_missing = cmd_tenant(args)
    assert rc_missing == 1
    assert "No active" in capsys.readouterr().err


def test_grant_handoff_requires_mandatory_flags() -> None:
    with pytest.raises(SystemExit):
        _parse("grant-handoff", "--source-tenant", "tenant-a")


def test_grant_handoff_accepts_input_schema_reply_schema_and_allow_input_required(
    tmp_path, capsys
) -> None:
    input_schema = {
        "type": "object",
        "properties": {"ref": {"type": "string", "format": "uuid"}},
        "required": ["ref"],
        "additionalProperties": False,
    }
    reply_schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "additionalProperties": False,
    }
    schema_file = tmp_path / "input.schema.json"
    schema_file.write_text(json.dumps(input_schema))

    args = _parse(
        "grant-handoff",
        "--source-tenant",
        "tenant-a",
        "--target-tenant",
        "tenant-root",
        "--direction",
        "child_to_parent",
        "--allowed-caller-agents",
        "agent-alpha",
        "--allowed-target-agents",
        "agent-beta",
        "--data-classification",
        "non_phi",
        "--input-schema",
        f"@{schema_file}",
        "--reply-schema",
        json.dumps(reply_schema),
        "--allow-input-required",
    )
    returned = _sample_grant(
        input_schema=input_schema,
        reply_schema=reply_schema,
        allow_input_required=True,
    )
    with patch("robothor.a2a.grants.upsert_handoff_grant", return_value=returned) as mock_up:
        rc = cmd_tenant(args)

    assert rc == 0
    kw = mock_up.call_args.kwargs
    assert kw["input_schema"] == input_schema
    assert kw["reply_schema"] == reply_schema
    assert kw["allow_input_required"] is True

    with patch("robothor.a2a.grants.list_handoff_grants", return_value=[returned]):
        rc_list = cmd_tenant(_parse("list-handoffs", "--json"))
    assert rc_list == 0
    out_lines = capsys.readouterr().out
    # First call printed human text; slice from JSON array start
    payload = json.loads(out_lines[out_lines.index("[") :])
    assert payload[0]["input_schema"] == input_schema
    assert payload[0]["reply_schema"] == reply_schema
    assert payload[0]["allow_input_required"] is True
