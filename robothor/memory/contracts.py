"""Shared contracts for the unified Genus OS MemoryOrchestrator.

The memory architecture organizes storage into three cooperating layers behind
one scoped, authority-aware contract:

1. **Authoritative memory** (:attr:`MemoryLayer.AUTHORITATIVE`): semantic facts,
   episodic events, standing prospective intents, and verbatim vault references.
2. **Expertise** (:attr:`MemoryLayer.EXPERTISE`): validated procedural playbooks
   refined via outcome attribution.
3. **Working memory** (:attr:`MemoryLayer.WORKING`): bounded active-task
   scratchpads and named blocks.

Every retrieval operation evaluates an authenticated :class:`ScopeContext`
against each :class:`EvidenceItem` at read time (never inferring access from
display names or email strings). External ``genus.memory`` plugin providers
participating in scoped or cross-product recall must supply a current
verification receipt and invalidation hook.
"""

from __future__ import annotations

import copy
import inspect
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import quote

from robothor.constants import DEFAULT_TENANT
from robothor.memory.graph_schema import Origin, normalize_origin

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


# ---------------------------------------------------------------------------
# Core enums & 3-layer taxonomy
# ---------------------------------------------------------------------------


class VisibilityTier(StrEnum):
    """Access visibility tier for a memory item."""

    PRIVATE_PERSON = "private_person"
    PRIVATE_AGENT = "private_agent"
    WORKSPACE = "workspace"
    ORGANIZATION = "organization"
    CROSS_PRODUCT = "cross_product"


class AuthorityLevel(IntEnum):
    """Ordered authority hierarchy — higher numeric values outrank lower ones."""

    AUTHORITATIVE_RECORD = 60
    EXPLICIT_CORRECTION = 50
    VERIFIED_FACT = 40
    PROCEDURAL_VALIDATED = 30
    ASSISTANT_INFERENCE = 20
    UNTRUSTED_EXTERNAL = 10


class TrustClass(StrEnum):
    """Provenance trust class describing who or what produced a memory item."""

    SYSTEM = "system"
    OPERATOR = "operator"
    VERIFIED_USER = "verified_user"
    AUTHORITATIVE_TOOL = "authoritative_tool"
    DERIVED_SUMMARY = "derived_summary"
    EXTERNAL_UNTRUSTED = "external_untrusted"


class MemoryKind(StrEnum):
    """Canonical memory record kind across all memory stores."""

    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"
    PROSPECTIVE = "prospective"
    VERBATIM = "verbatim"


class MemoryLayer(StrEnum):
    """The three cooperating memory layers behind the orchestrator."""

    AUTHORITATIVE = "authoritative"
    EXPERTISE = "expertise"
    WORKING = "working"


class MemoryWriteRejectedError(RuntimeError):
    """The underlying fact writer refused a write before assigning an ID."""


_KIND_TO_LAYER: Mapping[MemoryKind, MemoryLayer] = {
    MemoryKind.SEMANTIC: MemoryLayer.AUTHORITATIVE,
    MemoryKind.EPISODIC: MemoryLayer.AUTHORITATIVE,
    MemoryKind.PROSPECTIVE: MemoryLayer.AUTHORITATIVE,
    MemoryKind.VERBATIM: MemoryLayer.AUTHORITATIVE,
    MemoryKind.PROCEDURAL: MemoryLayer.EXPERTISE,
    MemoryKind.WORKING: MemoryLayer.WORKING,
}


def layer_for_kind(kind: MemoryKind) -> MemoryLayer:
    """Return the cooperating memory layer that owns ``kind``."""
    return _KIND_TO_LAYER[kind]


_ORIGIN_TO_AUTHORITY: Mapping[str, AuthorityLevel] = {
    Origin.OPERATOR_CONFIRMED.value: AuthorityLevel.AUTHORITATIVE_RECORD,
    Origin.CRM.value: AuthorityLevel.AUTHORITATIVE_RECORD,
    Origin.USER_STATED.value: AuthorityLevel.VERIFIED_FACT,
    Origin.TOOL.value: AuthorityLevel.VERIFIED_FACT,
    Origin.AGENT_GENERATED.value: AuthorityLevel.ASSISTANT_INFERENCE,
    Origin.EXTERNAL.value: AuthorityLevel.UNTRUSTED_EXTERNAL,
    Origin.INFERRED.value: AuthorityLevel.ASSISTANT_INFERENCE,
}

