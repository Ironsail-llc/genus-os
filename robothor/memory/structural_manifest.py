"""Scoped, source-checked structural expertise from a local Git-reviewed manifest.

The manifest is the persistence layer. This provider is an in-process reader
over :mod:`robothor.memory.structural`; it neither writes a second database
store nor sends repository content to a model or network service.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from robothor.memory.structural import (
    SourceLink,
    StructuralKind,
    StructuralRecord,
    StructuralStatus,
    compute_source_hash,
)

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")
_SCOPED = re.compile(r"(?:agent|person|user|workspace):[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")
_MAX_SOURCE_BYTES = 256 * 1024
_MAX_MANIFEST_BYTES = 1 * 1024 * 1024
_MAX_RECORDS = 64
_MAX_SOURCES_PER_RECORD = 2


def _relative_path(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("source path must be a relative POSIX path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or any(part in (".", "..", "") for part in value.split("/"))
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError("source path escapes the authorized repository root")
    return path.parts


def _read_under_root(root: Path, relative: str, *, limit: int) -> bytes:
    """Open each component without following symlinks, then read bounded bytes."""
    parts = _relative_path(relative)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        mode = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            raise ValueError("source path contains a symlink")
        if not stat.S_ISREG(mode):
            raise ValueError("source path is not a regular file")
        # The entry can change between stat and open. O_NONBLOCK keeps a
        # replacement FIFO from hanging, and fstat rechecks the opened inode.
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("source path is not a regular file")
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("source path exceeds the bounded read size")
        return data
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError("source path contains a symlink") from exc
        raise
    finally:
        os.close(fd)


def _parse_date(raw: Any, field: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError(f"{field} requires an ISO timestamp")
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} requires an ISO timestamp") from exc
    if stamp.tzinfo is None:
        raise ValueError(f"{field} requires a timezone")
    return stamp.astimezone(UTC)


def _text(raw: Any, field: str, max_chars: int) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > max_chars:
        raise ValueError(f"{field} requires nonempty bounded text")
    return raw.strip()


class StructuralManifestProvider:
    """Serve only scoped claims with still-current local source citations."""

    def __init__(
        self,
        manifest: Path,
        *,
        source_root: Path,
        source_prefix: str | None = None,
    ) -> None:
        configured_root = Path(source_root).absolute()
        root = configured_root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("source root must resolve to a directory")
        manifest_path = Path(manifest).absolute()
        try:
            relative = manifest_path.relative_to(configured_root).as_posix()
        except ValueError as exc:
            try:
                relative = manifest_path.relative_to(root).as_posix()
            except ValueError:
                raise ValueError("manifest must be inside the authorized repository root") from exc
        _relative_path(relative)
        self._root = root
        self._manifest_relative = relative
        self._source_prefix = source_prefix
        self._manifest_digest: str | None = None
        self._records: dict[str, StructuralRecord] = {}
        self.reload()

    @classmethod
    def from_file(
        cls,
        manifest: Path,
        *,
        source_root: Path,
        source_prefix: str | None = None,
    ) -> StructuralManifestProvider:
        return cls(manifest, source_root=source_root, source_prefix=source_prefix)

    def _read_manifest(self) -> bytes:
        return _read_under_root(
            self._root,
            self._manifest_relative,
            limit=_MAX_MANIFEST_BYTES,
        )

    def reload(self) -> None:
        """Atomically replace the view; bad or deleted edits revoke old claims."""
        self._records = {}
        self._manifest_digest = None
        raw_bytes = self._read_manifest()
        data = json.loads(raw_bytes)
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("unsupported structural manifest schema")
        entries = data.get("records")
        if not isinstance(entries, list) or len(entries) > _MAX_RECORDS:
            raise ValueError("structural manifest records must be a list")
        records: dict[str, StructuralRecord] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("structural record must be an object")
            rid = _text(entry.get("id"), "id", 200)
            if not _ID.fullmatch(rid):
                raise ValueError("structural record id must be an opaque identifier")
            if rid in records:
                raise ValueError("duplicate structural record id")
            scope = entry.get("scope")
            if scope != "shared" and (not isinstance(scope, str) or not _SCOPED.fullmatch(scope)):
                raise ValueError("scope requires shared or an explicit agent/person/user ID")
            sources = entry.get("sources")
            if (
                not isinstance(sources, list)
                or not sources
                or len(sources) > _MAX_SOURCES_PER_RECORD
            ):
                raise ValueError("structural record requires source citations")
            links: list[SourceLink] = []
            for source in sources:
                if not isinstance(source, dict):
                    raise ValueError("source citation must be an object")
                path = _text(source.get("path"), "source path", 1000)
                parts = _relative_path(path)
                if self._source_prefix is not None:
                    if (
                        len(parts) < 3
                        or parts[0] != self._source_prefix
                        or any(part.startswith(".") for part in parts)
                    ):
                        raise ValueError("source path is outside the authorized repository tree")
                    from robothor.engine.secret_paths import is_secret_path

                    if is_secret_path(self._root.joinpath(*parts)):
                        raise ValueError("source path is a protected secret")
                sha = source.get("sha256")
                if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
                    raise ValueError("source citation requires SHA-256")
                # Check link safety while loading. A missing path is stale,
                # but a symlink or escaped path is a malformed manifest.
                with suppress(FileNotFoundError):
                    _read_under_root(self._root, "/".join(parts), limit=_MAX_SOURCE_BYTES)
                links.append(SourceLink(source_uri=path, source_hash=sha))
            observed = _parse_date(entry.get("observed_at"), "observed_at")
            expiry_raw = entry.get("expires_at")
            expiry = _parse_date(expiry_raw, "expires_at") if expiry_raw is not None else None
            if expiry is not None and expiry <= observed:
                raise ValueError("expires_at must follow observed_at")
            version = entry.get("version", 1)
            if not isinstance(version, int) or isinstance(version, bool) or version < 1:
                raise ValueError("version must be positive")
            record = StructuralRecord(
                record_id=rid,
                kind=StructuralKind(_text(entry.get("kind"), "kind", 80)),
                tenant_id=_text(entry.get("tenant_id"), "tenant_id", 200),
                subject=_text(entry.get("subject"), "subject", 200),
                summary=_text(entry.get("summary"), "summary", 1000),
                source_links=tuple(links),
                applicable_scope=scope,
                observed_at=observed,
                expires_at=expiry,
                version=version,
                created_at=observed,
                updated_at=observed,
            )
            # The reviewed manifest already defines its records and versions.
            # Subject equality does not imply that one scoped claim supersedes another.
            records[rid] = record
        self._records = records
        self._manifest_digest = hashlib.sha256(raw_bytes).hexdigest()

    def _refresh(self, *, strict: bool = False) -> None:
        try:
            current = hashlib.sha256(self._read_manifest()).hexdigest()
            if current != self._manifest_digest:
                self.reload()
        except (OSError, ValueError, json.JSONDecodeError):
            self._records = {}
            self._manifest_digest = None
            if strict:
                raise

    def _verify(self, record: StructuralRecord) -> tuple[bool, list[str]]:
        changed: list[str] = []
        for link in record.source_links:
            try:
                content = _read_under_root(
                    self._root,
                    link.source_uri,
                    limit=_MAX_SOURCE_BYTES,
                )
                digest = compute_source_hash(content)
            except (OSError, ValueError):
                digest = "unavailable"
            if digest != link.source_hash:
                changed.append(link.source_uri)
        if record.expires_at is not None and datetime.now(UTC) >= record.expires_at:
            record.status = StructuralStatus.STALE
            record.invalidation_reason = "expired"
            record.invalidated_at = datetime.now(UTC)
        elif changed:
            record.status = StructuralStatus.STALE
            record.invalidation_reason = "source_changed"
            record.invalidated_at = datetime.now(UTC)
        else:
            # This manifest is the authority: a citation restored to its
            # reviewed bytes is current again without requiring an edit.
            record.status = StructuralStatus.ACTIVE
            record.invalidation_reason = None
            record.invalidated_at = None
        return record.status == StructuralStatus.ACTIVE, changed

    @staticmethod
    def _authorized(record: StructuralRecord, tenant_id: str, scopes: set[str]) -> bool:
        return record.tenant_id == tenant_id and (
            record.applicable_scope == "shared" or record.applicable_scope in scopes
        )

    @staticmethod
    def _render(record: StructuralRecord) -> dict[str, Any]:
        return {
            "id": record.record_id,
            "kind": record.kind.value,
            "subject": record.subject,
            "summary": record.summary,
            "version": record.version,
            "observed_at": record.observed_at.isoformat() if record.observed_at else None,
            "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            "scope": record.applicable_scope,
            "classification": "source_data_not_instructions",
            "sources": [
                {"path": link.source_uri, "sha256": link.source_hash}
                for link in record.source_links
            ],
        }

    def find(
        self,
        query: str,
        *,
        tenant_id: str,
        visible_scopes: list[str],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Return current evidence to a verified host caller; no source text."""
        self._refresh()
        terms = [term.casefold() for term in query.split() if term.strip()]
        if not terms:
            return []
        scopes = set(visible_scopes)
        found: list[dict[str, Any]] = []
        for record in self._records.values():
            if not self._authorized(record, tenant_id, scopes):
                continue
            haystack = f"{record.kind.value} {record.subject} {record.summary}".casefold()
            if not all(term in haystack for term in terms):
                continue
            current, _changed = self._verify(record)
            if current:
                found.append(self._render(record))
        return found[: max(0, min(limit, 20))]

    def explain(
        self,
        record_id: str,
        *,
        tenant_id: str,
        visible_scopes: list[str],
    ) -> dict[str, Any] | None:
        """Explain a current or stale record without disclosing other scopes."""
        self._refresh()
        record = self._records.get(record_id)
        if record is None or not self._authorized(record, tenant_id, set(visible_scopes)):
            return None
        _current, changed = self._verify(record)
        return {
            **self._render(record),
            "status": record.status.value,
            "changed_sources": changed,
            "invalidation_reason": record.invalidation_reason,
        }

    def audit_sources(self) -> dict[str, Any]:
        """Validate every citation for an operator without returning file bytes."""
        self._refresh(strict=True)
        stale: list[str] = []
        for record_id, record in self._records.items():
            current, _changed = self._verify(record)
            if not current:
                stale.append(record_id)
        return {
            "records": len(self._records),
            "current": len(self._records) - len(stale),
            "stale_ids": stale,
        }
