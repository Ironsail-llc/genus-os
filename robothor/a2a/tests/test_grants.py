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
        "data_classification": "standard",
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

        manifest = (REPO_ROOT / "robothor" / "migrations" / "manifest.txt").read_text().splitlines()
        assert "crm/203_tenant_handoff_grants.sql" in [line.strip() for line in manifest]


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
        with pytest.raises(HandoffGrantError, match="data_classification"):
            validate_grant_spec(
                from_tenant_id="tenant-a",
                to_tenant_id="tenant-b",
                direction="sibling",
                allowed_caller_agents=["agent-alpha"],
                allowed_target_agents=["agent-beta"],
                data_classification="top_secret",
            )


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
        non_phi_grant = _make_grant(data_classification="non_phi")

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
