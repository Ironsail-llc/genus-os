"""A group fact must never fall through to the tenant-wide read path."""

from dataclasses import replace

import pytest

from robothor.memory.contracts import (
    AuthorityLevel,
    EvidenceItem,
    MemoryKind,
    ScopeContext,
    TrustClass,
    VisibilityTier,
)


def item(visibility: VisibilityTier) -> EvidenceItem:
    return EvidenceItem(
        id="e1",
        text="A standing desk is available in the design studio.",
        kind=MemoryKind.SEMANTIC,
        source_ref="note:1",
        authority=AuthorityLevel.VERIFIED_FACT,
        trust_class=TrustClass.VERIFIED_USER,
        visibility=visibility,
        tenant_id="test-tenant",
        workspace_id="studio",
        org_scope="design",
    )


@pytest.mark.parametrize(
    "kind", [MemoryKind.EPISODIC, MemoryKind.WORKING, MemoryKind.VERBATIM, MemoryKind.PROSPECTIVE]
)
def test_grant_never_entitles_private_history(kind):
    source = replace(item(VisibilityTier.CROSS_PRODUCT), kind=kind)
    scope = ScopeContext(
        tenant_id=source.tenant_id,
        allowed_visibilities=frozenset({source.visibility}),
        verified_grants=frozenset(
            {"memory:cross_product:tenant:test-tenant", "memory:share:test-tenant:e1"}
        ),
    )
    assert not scope.authorize(source)


def test_boundary_and_bulk_read_do_not_allow_a_second_unshared_item():
    source = replace(
        item(VisibilityTier.CROSS_PRODUCT), metadata={"required_grant": "product:read"}
    )
    scope = ScopeContext(
        tenant_id="receiving",
        allowed_visibilities=frozenset({source.visibility}),
        verified_grants=frozenset(
            {
                "memory:cross_product:tenant:test-tenant",
                "product:read",
                "memory:share:test-tenant:e1",
            }
        ),
    )
    assert scope.authorize(source)
    assert not scope.authorize(replace(source, id="e2"))
    assert not scope.authorize(replace(source, id=""))


def test_product_sharing_needs_verified_current_facts_or_approved_procedures():
    source = item(VisibilityTier.CROSS_PRODUCT)
    scope = ScopeContext(
        tenant_id=source.tenant_id,
        allowed_visibilities=frozenset({source.visibility}),
        verified_grants=frozenset(
            {"memory:cross_product:tenant:test-tenant", "memory:share:test-tenant:e1"}
        ),
    )
    procedure = replace(
        source,
        kind=MemoryKind.PROCEDURAL,
        authority=AuthorityLevel.PROCEDURAL_VALIDATED,
        metadata={"procedure_status": "promoted"},
    )
    assert scope.authorize(source)
    assert scope.authorize(procedure)
    for rejected in (
        replace(source, trust_class=TrustClass.DERIVED_SUMMARY),
        replace(source, trust_class=TrustClass.EXTERNAL_UNTRUSTED),
        replace(source, authority=AuthorityLevel.ASSISTANT_INFERENCE),
        replace(source, forgotten=True),
        replace(source, superseded_by="other"),
        replace(source, conflicts=["other"]),
        replace(procedure, metadata={}),
        replace(procedure, metadata={"procedure_status": "candidate"}),
        replace(procedure, authority=AuthorityLevel.ASSISTANT_INFERENCE),
    ):
        assert not scope.authorize(rejected), rejected
