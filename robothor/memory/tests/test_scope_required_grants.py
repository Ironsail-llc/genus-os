"""Malformed item-level grants must fail closed for local and plugin memory."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from robothor.memory.contracts import (
    AuthorityLevel,
    EvidenceItem,
    MemoryKind,
    ScopeContext,
    TrustClass,
    VisibilityTier,
)


def _item(metadata: dict) -> EvidenceItem:
    return EvidenceItem(
        id="plug:claim-1",
        kind=MemoryKind.SEMANTIC,
        text="The shared service office is in Veyton.",
        source_ref="plugin:synthetic",
        authority=AuthorityLevel.VERIFIED_FACT,
        trust_class=TrustClass.AUTHORITATIVE_TOOL,
        visibility=VisibilityTier.ORGANIZATION,
        tenant_id="tenant-a",
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        metadata=metadata,
    )


def _scope() -> ScopeContext:
    return ScopeContext(
        tenant_id="tenant-a",
        allowed_visibilities=frozenset({VisibilityTier.ORGANIZATION}),
        verified_grants=frozenset({"org:allowed"}),
    )


@pytest.mark.parametrize(
    "metadata",
    [
        {"required_grant": 42},
        {"required_grant": ""},
        {"required_grants": "org:allowed"},
        {"required_grants": 42},
        {"required_grants": ["org:allowed", None]},
        {"required_grants": ["org:allowed", {"grant": "org:secret"}]},
        {"required_grants": ["org:allowed", ""]},
    ],
)
def test_malformed_required_grants_fail_closed(metadata: dict) -> None:
    assert _scope().authorize(_item(metadata)) is False


def test_valid_required_grant_forms_remain_readable() -> None:
    assert _scope().authorize(_item({"required_grant": "org:allowed"}))
    assert _scope().authorize(_item({"required_grants": ["org:allowed"]}))
    assert _scope().authorize(_item({}))
