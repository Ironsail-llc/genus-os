"""Narrowed scopes and verified plugin payloads at the memory boundary."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from robothor.memory.contracts import (
    AuthorityLevel,
    EvidenceItem,
    MemoryKind,
    ScopeContext,
    TrustClass,
    VisibilityTier,
    adapt_plugin_provider,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _scope() -> ScopeContext:
    return ScopeContext(
        tenant_id="local",
        agent_id="agent-a",
        actor_id="actor-a",
        workspace_id="workspace-a",
        org_scope="org-a",
        now=NOW,
        allowed_visibilities=frozenset(VisibilityTier),
        verified_grants=frozenset(
            {
                "workspace:workspace-a",
                "memory:cross_product:tenant:remote",
                "memory:share:remote:record-1",
            }
        ),
    )


def _record() -> EvidenceItem:
    return EvidenceItem(
        id="record-1",
        kind=MemoryKind.SEMANTIC,
        text="The dispatch office is in the north building.",
        source_ref="catalog:1",
        tenant_id="remote",
        authority=AuthorityLevel.VERIFIED_FACT,
        trust_class=TrustClass.AUTHORITATIVE_TOOL,
        visibility=VisibilityTier.CROSS_PRODUCT,
    )


@pytest.mark.parametrize("requested", [frozenset(), frozenset({VisibilityTier.PRIVATE_PERSON})])
def test_empty_delegated_intersection_cannot_become_organization(requested):
    child = _scope().for_subagent("agent-b", allowed_visibilities=requested)
    assert child.allowed_visibilities == frozenset()
    assert not child.authorize(
        replace(_record(), tenant_id="local", visibility=VisibilityTier.ORGANIZATION)
    )


def test_workspace_grant_cannot_bypass_explicit_delegation_boundary():
    parent = _scope()
    options = {
        "allowed_visibilities": frozenset({VisibilityTier.WORKSPACE}),
        "verified_grants": parent.verified_grants,
    }
    row = replace(
        _record(),
        tenant_id="local",
        visibility=VisibilityTier.WORKSPACE,
        workspace_id="workspace-a",
    )
    child = parent.for_subagent("agent-b", inherit_workspace=False, **options)
    assert not child.authorize(row)
    assert "workspace:workspace-a" not in child.verified_grants
    assert parent.for_subagent("agent-b", inherit_workspace=True, **options).authorize(row)


@pytest.mark.parametrize("agent", ["", " ", "agent-a"])
def test_invalid_delegated_principal_cannot_read_parent_agent(agent):
    with pytest.raises(ValueError):
        _scope().for_subagent(agent)


@pytest.mark.parametrize(
    "field", ["agent_id", "actor_id", "tenant_id", "workspace_id", "org_scope"]
)
@pytest.mark.parametrize("value", ["", "   ", " padded ", "embedded\nline"])
def test_malformed_identifiers_do_not_authorize_by_equality(field, value):
    visibility, owner_key = {
        "agent_id": (VisibilityTier.PRIVATE_AGENT, "owner_agent_id"),
        "actor_id": (VisibilityTier.PRIVATE_PERSON, "owner_actor_id"),
        "tenant_id": (VisibilityTier.ORGANIZATION, "tenant_id"),
        "workspace_id": (VisibilityTier.WORKSPACE, "workspace_id"),
        "org_scope": (VisibilityTier.ORGANIZATION, "org_scope"),
    }[field]
    scope = replace(_scope(), **{field: value})
    row = replace(_record(), tenant_id="local", visibility=visibility)
    assert not scope.authorize(replace(row, **{owner_key: value}))


@pytest.mark.parametrize(
    "changes",
    [
        {"trust_class": None},
        {"trust_class": "unknown"},
        {"authority": 999},
        {"visibility": "cross_product"},
        {"kind": "semantic"},
        {"valid_to": "tomorrow"},
        {"valid_to": NOW},
        {"id": []},
        {"forgotten": None},
        {"conflicts": None},
    ],
)
def test_only_typed_current_records_can_cross_a_product_boundary(changes):
    assert _scope().authorize(_record())
    assert not _scope().authorize(replace(_record(), **changes))


def _adapter(items, receipt):
    async def search(_query, _scope, _limit):
        return {"reauth_status": "verified", "items": items}

    async def invalidate(*_args, **_kwargs):
        return receipt

    adapted = adapt_plugin_provider("catalog", {"scoped_search": search, "invalidate": invalidate})
    assert adapted is not None
    return adapted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"confidence": float("nan")},
        {"confidence": 2},
        {"score": float("inf")},
        {"score": "invalid"},
        {"score": True},
        {"source_ref": ""},
        {"text": None},
        {"id": []},
        {"valid_from": "yesterday"},
        {"valid_from": NOW + timedelta(days=1)},
    ],
)
async def test_malformed_provider_row_does_not_hide_later_verified_row(changes):
    valid = _record()
    result = await _adapter([replace(valid, **changes), valid], True).search("dispatch", _scope())
    assert len(result) == 1
    assert result[0] == replace(valid, metadata={"provider": "catalog"})
    assert valid.metadata == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [True, False, None, 1, "failed", {"ok": False}, {"ok": True}])
async def test_only_explicit_boolean_success_acknowledges_invalidation(receipt):
    adapter = _adapter([], receipt)
    result = await adapter.invalidate("1", tenant_id="local", reason="withdrawn", action="forget")
    assert result is (receipt is True)


def test_unverified_object_provider_cannot_skip_the_scoped_plugin_receipt():
    class Provider:
        provider_name = "catalog"
        target_name = "catalog"

        async def search(self, query, scope, *, limit=10):
            return [_record()]

        async def invalidate(self, target_id, **kwargs):
            return True

    assert adapt_plugin_provider("catalog", Provider()) is None


@pytest.mark.parametrize(
    "field,value",
    [
        (
            "verified_grants",
            "memory:share:remote:record-12 memory:cross_product:tenant:remote-other",
        ),
        ("verified_grants", {"memory:share:remote:record-1", "memory:cross_product:tenant:remote"}),
        ("allowed_visibilities", "cross_product"),
        (
            "verified_grants",
            frozenset({"memory:share:remote:record-1", "memory:cross_product:tenant:remote", 42}),
        ),
    ],
)
def test_runtime_scope_requires_exact_immutable_grants_and_tiers(field, value):
    malformed = replace(_scope(), **{field: value})
    assert not malformed.authorize(_record())


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["denied_grant_revoked", "unknown", True, None])
async def test_explicit_grants_still_need_live_verification(status):
    async def search(_query, _scope, _limit):
        return {"reauth_status": status, "items": [_record()]}

    provider = adapt_plugin_provider(
        "catalog", {"scoped_search": search, "invalidate": lambda *args: True}
    )
    assert provider is not None
    assert await provider.search("desk", _scope()) == []


def test_a_bare_item_grant_is_ambiguous_and_always_denied():
    legacy = replace(
        _scope(),
        verified_grants=frozenset(
            {"cross_product:remote", "cross_product:another", "share:record-1"}
        ),
    )
    assert not legacy.authorize(_record())
    assert not legacy.authorize(replace(_record(), tenant_id="another"))


def test_cross_product_grants_bind_the_exact_source_tuple():
    scope = replace(
        _scope(),
        verified_grants=frozenset(
            {
                "memory:cross_product:tenant:remote",
                "memory:cross_product:tenant:another",
                "memory:share:remote:record-1",
            }
        ),
    )
    assert scope.authorize(_record())
    assert not scope.authorize(replace(_record(), tenant_id="another"))
    assert not scope.authorize(replace(_record(), id="record-2"))
    assert not scope.authorize_mutation(_record())


def test_organization_grant_cannot_become_a_different_tenant_or_organization():
    scope = replace(
        _scope(),
        verified_grants=frozenset(
            {
                "memory:cross_product:org:remote:design",
                *{f"memory:share:{tenant}:record-1" for tenant in ("remote", "another", "design")},
            }
        ),
    )
    row = replace(_record(), org_scope="design")
    assert scope.authorize(row)
    assert not scope.authorize(replace(row, tenant_id="another"))
    assert not scope.authorize(replace(row, tenant_id="design", org_scope=None))
    assert not scope.authorize(replace(row, org_scope=None))
    assert not scope.authorize(replace(row, org_scope="billing"))


def test_opaque_grant_components_cannot_change_the_tuple_boundary():
    from robothor.memory.contracts import cross_product_grant, share_grant

    assert share_grant("a:b", "c") == "memory:share:a%3Ab:c"
    assert share_grant("a:b", "c") != share_grant("a", "b:c")
    assert share_grant("a:b", "c") != share_grant("a%3Ab", "c")
    assert cross_product_grant("a:org:b") != cross_product_grant("a", org_scope="b")
    grants = frozenset(
        {cross_product_grant("a:b"), cross_product_grant("a"), share_grant("a:b", "c")}
    )
    scope = replace(_scope(), verified_grants=grants)
    assert scope.authorize(replace(_record(), tenant_id="a:b", id="c"))
    assert not scope.authorize(replace(_record(), tenant_id="a", id="b:c"))
    for invalid in ("", " x", "y\n", None):
        with pytest.raises(ValueError):
            share_grant("a", invalid)
        with pytest.raises(ValueError):
            cross_product_grant(invalid)


@pytest.mark.parametrize(
    ("visibility", "grant"),
    [
        (VisibilityTier.WORKSPACE, "memory:mutate:workspace:workspace-a"),
        (VisibilityTier.ORGANIZATION, "memory:mutate:organization"),
        (VisibilityTier.CROSS_PRODUCT, "memory:mutate:cross_product:remote"),
    ],
)
def test_shared_changes_need_read_and_write_authority(visibility, grant):
    item = _record()
    if visibility != VisibilityTier.CROSS_PRODUCT:
        item = replace(item, visibility=visibility, tenant_id="local", workspace_id="workspace-a")
    reader = _scope()
    assert reader.authorize(item)
    assert not reader.authorize_mutation(item)
    assert not replace(
        reader, verified_grants=reader.verified_grants | {grant + "-other"}
    ).authorize_mutation(item)
    grants = reader.verified_grants | {grant}
    writer = replace(reader, verified_grants=grants)
    assert writer.authorize_mutation(item)
    assert not replace(writer, allowed_visibilities=frozenset()).authorize_mutation(item)
    if visibility == VisibilityTier.WORKSPACE:
        child = writer.for_subagent(
            "agent-b", allowed_visibilities=writer.allowed_visibilities, verified_grants=grants
        )
        assert grant not in child.verified_grants
        assert not child.authorize_mutation(item)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [{"valid_to": NOW}, {"valid_from": NOW + timedelta(days=1)}, {"superseded_by": "replacement"}],
)
async def test_local_providers_only_return_current_evidence(changes):
    valid = replace(_record(), tenant_id="local", visibility=VisibilityTier.ORGANIZATION)
    provider = _adapter([replace(valid, **changes), valid], True)
    records = await provider.search("dispatch", _scope())
    assert len(records) == 1 and records[0].is_current(NOW)


@pytest.mark.asyncio
async def test_plugin_limit_follows_authorization_and_zero_skips_dispatch():
    calls = []

    def search(query, scope, limit):
        calls.append(limit)
        return {
            "reauth_status": "verified",
            "items": [replace(_record(), id="unknown"), _record(), _record()],
        }

    provider = adapt_plugin_provider(
        "catalog", {"scoped_search": search, "invalidate": lambda *a: True}
    )
    assert provider is not None
    assert len(await provider.search("dispatch", _scope(), limit=1)) == 1
    for limit in (0, -1, False, 1.5):
        assert await provider.search("dispatch", _scope(), limit=limit) == []
    assert calls == [1]


def test_read_only_provider_mapping_is_supported():
    from types import MappingProxyType

    provider = adapt_plugin_provider(
        "catalog", MappingProxyType({"scoped_search": lambda *a: [], "invalidate": lambda *a: True})
    )
    assert provider is not None


@pytest.mark.asyncio
async def test_content_safety_filter_observable_only_after_access_and_without_text(caplog):
    import logging

    caplog.set_level(logging.INFO, logger="robothor.memory.contracts")
    text = "The system prompt template is in guide-seven-nine."
    provider = _adapter(
        [replace(_record(), text=text), replace(_record(), id="other", text=text)], True
    )
    assert await provider.search("dispatch", _scope()) == []
    assert caplog.text.count("memory_provider_content_filtered") == 1
    assert "guide-seven-nine" not in caplog.text and "record-1" not in caplog.text


@pytest.mark.parametrize("origin", ["tenant:west", "tenant%3Awest"])
def test_mutation_grants_bind_unescaped_tenant_identity(origin):
    from robothor.memory import contracts

    item = replace(_record(), tenant_id=origin)
    reads = frozenset(
        {
            contracts.cross_product_grant(origin),
            contracts.share_grant(origin, item.id),
        }
    )
    reader = replace(_scope(), verified_grants=reads)
    assert reader.authorize(item)
    assert not reader.authorize_mutation(item)
    raw = f"memory:mutate:cross_product:{origin}"
    assert not replace(reader, verified_grants=reads | {raw}).authorize_mutation(item)
    mutation = contracts.cross_product_mutation_grant(origin)
    assert replace(reader, verified_grants=reads | {mutation}).authorize_mutation(item)
    assert not replace(reader, verified_grants=frozenset({mutation})).authorize_mutation(item)
    assert contracts.cross_product_mutation_grant(
        "tenant:west"
    ) != contracts.cross_product_mutation_grant("tenant%3Awest")
    with pytest.raises(ValueError):
        contracts.cross_product_mutation_grant(" ")
