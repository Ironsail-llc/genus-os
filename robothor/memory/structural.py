"""Structural expertise — versioned, source-linked operational knowledge.

Stores structured knowledge of repositories, service relationships, deployment
patterns, recurring incidents, and operational processes linked to verifiable
source digests and revisions.

When an underlying source changes (hash or revision mismatch), affected records
are deterministically marked ``stale`` without deleting prior versions, and
revalidation produces the next version in the lineage.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class StructuralKind(StrEnum):
    """Domain categories for versioned structural expertise."""

    CODEBASE_FACT = "codebase_fact"
    INVARIANT = "invariant"
    FAILURE_MODE = "failure_mode"
    REPOSITORY = "repository"
    SERVICE_RELATIONSHIP = "service_relationship"
    DEPLOYMENT_PATTERN = "deployment_pattern"
    RECURRING_INCIDENT = "recurring_incident"
    OPERATIONAL_PROCESS = "operational_process"


class StructuralStatus(StrEnum):
    """Lifecycle status of a structural expertise record."""

    ACTIVE = "active"
    STALE = "stale"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class SourceLink:
    """Verifiable link from a structural record to an authoritative source."""

    source_uri: str
    source_hash: str
    revision: str = ""


def compute_source_hash(content: str | bytes) -> str:
    """Deterministic SHA-256 hex digest for source content."""
    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    return hashlib.sha256(raw).hexdigest()


@dataclass
class StructuralRecord:
    """A versioned, source-linked unit of structural expertise."""

    record_id: str
    kind: StructuralKind
    subject: str
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    source_links: tuple[SourceLink, ...] = ()
    applicable_scope: str = "shared"
    observed_at: datetime | None = None
    expires_at: datetime | None = None
    version: int = 1
    status: StructuralStatus = StructuralStatus.ACTIVE
    tenant_id: str = DEFAULT_TENANT
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    invalidated_at: datetime | None = None
    invalidation_reason: str | None = None
    superseded_by: str | None = None


@dataclass(frozen=True)
class InvalidationResult:
    """Deterministic result of checking a structural record against current sources."""

    record_id: str
    invalidated: bool
    changed_sources: tuple[str, ...]
    reason: str


def _unpack_current_source(value: SourceLink | tuple[str, str] | str) -> tuple[str, str]:
    if isinstance(value, SourceLink):
        return value.source_hash, value.revision
    if isinstance(value, tuple):
        return str(value[0]), str(value[1])
    return str(value), ""


def check_source_invalidation(
    record: StructuralRecord,
    current_sources: Mapping[str, SourceLink | tuple[str, str] | str],
) -> InvalidationResult:
    """Deterministically check whether any linked source changed hash or revision."""
    changed: list[str] = []
    for link in record.source_links:
        if link.source_uri not in current_sources:
            continue
        cur_hash, cur_rev = _unpack_current_source(current_sources[link.source_uri])
        hash_changed = bool(cur_hash) and cur_hash != link.source_hash
        rev_changed = bool(link.revision and cur_rev) and cur_rev != link.revision
        if hash_changed or rev_changed:
            changed.append(link.source_uri)

    if changed:
        changed_tuple = tuple(sorted(set(changed)))
        return InvalidationResult(
            record_id=record.record_id,
            invalidated=True,
            changed_sources=changed_tuple,
            reason=f"source_changed:{','.join(changed_tuple)}",
        )
    return InvalidationResult(
        record_id=record.record_id,
        invalidated=False,
        changed_sources=(),
        reason="sources_unchanged",
    )


class StructuralExpertiseStore:
    """In-memory versioned store for structural expertise with lineage preservation.

    Never hard-deletes prior versions: updating or revalidating a record marks
    the prior version ``superseded`` and appends a new active version.
    """

    def __init__(self) -> None:
        self._records: dict[str, StructuralRecord] = {}
        self._lineage: dict[tuple[str, StructuralKind, str], list[str]] = {}

    def upsert(self, record: StructuralRecord) -> StructuralRecord:
        """Store a structural record, superseding any current active version."""
        key = (record.tenant_id, record.kind, record.subject)
        prior_ids = self._lineage.setdefault(key, [])
        next_version = 1
        now = datetime.now(UTC)

        if prior_ids:
            latest = self._records[prior_ids[-1]]
            next_version = latest.version + 1
            if latest.status in (StructuralStatus.ACTIVE, StructuralStatus.STALE):
                latest.status = StructuralStatus.SUPERSEDED
                latest.superseded_by = record.record_id
                latest.updated_at = now

        stored = replace(
            record,
            version=max(record.version, next_version),
            status=StructuralStatus.ACTIVE,
            updated_at=now,
        )
        self._records[stored.record_id] = stored
        prior_ids.append(stored.record_id)
        return stored

    def get(self, record_id: str) -> StructuralRecord | None:
        """Return a record by id, regardless of lifecycle status."""
        return self._records.get(record_id)

    def get_active(
        self,
        *,
        kind: StructuralKind | None = None,
        subject: str | None = None,
        tenant_id: str | None = None,
    ) -> list[StructuralRecord]:
        """Return active records filtered by optional tenant, kind, and subject."""
        out: list[StructuralRecord] = []
        for rec in self._records.values():
            if rec.status != StructuralStatus.ACTIVE:
                continue
            if tenant_id is not None and rec.tenant_id != tenant_id:
                continue
            if kind is not None and rec.kind != kind:
                continue
            if subject is not None and rec.subject != subject:
                continue
            out.append(rec)
        return out

    def get_history(
        self,
        kind: StructuralKind,
        subject: str,
        *,
        tenant_id: str = DEFAULT_TENANT,
    ) -> list[StructuralRecord]:
        """Return full version history (oldest first) for a subject."""
        key = (tenant_id, kind, subject)
        return [self._records[rid] for rid in self._lineage.get(key, []) if rid in self._records]

    def invalidate_for_sources(
        self,
        current_sources: Mapping[str, SourceLink | tuple[str, str] | str],
        *,
        tenant_id: str | None = None,
        now: datetime | None = None,
    ) -> list[InvalidationResult]:
        """Deterministically invalidate active records whose linked sources changed."""
        ts = now or datetime.now(UTC)
        results: list[InvalidationResult] = []
        for rec in self.get_active(tenant_id=tenant_id):
            res = check_source_invalidation(rec, current_sources)
            if res.invalidated:
                rec.status = StructuralStatus.STALE
                rec.invalidated_at = ts
                rec.invalidation_reason = res.reason
                rec.updated_at = ts
            results.append(res)
        return results

    def revalidate(
        self,
        record_id: str,
        *,
        new_summary: str | None = None,
        new_source_links: Sequence[SourceLink],
        new_details: dict[str, Any] | None = None,
        new_record_id: str | None = None,
    ) -> StructuralRecord:
        """Create a fresh active version from a stale or active record."""
        existing = self._records.get(record_id)
        if existing is None:
            raise ValueError(f"structural record {record_id!r} not found")

        next_id = new_record_id or f"{existing.record_id}:v{existing.version + 1}"
        candidate = StructuralRecord(
            record_id=next_id,
            kind=existing.kind,
            subject=existing.subject,
            summary=new_summary if new_summary is not None else existing.summary,
            details=dict(new_details) if new_details is not None else dict(existing.details),
            source_links=tuple(new_source_links),
            applicable_scope=existing.applicable_scope,
            observed_at=existing.observed_at,
            expires_at=existing.expires_at,
            version=existing.version + 1,
            status=StructuralStatus.ACTIVE,
            tenant_id=existing.tenant_id,
        )
        return self.upsert(candidate)