_ORIGIN_TO_TRUST: Mapping[str, TrustClass] = {
    Origin.OPERATOR_CONFIRMED.value: TrustClass.OPERATOR,
    Origin.CRM.value: TrustClass.AUTHORITATIVE_TOOL,
    Origin.USER_STATED.value: TrustClass.VERIFIED_USER,
    Origin.TOOL.value: TrustClass.AUTHORITATIVE_TOOL,
    Origin.AGENT_GENERATED.value: TrustClass.DERIVED_SUMMARY,
    Origin.EXTERNAL.value: TrustClass.EXTERNAL_UNTRUSTED,
    Origin.INFERRED.value: TrustClass.DERIVED_SUMMARY,
}


def authority_from_origin(origin: str | None) -> AuthorityLevel:
    """Map an existing graph_schema Origin string to an :class:`AuthorityLevel`."""
    return _ORIGIN_TO_AUTHORITY[normalize_origin(origin)]


def trust_class_from_origin(origin: str | None) -> TrustClass:
    """Map an existing graph_schema Origin string to a :class:`TrustClass`."""
    return _ORIGIN_TO_TRUST[normalize_origin(origin)]


# ---------------------------------------------------------------------------
# Evidence item & ScopeContext
# ---------------------------------------------------------------------------


def _identifier(value: object) -> bool:
    """A missing or malformed identifier is never an authenticated principal."""
    return isinstance(value, str) and bool(value) and value.strip() == value and value.isprintable()


def _grant_part(value: str) -> str:
    """Encode opaque host identifiers without confusing data with separators."""
    if not _identifier(value):
        raise ValueError("A nonempty, printable identifier is required")
    return quote(value, safe="")


def share_grant(tenant_id: str, item_id: str) -> str:
    """Key for an explicit host-authorized projection, scoped to its origin."""
    return f"memory:share:{_grant_part(tenant_id)}:{_grant_part(item_id)}"


def cross_product_grant(tenant_id: str, *, org_scope: str | None = None) -> str:
    """Boundary key for a tenant, or one named organization within it."""
    tenant = _grant_part(tenant_id)
    if org_scope is None:
        return f"memory:cross_product:tenant:{tenant}"
    return f"memory:cross_product:org:{tenant}:{_grant_part(org_scope)}"


def cross_product_mutation_grant(tenant_id: str) -> str:
    """Additional source-specific write grant. Read authorization remains required."""
    return f"memory:mutate:cross_product:{_grant_part(tenant_id)}"


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


@dataclass
class EvidenceItem:
    """A single scoped, bi-temporal, authority-tagged memory record."""

    id: str
    kind: MemoryKind
    text: str
    source_ref: str
    authority: AuthorityLevel
    trust_class: TrustClass
    visibility: VisibilityTier
    owner_actor_id: str | None = None
    owner_agent_id: str | None = None
    tenant_id: str = DEFAULT_TENANT
    workspace_id: str | None = None
    org_scope: str | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    confidence: float = 0.8
    conflicts: list[str] = field(default_factory=list)
    superseded_by: str | None = None
    forgotten: bool = False
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    _deduplicated: bool = field(default=False, repr=False, compare=False)

    def eligible_for_recall(self) -> bool:
        """Keep proposals available for review but out of working instructions."""
        if self.metadata.get("invalidated_by_source_fact"):
            return False
        if self.kind != MemoryKind.PROCEDURAL:
            return True
        return (
            self.authority == AuthorityLevel.PROCEDURAL_VALIDATED
            and self.metadata.get("procedure_status") == "promoted"
            and self.trust_class not in (TrustClass.EXTERNAL_UNTRUSTED, TrustClass.DERIVED_SUMMARY)
            and not self.conflicts
        )

    def is_valid_at(self, at: datetime) -> bool:
        """Return whether this item held true at ``at`` under half-open ``[valid_from, valid_to)``."""
        probe = _ensure_utc(at)
        assert probe is not None
        vf = _ensure_utc(self.valid_from)
        vt = _ensure_utc(self.valid_to)
        if vf is not None and probe < vf:
            return False
        return not (vt is not None and probe >= vt)

    def is_current(self, now: datetime) -> bool:
        """Return whether this item is active, unforgotten, unsuperseded, and valid at ``now``."""
        return not self.forgotten and self.superseded_by is None and self.is_valid_at(now)


