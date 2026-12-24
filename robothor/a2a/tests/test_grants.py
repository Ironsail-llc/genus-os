"""Tests for Phase 2 A2A multi-tenant handoff grant policy engine and migration."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.a2a.grants import (
    HandoffGrant,
    HandoffGrantError,
    evaluate_handoff,
    reset_rate_limiter,
    upsert_handoff_grant,
    validate_grant_spec,
    validate_topology,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_grant(**overrides: Any) -> HandoffGrant:
    base: dict[str, Any] = {
        "id": "11111111-1111-4111-8111-111111111111",
        "from_tenant_id": "tenant-a",
        "to_tenant_id": "tenant-root",
        "direction": "child_to_parent",
        "allowed_caller_agents": ("agent-alpha",),
        "allowed_target_agents": ("agent-beta",),
        "allowed_skills": (),
        "data_classification": "phi",
        "required_attestations": (),
        "allow_unattended": True,
        "max_rpm": 30,
        "active": True,
    }
    base.update(overrides)
    return HandoffGrant(**base)


@pytest.fixture(autouse=True)
def _clean_limiter() -> None:
    reset_rate_limiter()


class TestMigration203:
    def test_migration_file_exists_and_is_registered_in_manifest(self) -> None:
        mig = REPO_ROOT / "crm" / "migrations" / "203_tenant_handoff_grants.sql"
        assert mig.exists(), "crm/migrations/203_tenant_handoff_grants.sql must exist"
        sql = mig.read_text()
        assert "CREATE TABLE IF NOT EXISTS tenant_handoff_grants" in sql
        assert "from_tenant_id" in sql and "REFERENCES crm_tenants(id) ON DELETE CASCADE" in sql
        assert "to_tenant_id" in sql
        assert "'parent_to_child'" in sql
        assert "'child_to_parent'" in sql
        assert "'sibling'" in sql
        assert "UNIQUE (from_tenant_id, to_tenant_id, direction)" in sql
        assert "CHECK (from_tenant_id <> to_tenant_id)" in sql
        assert "data_classification" in sql
        assert "max_rpm" in sql
        assert "input_schema" in sql
        assert "reply_schema" in sql
        assert "allow_input_required" in sql

        manifest = (REPO_ROOT / "robothor" / "migrations" / "manifest.txt").read_text().splitlines()
        assert "crm/203_tenant_handoff_grants.sql" in [line.strip() for line in manifest]

    def test_migration_204_narrows_data_classification_to_phi_or_non_phi(self) -> None:
        mig = REPO_ROOT / "crm" / "migrations" / "204_a2a_phi_gate_hardening.sql"
        assert mig.exists(), "crm/migrations/204_a2a_phi_gate_hardening.sql must exist"
        sql = mig.read_text()
        assert "tenant_handoff_grants" in sql
        assert "'standard'" in sql
        assert "IN ('phi', 'non_phi')" in sql

        manifest = (REPO_ROOT / "robothor" / "migrations" / "manifest.txt").read_text().splitlines()
        assert "crm/204_a2a_phi_gate_hardening.sql" in [line.strip() for line in manifest]


class TestGrantValidation:
    def test_rejects_self_grant(self) -> None:
        with pytest.raises(HandoffGrantError, match="self"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-a",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
            )

    @pytest.mark.parametrize("bad", ["*", "agent-*", "agent-?", "agent-[a]", "a]b"])
    def test_rejects_wildcards_and_globs_in_allowlists(self, bad: str) -> None:
        with pytest.raises(HandoffGrantError, match="wildcard|glob"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=[bad],
                allowed_target_agents=["agent-beta"],
            )
        with pytest.raises(HandoffGrantError, match="wildcard|glob"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=[bad],
            )
        with pytest.raises(HandoffGrantError, match="wildcard|glob"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                allowed_skills=[bad],
            )

    def test_rejects_invalid_direction_and_non_positive_rpm(self) -> None:
        with pytest.raises(HandoffGrantError, match="direction"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="diagonal",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
            )
        with pytest.raises(HandoffGrantError, match="max_rpm"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                max_rpm=0,
            )

    def test_rejects_invalid_data_classification(self) -> None:
        for bad_cls in ("top_secret", "standard"):
            with pytest.raises(HandoffGrantError, match="data_classification"):
                validate_grant_spec(
                    from_tenant_id="tenant-a",
                    to_tenant_id="tenant-b",
                    direction="sibling",
                    allowed_caller_agents=["agent-alpha"],
                    allowed_target_agents=["agent-beta"],
                    data_classification=bad_cls,
                )

    def test_non_phi_grant_with_allow_input_required_requires_closed_reply_schema(self) -> None:
        closed_input = {
            "type": "object",
            "properties": {"category": {"type": "string"}},
            "additionalProperties": False,
        }
        with pytest.raises(HandoffGrantError, match="reply_schema"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="non_phi",
                input_schema=closed_input,
                allow_input_required=True,
                reply_schema=None,
            )

    def test_non_phi_grant_rejects_missing_input_schema(self) -> None:
        with pytest.raises(HandoffGrantError, match="input_schema"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="non_phi",
                input_schema=None,
            )

    def test_non_phi_grant_requires_additional_properties_false_and_valid_json_schema(self) -> None:
        # Missing additionalProperties: false rejected for non_phi
        with pytest.raises(HandoffGrantError, match="additionalProperties"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="non_phi",
                input_schema={"type": "object", "properties": {"status": {"type": "string"}}},
            )

        # Invalid JSON Schema rejected
        with pytest.raises(HandoffGrantError, match="JSON Schema"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="non_phi",
                input_schema={"type": "not-a-valid-type", "additionalProperties": False},
            )

        # Closed Draft 2020-12 schema accepted
        valid_schema = {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": ["billing", "ops"]},
                "correlation_ref": {"type": "string", "format": "uuid"},
            },
            "required": ["category", "correlation_ref"],
            "additionalProperties": False,
        }
        spec = validate_grant_spec(
            from_tenant_id="tenant-a",
            to_tenant_id="tenant-b",
            direction="sibling",
            allowed_caller_agents=["agent-alpha"],
            allowed_target_agents=["agent-beta"],
            data_classification="non_phi",
            input_schema=valid_schema,
        )
        assert spec["input_schema"] == valid_schema

    def test_non_phi_schema_requires_object_root_and_recursive_additional_properties_false(
        self,
    ) -> None:
        base_kw: dict[str, Any] = {
            "from_tenant_id": "tenant-a",
            "to_tenant_id": "tenant-b",
            "direction": "sibling",
            "allowed_caller_agents": ["agent-alpha"],
            "allowed_target_agents": ["agent-beta"],
            "data_classification": "non_phi",
        }

        # 1) Non-object top-level schema rejected
        with pytest.raises(HandoffGrantError, match="type.*object"):
            validate_grant_spec(**base_kw, input_schema={"type": "string"})

        # 2) Nested object in properties without additionalProperties: false rejected
        with pytest.raises(HandoffGrantError, match="additionalProperties"):
            validate_grant_spec(
                **base_kw,
                input_schema={
                    "type": "object",
                    "properties": {
                        "meta": {"type": "object", "properties": {"k": {"type": "string"}}}
                    },
                    "additionalProperties": False,
                },
            )

        # 3) Nested object in items without additionalProperties: false rejected
        with pytest.raises(HandoffGrantError, match="additionalProperties"):
            validate_grant_spec(
                **base_kw,
                input_schema={
                    "type": "object",
                    "properties": {
                        "rows": {
                            "type": "array",
                            "items": {"type": "object", "properties": {"id": {"type": "string"}}},
                        }
                    },
                    "additionalProperties": False,
                },
            )

        # 4) Nested object in $defs without additionalProperties: false rejected
        with pytest.raises(HandoffGrantError, match="additionalProperties"):
            validate_grant_spec(
                **base_kw,
                input_schema={
                    "type": "object",
                    "$defs": {
                        "entry": {"type": "object", "properties": {"code": {"type": "string"}}}
                    },
                    "properties": {"item": {"$ref": "#/$defs/entry"}},
                    "additionalProperties": False,
                },
            )

        # 5) Nested object in anyOf / oneOf without additionalProperties: false rejected
        for combiner in ("anyOf", "oneOf"):
            with pytest.raises(HandoffGrantError, match="additionalProperties"):
                validate_grant_spec(
                    **base_kw,
                    input_schema={
                        "type": "object",
                        "properties": {
                            "choice": {
                                combiner: [
                                    {"type": "object", "properties": {"a": {"type": "string"}}},
                                    {"type": "null"},
                                ]
                            }
                        },
                        "additionalProperties": False,
                    },
                )

        # 6) Fully closed nested schema accepted
        closed_nested = {
            "type": "object",
            "$defs": {
                "entry": {
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "additionalProperties": False,
                }
            },
            "properties": {
                "meta": {
                    "type": "object",
                    "properties": {"k": {"type": "string"}},
                    "additionalProperties": False,
                },
                "rows": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/entry"},
                },
                "choice": {
                    "oneOf": [
                        {
                            "type": "object",
                            "properties": {"a": {"type": "string"}},
                            "additionalProperties": False,
                        },
                        {"type": "null"},
                    ]
                },
            },
            "additionalProperties": False,
        }
        spec = validate_grant_spec(**base_kw, input_schema=closed_nested)
        assert spec["input_schema"] == closed_nested


class TestTopologyValidation:
    @staticmethod
    def _ancestry_map() -> dict[str, list[str]]:
        # tenant-root
        #   ├── tenant-a
        #   │     └── tenant-a1
        #   └── tenant-b
        # other-root
        return {
            "tenant-root": ["tenant-root"],
            "tenant-a": ["tenant-a", "tenant-root"],
            "tenant-a1": ["tenant-a1", "tenant-a", "tenant-root"],
            "tenant-b": ["tenant-b", "tenant-root"],
            "other-root": ["other-root"],
        }

    def test_valid_topologies_pass(self) -> None:
        anc = self._ancestry_map()
        cur = MagicMock()
        with patch("robothor.a2a.grants.tenant_ancestry", side_effect=lambda _c, t: anc.get(t, [])):
            assert validate_topology(cur, "tenant-root", "tenant-a", "parent_to_child") == {
                "tenant-root"
            }
            assert validate_topology(cur, "tenant-root", "tenant-a1", "parent_to_child") == {
                "tenant-root"
            }
            assert validate_topology(cur, "tenant-a", "tenant-root", "child_to_parent") == {
                "tenant-root"
            }
            assert validate_topology(cur, "tenant-a", "tenant-b", "sibling") == {"tenant-root"}

    def test_invalid_topologies_are_rejected(self) -> None:
        anc = self._ancestry_map()
        cur = MagicMock()
        with patch("robothor.a2a.grants.tenant_ancestry", side_effect=lambda _c, t: anc.get(t, [])):
            # Reversed parent_to_child
            with pytest.raises(HandoffGrantError):
                validate_topology(cur, "tenant-a", "tenant-root", "parent_to_child")
            # Reversed child_to_parent
            with pytest.raises(HandoffGrantError):
                validate_topology(cur, "tenant-root", "tenant-a", "child_to_parent")
            # Different direct parents are not siblings
            with pytest.raises(HandoffGrantError):
                validate_topology(cur, "tenant-a1", "tenant-b", "sibling")
            # Two roots are not siblings (no shared non-null parent)
            with pytest.raises(HandoffGrantError):
                validate_topology(cur, "tenant-root", "other-root", "sibling")
            # Unknown tenant
            with pytest.raises(HandoffGrantError):
                validate_topology(cur, "tenant-a", "nonexistent", "sibling")

    def test_upsert_requires_root_shell(self) -> None:
        anc = self._ancestry_map()
        cur = MagicMock()
        conn = MagicMock()
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)
        conn.cursor.return_value.__enter__ = MagicMock(return_value=cur)
        conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with (
            patch("robothor.a2a.grants.get_connection", return_value=conn),
            patch("robothor.a2a.grants.tenant_ancestry", side_effect=lambda _c, t: anc.get(t, [])),
            patch("robothor.tenancy.root_shell.shell_tenant", return_value="tenant-a"),
            pytest.raises(HandoffGrantError, match="root shell"),
        ):
            upsert_handoff_grant(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-root",
                direction="child_to_parent",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="non_phi",
                input_schema={
                    "type": "object",
                    "properties": {"ref": {"type": "string"}},
                    "additionalProperties": False,
                },
            )


class TestEvaluateHandoff:
    def test_deny_by_default_when_no_grant(self) -> None:
        with patch("robothor.a2a.grants.get_active_grant", return_value=None):
            decision = evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-b",
                caller_agent="agent-alpha",
                target_agent="agent-beta",
            )
        assert decision.allowed is False
        assert "grant" in decision.reason.lower()
        assert decision.grant is None

    def test_checks_caller_target_skill_attestations_and_unattended(self) -> None:
        grant = _make_grant(
            allowed_caller_agents=("agent-alpha",),
            allowed_target_agents=("agent-beta",),
            allowed_skills=("triage",),
            required_attestations=("baa", "soc2"),
            allow_unattended=False,
        )

        # Wrong caller
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-other",
            target_agent="agent-beta",
            skill_id="triage",
            presented_attestations=("baa", "soc2"),
            attended=True,
            grant=grant,
        )
        assert d.allowed is False

        # Wrong target
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-gamma",
            skill_id="triage",
            presented_attestations=("baa", "soc2"),
            attended=True,
            grant=grant,
        )
        assert d.allowed is False

        # Disallowed or missing skill when allowed_skills non-empty
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id="billing",
            presented_attestations=("baa", "soc2"),
            attended=True,
            grant=grant,
        )
        assert d.allowed is False

        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id=None,
            presented_attestations=("baa", "soc2"),
            attended=True,
            grant=grant,
        )
        assert d.allowed is False

        # Missing attestation
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id="triage",
            presented_attestations=("baa",),
            attended=True,
            grant=grant,
        )
        assert d.allowed is False
        assert "soc2" in d.reason

        # Unattended denied when allow_unattended=False
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id="triage",
            presented_attestations=("baa", "soc2"),
            attended=False,
            grant=grant,
        )
        assert d.allowed is False
        assert "unattended" in d.reason.lower()

        # Everything satisfied
        allowed, reason, matched = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id="triage",
            presented_attestations=("baa", "soc2", "extra"),
            attended=True,
            grant=grant,
        )
        assert allowed is True
        assert reason == "allowed"
        assert matched == grant

    def test_unattended_parent_to_child_requires_both_child_data_access_and_allow_unattended(
        self,
    ) -> None:
        grant = _make_grant(
            from_tenant_id="tenant-root",
            to_tenant_id="tenant-a",
            direction="parent_to_child",
            allow_unattended=True,
        )

        # child_data_access=False -> DENIED even with allow_unattended=True
        denied = evaluate_handoff(
            from_tenant="tenant-root",
            to_tenant="tenant-a",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=False,
            grant=grant,
            child_data_access_checker=lambda _t: False,
        )
        assert denied.allowed is False
        assert "child_data_access" in denied.reason

        # Both True -> ALLOWED
        ok = evaluate_handoff(
            from_tenant="tenant-root",
            to_tenant="tenant-a",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=False,
            grant=grant,
            child_data_access_checker=lambda _t: True,
        )
        assert ok.allowed is True

        # Attended parent_to_child does NOT require child_data_access
        attended_ok = evaluate_handoff(
            from_tenant="tenant-root",
            to_tenant="tenant-a",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=_make_grant(
                from_tenant_id="tenant-root",
                to_tenant_id="tenant-a",
                direction="parent_to_child",
                allow_unattended=False,
            ),
            child_data_access_checker=lambda _t: False,
        )
        assert attended_ok.allowed is True

    def test_strict_data_classification_enforcement(self) -> None:
        closed_schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        }
        non_phi_grant = _make_grant(
            data_classification="non_phi",
            input_schema=closed_schema,
        )

        # Explicit phi message refused on non_phi grant
        d_phi = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification="phi",
        )
        assert d_phi.allowed is False
        assert "classification" in d_phi.reason.lower()

        # Undeclared message from a PHI-flagged tenant refused on non_phi grant
        d_unmarked_regulated = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification=None,
            source_tenant_phi=True,
            has_structured_data=True,
            has_free_text=False,
            data_payloads=[{"ok": True}],
        )
        assert d_unmarked_regulated.allowed is False

        # Undeclared free-text refused on non_phi grant
        d_freetext = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification=None,
            has_free_text=True,
            has_structured_data=False,
        )
        assert d_freetext.allowed is False

        # Structured data-only payload from non-PHI tenant allowed on non_phi grant
        d_struct = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification=None,
            source_tenant_phi=False,
            has_free_text=False,
            has_structured_data=True,
            data_payloads=[{"ok": True}],
        )
        assert d_struct.allowed is True

        # Free-text refused on non_phi grant even when caller claims dataClassification=non_phi
        d_labeled_text = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification="non_phi",
            source_tenant_phi=True,
            has_free_text=True,
            has_structured_data=False,
        )
        assert d_labeled_text.allowed is False
        assert "non_phi_structured_data_only" in d_labeled_text.reason

        # Structured data-only payload with explicit non_phi declaration allowed from regulated tenant
        d_explicit = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=non_phi_grant,
            message_classification="non_phi",
            source_tenant_phi=True,
            has_free_text=False,
            has_structured_data=True,
            data_payloads=[{"ok": True}],
        )
        assert d_explicit.allowed is True

        # phi grant allows phi messages
        phi_grant = _make_grant(data_classification="phi", required_attestations=("baa",))
        d_phi_ok = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            presented_attestations=("baa",),
            grant=phi_grant,
            message_classification="phi",
        )
        assert d_phi_ok.allowed is True

    def test_evaluate_handoff_fails_closed_when_non_phi_grant_has_no_input_schema(self) -> None:
        schemaless_grant = _make_grant(data_classification="non_phi", input_schema=None)
        decision = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=schemaless_grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"count": 1}],
        )
        assert decision.allowed is False
        assert decision.reason.startswith("non_phi_schema_required:")

    def test_evaluate_handoff_rejects_legacy_standard_classification_at_runtime(self) -> None:
        legacy_grant = _make_grant(data_classification="standard")
        decision = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=legacy_grant,
        )
        assert decision.allowed is False
        assert "data_classification" in decision.reason

    def test_phi_grant_touching_regulated_tenant_requires_baa_on_create_and_evaluate(self) -> None:
        anc = {
            "tenant-root": ["tenant-root"],
            "tenant-a": ["tenant-a", "tenant-root"],
            "tenant-b": ["tenant-b", "tenant-root"],
        }

        def _fake_conn_with_settings(settings_by_tenant: dict[str, Any]) -> Any:
            cur = MagicMock()
            last_tid: list[str] = []

            def _exec(sql: str, params: tuple[Any, ...] = ()) -> None:
                if "FROM crm_tenants" in sql and params:
                    last_tid.clear()
                    last_tid.append(str(params[0]))

            def _fetchone() -> dict[str, Any] | None:
                if last_tid and last_tid[0] in settings_by_tenant:
                    return {"settings": settings_by_tenant[last_tid[0]]}
                return None

            cur.execute.side_effect = _exec
            cur.fetchone.side_effect = _fetchone
            conn = MagicMock()
            conn.__enter__ = MagicMock(return_value=conn)
            conn.__exit__ = MagicMock(return_value=False)
            conn.cursor.return_value.__enter__ = MagicMock(return_value=cur)
            conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
            return conn

        # 1) Creating a phi grant touching a contains_phi tenant without 'baa' MUST fail
        conn_phi_target = _fake_conn_with_settings(
            {"tenant-a": {"contains_phi": False}, "tenant-b": {"contains_phi": True}}
        )
        with (
            patch("robothor.a2a.grants.get_connection", return_value=conn_phi_target),
            patch("robothor.a2a.grants.tenant_ancestry", side_effect=lambda _c, t: anc.get(t, [])),
            patch("robothor.tenancy.root_shell.shell_tenant", return_value="tenant-root"),
            pytest.raises(HandoffGrantError, match="baa"),
        ):
            upsert_handoff_grant(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="phi",
                required_attestations=(),
            )

        # 2) Runtime evaluate_handoff denies phi grant lacking 'baa' when source OR target is PHI
        phi_no_baa = _make_grant(data_classification="phi", required_attestations=())
        d_src = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=phi_no_baa,
            source_tenant_phi=True,
            target_tenant_phi=False,
        )
        assert d_src.allowed is False
        assert d_src.reason.startswith("phi_grant_requires_baa_attestation")

        d_dst = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=phi_no_baa,
            source_tenant_phi=False,
            target_tenant_phi=True,
        )
        assert d_dst.allowed is False
        assert d_dst.reason.startswith("phi_grant_requires_baa_attestation")

        # 3) With 'baa' in required_attestations and presented_attestations -> allowed
        phi_with_baa = _make_grant(data_classification="phi", required_attestations=("baa",))
        d_ok = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            presented_attestations=("baa",),
            grant=phi_with_baa,
            source_tenant_phi=False,
            target_tenant_phi=True,
        )
        assert d_ok.allowed is True

    def test_non_phi_reply_always_requires_reply_schema_even_if_allow_input_required_true(
        self,
    ) -> None:
        grant = _make_grant(
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "properties": {"ref": {"type": "string"}},
                "additionalProperties": False,
            },
            reply_schema=None,
            allow_input_required=True,
        )
        d = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"ok": True}],
            is_reply=True,
        )
        assert d.allowed is False
        assert d.reason.startswith("non_phi_replies_disabled")

    def test_non_phi_pinned_input_and_reply_schema_enforcement(self) -> None:
        input_schema = {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": ["billing", "ops"]},
                "correlation_ref": {"type": "string", "format": "uuid"},
            },
            "required": ["category", "correlation_ref"],
            "additionalProperties": False,
        }
        reply_schema = {
            "type": "object",
            "properties": {"decision": {"type": "string", "enum": ["approve", "reject"]}},
            "required": ["decision"],
            "additionalProperties": False,
        }
        grant = _make_grant(
            data_classification="non_phi",
            input_schema=input_schema,
            reply_schema=None,
            allow_input_required=False,
        )
        valid_uuid = "11111111-1111-4111-8111-111111111111"

        # Valid structured payload accepted
        ok = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"category": "billing", "correlation_ref": valid_uuid}],
        )
        assert ok.allowed is True

        # Unknown / free-text smuggled field rejected
        smuggled = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[
                {
                    "category": "billing",
                    "correlation_ref": valid_uuid,
                    "notes": "Alice Smith 1980-01-01",
                }
            ],
        )
        assert smuggled.allowed is False
        assert smuggled.reason.startswith("non_phi_schema_violation:")

        # Invalid enum rejected
        bad_enum = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"category": "other", "correlation_ref": valid_uuid}],
        )
        assert bad_enum.allowed is False
        assert bad_enum.reason.startswith("non_phi_schema_violation:")

        # Non-UUID correlation_ref rejected
        bad_uuid = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"category": "ops", "correlation_ref": "not-a-uuid"}],
        )
        assert bad_uuid.allowed is False
        assert bad_uuid.reason.startswith("non_phi_schema_violation:")

        # Reply rejected when allow_input_required=False and reply_schema=None
        reply_disabled = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"decision": "approve"}],
            is_reply=True,
        )
        assert reply_disabled.allowed is False
        assert reply_disabled.reason.startswith("non_phi_replies_disabled:")

        # Reply validated against reply_schema when configured
        grant_with_reply = _make_grant(
            data_classification="non_phi",
            input_schema=input_schema,
            reply_schema=reply_schema,
            allow_input_required=True,
        )
        assert evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant_with_reply,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"decision": "approve"}],
            is_reply=True,
        ).allowed
        bad_reply = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant_with_reply,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"decision": "approve", "notes": "extra"}],
            is_reply=True,
        )
        assert bad_reply.allowed is False
        assert bad_reply.reason.startswith("non_phi_schema_violation:")

    def test_phi_grants_enforce_pinned_input_and_reply_schemas(self) -> None:
        input_schema = {
            "type": "object",
            "properties": {"count": {"type": "integer", "minimum": 1}},
            "required": ["count"],
            "additionalProperties": False,
        }
        reply_schema = {
            "type": "object",
            "properties": {"ack": {"type": "boolean"}},
            "required": ["ack"],
            "additionalProperties": False,
        }
        phi_grant = _make_grant(
            data_classification="phi",
            required_attestations=("baa",),
            input_schema=input_schema,
            reply_schema=reply_schema,
            allow_input_required=True,
        )

        # Invalid data part rejected on phi grant with schema_violation
        bad = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_structured_data=True,
            data_payloads=[{"count": "wrong-type"}],
        )
        assert bad.allowed is False
        assert bad.reason.startswith("schema_violation:")

        # Zero data parts rejected when input_schema is pinned
        no_data = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_free_text=True,
            has_structured_data=False,
            data_payloads=[],
        )
        assert no_data.allowed is False
        assert no_data.reason.startswith("schema_violation:")

        # Valid data part accepted on phi grant
        good = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_structured_data=True,
            data_payloads=[{"count": 5}],
        )
        assert good.allowed is True

        # Reply schema also enforced on phi grant
        bad_rep = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_structured_data=True,
            data_payloads=[{"ack": "yes"}],
            is_reply=True,
        )
        assert bad_rep.allowed is False
        assert bad_rep.reason.startswith("schema_violation:")

        good_rep = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_structured_data=True,
            data_payloads=[{"ack": True}],
            is_reply=True,
        )
        assert good_rep.allowed is True

    def test_allow_input_required_false_blocks_replies_even_with_reply_schema(self) -> None:
        reply_schema = {
            "type": "object",
            "properties": {"ack": {"type": "boolean"}},
            "required": ["ack"],
            "additionalProperties": False,
        }
        non_phi_grant = _make_grant(
            data_classification="non_phi",
            input_schema=reply_schema,
            reply_schema=reply_schema,
            allow_input_required=False,
        )
        res_non_phi = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=(),
            attended=True,
            grant=non_phi_grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"ack": True}],
            is_reply=True,
        )
        assert res_non_phi.allowed is False
        assert res_non_phi.reason.startswith("non_phi_replies_disabled:")

        phi_grant = _make_grant(
            data_classification="phi",
            required_attestations=("baa",),
            reply_schema=reply_schema,
            allow_input_required=False,
        )
        res_phi = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            presented_attestations=("baa",),
            attended=True,
            grant=phi_grant,
            has_structured_data=True,
            data_payloads=[{"ack": True}],
            is_reply=True,
        )
        assert res_phi.allowed is False
        assert res_phi.reason.startswith("replies_disabled:")

    def test_non_phi_empty_allowed_skills_rejects_arbitrary_skill_id(self) -> None:
        closed_schema = {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
            "additionalProperties": False,
        }
        grant = _make_grant(
            data_classification="non_phi",
            allowed_skills=(),
            input_schema=closed_schema,
        )
        blocked = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            skill_id="Patient Alice Smith DOB 1980-01-01",
            presented_attestations=(),
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"ref": "r-1"}],
        )
        assert blocked.allowed is False
        assert blocked.reason.startswith("non_phi_skill_not_allowlisted:")

    def test_sliding_window_rpm_rate_limiter(self) -> None:
        grant = _make_grant(max_rpm=2)
        now = [1000.0]

        with patch("robothor.a2a.grants._monotonic", side_effect=lambda: now[0]):
            assert evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-root",
                caller_agent="agent-alpha",
                target_agent="agent-beta",
                attended=True,
                grant=grant,
            ).allowed
            now[0] = 1010.0
            assert evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-root",
                caller_agent="agent-alpha",
                target_agent="agent-beta",
                attended=True,
                grant=grant,
            ).allowed
            now[0] = 1020.0
            limited = evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-root",
                caller_agent="agent-alpha",
                target_agent="agent-beta",
                attended=True,
                grant=grant,
            )
            assert limited.allowed is False
            assert "rate limit" in limited.reason.lower()

            # Advance past the 60s window for the first call
            now[0] = 1061.0
            assert evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-root",
                caller_agent="agent-alpha",
                target_agent="agent-beta",
                attended=True,
                grant=grant,
            ).allowed

    def test_schema_violation_reason_never_echoes_untrusted_values_or_keys(self) -> None:
        """Rejected payload values and smuggled keys must never leak into reason / audit_log."""
        grant = _make_grant(
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "correlation_ref"],
                "properties": {
                    "category": {"type": "string", "enum": ["billing", "platform"]},
                    "correlation_ref": {"type": "string", "format": "uuid"},
                },
            },
        )
        valid_uuid = "11111111-2222-4333-8444-555555555555"

        # Bad enum value must not appear in reason
        bad_enum = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"category": "SENSITIVE_ENUM_VALUE_999", "correlation_ref": valid_uuid}],
        )
        assert bad_enum.allowed is False
        assert bad_enum.reason.startswith("non_phi_schema_violation:")
        assert "SENSITIVE_ENUM_VALUE_999" not in bad_enum.reason
        assert "properties.category.enum" in bad_enum.reason

        # Bad UUID value must not appear in reason
        bad_uuid = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[{"category": "billing", "correlation_ref": "SENSITIVE_UUID_VALUE_777"}],
        )
        assert bad_uuid.allowed is False
        assert bad_uuid.reason.startswith("non_phi_schema_violation:")
        assert "SENSITIVE_UUID_VALUE_777" not in bad_uuid.reason
        assert "properties.correlation_ref.format" in bad_uuid.reason

        # Smuggled extra key and its value must not appear in reason
        smuggled_key = evaluate_handoff(
            from_tenant="tenant-a",
            to_tenant="tenant-root",
            caller_agent="agent-alpha",
            target_agent="agent-beta",
            attended=True,
            grant=grant,
            message_classification="non_phi",
            has_structured_data=True,
            data_payloads=[
                {
                    "category": "billing",
                    "correlation_ref": valid_uuid,
                    "SENSITIVE_KEY_888": "SENSITIVE_VAL_888",
                }
            ],
        )
        assert smuggled_key.allowed is False
        assert smuggled_key.reason.startswith("non_phi_schema_violation:")
        assert "SENSITIVE_KEY_888" not in smuggled_key.reason
        assert "SENSITIVE_VAL_888" not in smuggled_key.reason
        assert "additionalProperties" in smuggled_key.reason
