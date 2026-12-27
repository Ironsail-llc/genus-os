"""Cross-product reads require an explicit boundary grant as well as item grants."""

from robothor.memory.contracts import (
    AuthorityLevel,
    EvidenceItem,
    MemoryKind,
    ScopeContext,
    TrustClass,
    VisibilityTier,
)


def test_same_tenant_cross_product_needs_boundary_and_item_grants() -> None:
    item = EvidenceItem(
        id="shared-1",
        kind=MemoryKind.SEMANTIC,
        text="Shared operational procedure",
        source_ref="product:procedure",
        authority=AuthorityLevel.VERIFIED_FACT,
        trust_class=TrustClass.AUTHORITATIVE_TOOL,
        visibility=VisibilityTier.CROSS_PRODUCT,
        tenant_id="tenant-a",
        metadata={"required_grant": "procedure:read"},
    )

    def scope(grants: frozenset[str]) -> ScopeContext:
        return ScopeContext(
            tenant_id="tenant-a",
            allowed_visibilities=frozenset({VisibilityTier.CROSS_PRODUCT}),
            verified_grants=grants,
        )

    assert not scope(frozenset({"procedure:read"})).authorize(item)
    assert not scope(frozenset({"memory:cross_product:tenant:tenant-a"})).authorize(item)
    assert not scope(
        frozenset({"memory:cross_product:tenant:tenant-a", "procedure:read"})
    ).authorize(item)
    assert scope(
        frozenset(
            {
                "memory:cross_product:tenant:tenant-a",
                "procedure:read",
                "memory:share:tenant-a:shared-1",
            }
        )
    ).authorize(item)