@dataclass(frozen=True)
class ScopeContext:
    """Authenticated reader/writer context evaluated at every memory boundary.

    Authorization fails closed and relies strictly on verified identifiers and
    explicit grants — never on matching display names or email strings.
    """

    tenant_id: str
    actor_id: str | None = None
    agent_id: str | None = None
    org_scope: str | None = None
    workspace_id: str | None = None
    allowed_visibilities: frozenset[VisibilityTier] = field(
        default_factory=lambda: frozenset({VisibilityTier.ORGANIZATION})
    )
    intent: str = ""
    now: datetime | None = None
    budget_tokens: int | None = None
    verified_grants: frozenset[str] = field(default_factory=frozenset)
    verified_actor_ids: frozenset[str] = field(default_factory=frozenset)

    def effective_now(self) -> datetime:
        """Return ``self.now`` normalized to UTC, or current UTC time."""
        return _ensure_utc(self.now) or datetime.now(UTC)

    def for_subagent(
        self,
        subagent_id: str,
        *,
        inherit_workspace: bool = False,
        allowed_visibilities: frozenset[VisibilityTier] | None = None,
        verified_grants: frozenset[str] | None = None,
    ) -> ScopeContext:
        """Derive a strictly narrowed scope for a delegated sub-agent.

        A delegated sub-agent never inherits the parent's ``actor_id`` (blocking
        ``PRIVATE_PERSON`` bleed) or the parent's ``agent_id`` (blocking
        ``PRIVATE_AGENT`` bleed), and can only narrow visibility tiers and grants.
        """
        if not _identifier(subagent_id) or subagent_id == self.agent_id:
            raise ValueError("Delegation requires a distinct, nonempty agent identity")
        default_vis = frozenset({VisibilityTier.ORGANIZATION, VisibilityTier.PRIVATE_AGENT})
        if inherit_workspace and self.workspace_id:
            default_vis = default_vis | {VisibilityTier.WORKSPACE}
        requested_vis = allowed_visibilities if allowed_visibilities is not None else default_vis
        # Never allow a delegated sub-agent to gain PRIVATE_PERSON or tiers parent lacks
        safe_vis = frozenset(requested_vis & self.allowed_visibilities) - {
            VisibilityTier.PRIVATE_PERSON
        }
        if not inherit_workspace:
            safe_vis -= {VisibilityTier.WORKSPACE}
        narrowed_grants = (
            self.verified_grants & verified_grants
            if verified_grants is not None
            else frozenset(
                g
                for g in self.verified_grants
                if inherit_workspace and self.workspace_id and g == f"workspace:{self.workspace_id}"
            )
        )
        if not inherit_workspace:
            narrowed_grants = frozenset(
                grant
                for grant in narrowed_grants
                if not grant.startswith(("workspace:", "memory:mutate:workspace:"))
            )
        return ScopeContext(
            tenant_id=self.tenant_id,
            actor_id=None,
            agent_id=subagent_id,
            org_scope=self.org_scope,
            workspace_id=self.workspace_id if inherit_workspace else None,
            allowed_visibilities=safe_vis,
            intent=self.intent,
            now=self.now,
            budget_tokens=self.budget_tokens,
            verified_grants=narrowed_grants,
            verified_actor_ids=frozenset(),
        )

    def _has_required_grants(self, item: EvidenceItem) -> bool:
        """Verify any item-level ``required_grant`` / ``required_grants`` metadata."""
        if not isinstance(item.metadata, Mapping):
            return False
        meta = item.metadata or {}
        if "required_grant" in meta:
            req_single = meta["required_grant"]
            if (
                not isinstance(req_single, str)
                or not req_single.strip()
                or req_single != req_single.strip()
                or req_single not in self.verified_grants
            ):
                return False
        if "required_grants" in meta:
            req_many = meta["required_grants"]
            if not isinstance(req_many, (list, tuple, set, frozenset)):
                return False
            for grant in req_many:
                if (
                    not isinstance(grant, str)
                    or not grant.strip()
                    or grant != grant.strip()
                    or grant not in self.verified_grants
                ):
                    return False
        return True

    def authorize(self, item: EvidenceItem) -> bool:
        """Check whether this scope is authorized to access ``item`` at retrieval time.

        Checks tenant isolation, allowed visibility tier, owner/actor/agent/
        workspace/org match, and verified grants (including post-creation grant
        revocation). Never inspects display names or email strings.
        """
        # Python accepts substring membership on strings and compares StrEnum
        # and IntEnum equal to raw values. Validate the runtime boundary before
        # testing membership, ordering authority, or examining current validity.
        if (
            not _identifier(self.tenant_id)
            or not isinstance(self.verified_grants, frozenset)
            or not all(_identifier(g) for g in self.verified_grants)
            or not isinstance(self.verified_actor_ids, frozenset)
            or not all(_identifier(actor) for actor in self.verified_actor_ids)
            or not isinstance(self.allowed_visibilities, frozenset)
            or not all(isinstance(t, VisibilityTier) for t in self.allowed_visibilities)
            or not isinstance(item, EvidenceItem)
            or not _identifier(item.tenant_id)
            or not _identifier(item.id)
            or not isinstance(item.visibility, VisibilityTier)
            or item.visibility not in self.allowed_visibilities
            or not isinstance(item.kind, MemoryKind)
            or not isinstance(item.authority, AuthorityLevel)
            or not isinstance(item.trust_class, TrustClass)
            or not isinstance(item.forgotten, bool)
            or not isinstance(item.conflicts, list)
            or not all(_identifier(link) for link in item.conflicts)
            or (item.valid_from is not None and not isinstance(item.valid_from, datetime))
            or (item.valid_to is not None and not isinstance(item.valid_to, datetime))
            or (item.org_scope is not None and not _identifier(item.org_scope))
        ):
            return False
        if not self._has_required_grants(item):
            return False

        vis = item.visibility

        if vis == VisibilityTier.CROSS_PRODUCT:
            # A product membership or provider-wide permission alone must
            # never opt other items into a share. The trusted resolver binds
            # this exact projection ID and rereads its grant on every request.
            if (
                share_grant(item.tenant_id, item.id) not in self.verified_grants
                or not item.is_current(self.effective_now())
                or item.conflicts
                or item.trust_class in (TrustClass.EXTERNAL_UNTRUSTED, TrustClass.DERIVED_SUMMARY)
            ):
                return False
            if item.kind == MemoryKind.SEMANTIC:
                if item.authority < AuthorityLevel.VERIFIED_FACT:
                    return False
            elif item.kind == MemoryKind.PROCEDURAL:
                if not item.eligible_for_recall():
                    return False
            else:
                return False
            return cross_product_grant(item.tenant_id) in self.verified_grants or (
                item.org_scope is not None
                and cross_product_grant(item.tenant_id, org_scope=item.org_scope)
                in self.verified_grants
            )

        # Every non-cross-product tier enforces strict tenant isolation.
        if item.tenant_id != self.tenant_id:
            return False

        if vis == VisibilityTier.PRIVATE_PERSON:
            # Strict authenticated actor_id equality only — never display names or emails.
            return _identifier(item.owner_actor_id) and item.owner_actor_id in (
                self.verified_actor_ids | ({self.actor_id} if self.actor_id else set())
            )

        if vis == VisibilityTier.PRIVATE_AGENT:
            return (
                _identifier(self.agent_id)
                and _identifier(item.owner_agent_id)
                and self.agent_id == item.owner_agent_id
            )

        if vis == VisibilityTier.WORKSPACE:
            if not _identifier(item.workspace_id):
                return False
            return (
                self.workspace_id == item.workspace_id
                or f"workspace:{item.workspace_id}" in self.verified_grants
            )

        if vis == VisibilityTier.ORGANIZATION:
            if item.org_scope is None:
                return True
            return (
                self.org_scope == item.org_scope or f"org:{item.org_scope}" in self.verified_grants
            )

        return False

    def authorize_mutation(self, item: EvidenceItem) -> bool:
        """Require explicit write authority for tenant-wide or product-shared facts."""
        if not self.authorize(item):
            return False
        if item.visibility == VisibilityTier.WORKSPACE:
            return f"memory:mutate:workspace:{item.workspace_id}" in self.verified_grants
        if item.visibility == VisibilityTier.ORGANIZATION:
            return "memory:mutate:organization" in self.verified_grants
        if item.visibility == VisibilityTier.CROSS_PRODUCT:
            return cross_product_mutation_grant(item.tenant_id) in self.verified_grants
        return True


