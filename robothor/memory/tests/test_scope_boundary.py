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
            {"workspace:workspace-a", "cross_product:remote", "share:record-1"}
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
        ("verified_grants", "share:record-12 cross_product:remote-other"),
        ("verified_grants", {"share:record-1", "cross_product:remote"}),
        ("allowed_visibilities", "cross_product"),
        ("verified_grants", frozenset({"share:record-1", "cross_product:remote", 42})),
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