# ---------------------------------------------------------------------------
# Operation result dataclasses
# ---------------------------------------------------------------------------


@dataclass
class RememberResult:
    """Outcome of ``MemoryOrchestrator.remember``."""

    stored: bool
    item: EvidenceItem | None = None
    rejected_reason: str | None = None
    conflicts: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    deduplicated: bool = False


@dataclass
class ConflictNotice:
    """An unresolved conflict surfaced during recall rather than silently hidden."""

    item_id: str
    conflicting_ids: list[str]
    slot: str | None = None
    reason: str = "conflicting_active_claims"


@dataclass
class RecallResult:
    """Outcome of ``MemoryOrchestrator.recall``."""

    items: list[EvidenceItem] = field(default_factory=list)
    unresolved_conflicts: list[ConflictNotice] = field(default_factory=list)
    query: str = ""
    point_in_time: datetime | None = None
    filtered_out_count: int = 0
    budget_tokens: int | None = None
    tokens_used: int = 0
    provider_attributions: dict[str, int] = field(default_factory=dict)


@dataclass
class CorrectionResult:
    """Outcome of ``MemoryOrchestrator.correct``."""

    corrected: bool
    superseded_id: str | None = None
    replacement: EvidenceItem | None = None
    effective_at: datetime | None = None
    invalidated_targets: list[str] = field(default_factory=list)
    audit_record: dict[str, Any] = field(default_factory=dict)
    rejected_reason: str | None = None


@dataclass
class ForgetResult:
    """Outcome of ``MemoryOrchestrator.forget``."""

    forgotten: bool
    target_id: str
    reason: str = ""
    cascaded: bool = False
    invalidated_targets: list[str] = field(default_factory=list)
    audit_preserved: bool = False
    audit_record: dict[str, Any] = field(default_factory=dict)
    rejected_reason: str | None = None


@dataclass
class ExplainResult:
    """Outcome of ``MemoryOrchestrator.explain``."""

    found: bool
    authorized: bool = True
    item: EvidenceItem | None = None
    source_ref: str | None = None
    authority: AuthorityLevel | None = None
    trust_class: TrustClass | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    supersession_chain: list[EvidenceItem] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    audit_trail: list[dict[str, Any]] = field(default_factory=list)
    reason: str | None = None


@dataclass
class ConsolidateResult:
    """Outcome of ``MemoryOrchestrator.consolidate``."""

    mode: str
    consolidated_count: int = 0
    superseded_ids: list[str] = field(default_factory=list)
    created_ids: list[str] = field(default_factory=list)
    pruned_count: int = 0
    summary: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class OutcomeReportResult:
    """Outcome of ``MemoryOrchestrator.report_outcome``."""

    recorded: bool
    run_id: str
    outcome: str
    cited_evidence_ids: list[str] = field(default_factory=list)
    failure_kind: str | None = None
    attributed_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProcedureProposalResult:
    """Outcome of ``MemoryOrchestrator.propose_procedure``."""

    proposed: bool
    item: EvidenceItem | None = None
    status: str = "candidate"
    supporting_evidence_ids: list[str] = field(default_factory=list)
    known_failures: list[str] = field(default_factory=list)
    rejected_reason: str | None = None


# ---------------------------------------------------------------------------
# Protocols: ScopedMemoryProvider, InvalidationHook, MemoryBackend
# ---------------------------------------------------------------------------


@runtime_checkable
class ScopedMemoryProvider(Protocol):
    """Plugin memory provider contract requiring explicit reader ScopeContext.

    Cross-product and external ``genus.memory`` providers MUST accept an
    authenticated :class:`ScopeContext` and return :class:`EvidenceItem` records.
    The orchestrator re-verifies every returned item against
    ``scope.authorize(item)`` at retrieval time before exposing it to the caller.
    """

    @property
    def provider_name(self) -> str: ...

    async def search(
        self,
        query: str,
        scope: ScopeContext,
        *,
        limit: int = 10,
    ) -> Sequence[EvidenceItem]: ...


def verified_provider_item(
    row: object, scope: ScopeContext, provider_name: str
) -> EvidenceItem | None:
    """Copy, validate and authorize one row. A bad neighbor cannot hide a valid row."""
    from robothor.memory.input_safety import is_prompt_injection

    if not isinstance(row, EvidenceItem) or not isinstance(row.metadata, dict):
        return None
    try:
        item = copy.deepcopy(row)
        if (
            not scope.authorize(item)
            or not item.is_current(scope.effective_now())
            or not item.eligible_for_recall()
            or not isinstance(item.text, str)
            or not item.text.strip()
            or not _identifier(item.source_ref)
            or any(
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                for value in (item.score, item.confidence)
            )
            or not 0 <= item.confidence <= 1
        ):
            return None
        if any(is_prompt_injection(value) for value in (item.text, item.source_ref, item.id)):
            # Preserve the conservative screen. Count only otherwise authorized
            # rows and never log content, identity or the source reference.
            logging.getLogger(__name__).info("memory_provider_content_filtered")
            return None
        item.metadata["provider"] = provider_name
        return item
    except (AttributeError, TypeError, ValueError, OverflowError, RecursionError, copy.Error):
        return None


class PluginScopedProviderAdapter:
    """Adapter for a scoped plugin with live auth and cascade receivers."""

    def __init__(
        self, name: str, search_fn: Callable[..., Any], invalidate_fn: Callable[..., Any]
    ) -> None:
        self._name = name
        self._search_fn = search_fn
        self._invalidate_fn = invalidate_fn

    @property
    def provider_name(self) -> str:
        return self._name

    async def search(
        self,
        query: str,
        scope: ScopeContext,
        *,
        limit: int = 10,
    ) -> Sequence[EvidenceItem]:
        if type(limit) is not int or limit <= 0:
            return []
        raw = self._search_fn(query, scope, limit)
        response = await raw if inspect.isawaitable(raw) else raw
        if not isinstance(response, Mapping) or response.get("reauth_status") != "verified":
            return []
        rows = response.get("items")
        if not isinstance(rows, (list, tuple)):
            return []
        out: list[EvidenceItem] = []
        for row in rows[: max(20, limit * 8)]:
            verified = verified_provider_item(row, scope, self._name)
            if verified is not None:
                out.append(verified)
                if len(out) == limit:
                    break
        return out

    @property
    def target_name(self) -> str:
        return self._name

    async def invalidate(
        self,
        target_id: str,
        *,
        tenant_id: str,
        reason: str,
        action: str,
        replacement_id: str | None = None,
    ) -> bool:
        raw = self._invalidate_fn(
            target_id,
            tenant_id=tenant_id,
            reason=reason,
            action=action,
            replacement_id=replacement_id,
        )
        return (await raw if inspect.isawaitable(raw) else raw) is True


def adapt_plugin_provider(name: str, spec: Any) -> ScopedMemoryProvider | None:
    """Adapt a ``genus.memory`` plugin provider spec if it supports scoped recall.

    Legacy providers that only expose an unscoped ``search(query, limit)``
    function lack reader context and return ``None`` here so they cannot
    participate in cross-product or scoped orchestrator recall.
    """
    # Only explicitly injected internal providers use the bare search protocol.
    # A registry entry must carry a live verification receipt on every read.
    if not _identifier(name):
        return None
    if isinstance(spec, Mapping):
        scoped_fn = spec.get("scoped_search")
        invalidate_fn = spec.get("invalidate")
        if callable(scoped_fn) and callable(invalidate_fn):
            return PluginScopedProviderAdapter(name, scoped_fn, invalidate_fn)
    return None


@runtime_checkable
class InvalidationHook(Protocol):
    """Cascade invalidation target notified on ``correct`` and ``forget``."""

    @property
    def target_name(self) -> str: ...

    async def invalidate(
        self,
        target_id: str,
        *,
        tenant_id: str,
        reason: str,
        action: str,
        replacement_id: str | None = None,
    ) -> bool: ...


__all__ = [
    "AuthorityLevel",
    "ConflictNotice",
    "ConsolidateResult",
    "CorrectionResult",
    "EvidenceItem",
    "ExplainResult",
    "ForgetResult",
    "InvalidationHook",
    "MemoryKind",
    "MemoryLayer",
    "OutcomeReportResult",
    "PluginScopedProviderAdapter",
    "ProcedureProposalResult",
    "RecallResult",
    "RememberResult",
    "ScopeContext",
    "ScopedMemoryProvider",
    "TrustClass",
    "VisibilityTier",
    "adapt_plugin_provider",
    "authority_from_origin",
    "cross_product_grant",
    "cross_product_mutation_grant",
    "layer_for_kind",
    "share_grant",
    "trust_class_from_origin",
]
