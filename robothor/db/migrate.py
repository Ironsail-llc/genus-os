"""Canonical PostgreSQL schema migration runner.

The repository historically had two incompatible migration paths: the public
CLI applied only ``infra/migrations/001_init.sql`` while this module applied
only ``crm/migrations`` and keyed history by a non-unique numeric prefix.  This
runner is the single source of truth for both paths.

Migration identity is the complete filename stem (for example,
``071_memory_vault``), never the numeric display version.  The full stem is
immutable and globally unique across the canonical manifest; the SHA-256
checksum makes an edited, already-applied migration a hard failure.

Rolling back to an older release
--------------------------------

A ledger row this release does not ship is refused -- with one exception,
which is what makes a rollback possible. Releasing N+1 applies its new
migrations; resetting to release N then finds rows N's manifest has never
heard of, and refusing them failed the migration Job and with it every pod's
``wait-for-migrations`` init container. The rule:

* An unknown applied migration whose number is **strictly greater** than the
  highest number in this release's manifest is ``AHEAD``: a later release's
  forward migration. The release starts, logging a warning that names them.
  Migrations are additive by this repo's own rules, so code written before a
  migration runs beside it.
* That holds only while the ledger carries this release's **whole** chain,
  undrifted. A pending known migration next to an ``AHEAD`` row is refused:
  applying an old migration over a schema a newer one already changed is not
  a rollback. A drifted known migration is refused as always.
* Every other unknown row is still ``MISSING`` and refused: any row numbered
  at or below this release's highest migration. That is a renamed file (a
  rename keeps its number), another chain's migration -- and, most often, a
  newer release's own migration that was numbered at or below the older
  release's highest. Nothing makes later releases number above earlier ones:
  parallel branches routinely land the same or a lower number (this manifest
  has several migrations sharing one number), so such a release cannot be
  rolled back this way. Refusing is the safe direction; the remedy is a
  restore from before the newer release migrated.

The rule lives in the release being rolled back TO, so it helps only rollbacks
to releases that contain it; an older release still refuses.

Usage::

    python -m robothor.db.migrate status
    python -m robothor.db.migrate apply
    python -m robothor.db.migrate apply 071_memory_vault
    python -m robothor.db.migrate apply --dry-run
    python -m robothor.db.migrate apply --adopt-baseline
    python -m robothor.db.migrate apply --adopt-through 040_memory_episodes
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

from robothor.db.connection import get_connection

logger = logging.getLogger(__name__)

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE_MIGRATIONS_DIR = _PACKAGE_ROOT / "migrations"
_MIGRATION_MANIFEST = _PACKAGE_MIGRATIONS_DIR / "manifest.txt"

# Backward-compatible constant used by callers that explicitly override the
# old CRM-only directory.  Default discovery does *not* use this constant; it
# reads the canonical manifest and includes both schema roots.
MIGRATIONS_DIR = (
    _PACKAGE_MIGRATIONS_DIR / "crm"
    if (_PACKAGE_MIGRATIONS_DIR / "crm").is_dir()
    else _REPO_ROOT / "crm" / "migrations"
)

_HISTORY_TABLE = "schema_migrations_v2"

# Evidence that schema was created outside this runner.  Older deployments
# booted PostgreSQL with ``001_init.sql`` mounted into
# ``docker-entrypoint-initdb.d``, or migrated with the retired ``robothor
# upgrade`` glob, so the schema exists while nothing in the ledger was written
# by the v2 runner.  Replaying those files is destructive — 019 DELETEs live
# ``chat_sessions``, 035 raises mid-chain — so ``apply()`` refuses until the
# operator adopts the history explicitly.
BASELINE_EVIDENCE_TABLE = "memory_facts"

#: ``status()`` row status for an applied migration this release does not ship
#: but that is strictly newer than its whole manifest. See the module docstring.
AHEAD_STATUS = "AHEAD"

BASELINE_UNADOPTED_STATUS = "baseline-unadopted"
BASELINE_UNADOPTED_MESSAGE = (
    "ledger empty but schema present — run `robothor migrate --adopt-baseline`. "
    "(Also reported when the ledger holds only rows reconciled from the legacy "
    "schema_migrations table: nothing in it was written by this runner, so the "
    "pending migrations may already have run against this database.)"
)

# Where the retired ``robothor upgrade`` glob recorded what it applied.  It is
# the only surviving record of that path, so adoption reads it rather than
# assuming only the baseline ran.
_LEGACY_YAML_LEDGER = Path(".robothor") / "migrations_applied.yaml"
_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"genusos:canonical-schema-migrations:v2").digest()[:8],
    byteorder="big",
    signed=True,
)

# Pattern: 001_name.sql, 015b_name.sql, etc.  The prefix remains useful for
# display and ordering but is deliberately not an identity key.
_MIGRATION_RE = re.compile(r"^(\d+)([a-z]?)_(.+)\.sql$")
_VERSION_RE = re.compile(r"^(\d+)([a-z]?)$")


class MigrationError(RuntimeError):
    """Base class for migration safety failures."""


class MigrationDiscoveryError(MigrationError):
    """The canonical manifest or a migration file is invalid."""


class MigrationSelectionError(MigrationError):
    """A requested migration selector is missing or ambiguous."""


class MigrationDriftError(MigrationError):
    """An applied migration no longer matches its immutable source file."""


class MigrationHistoryError(MigrationError):
    """Stored migration history cannot be reconciled safely."""


@dataclass(frozen=True)
class Migration:
    """A discovered immutable SQL migration."""

    migration_id: str
    version: str
    filename: str
    source: str
    path: Path
    checksum: str
    order: tuple[int, int, int, str]


@dataclass(frozen=True)
class AppliedMigration:
    """A row from the canonical migration ledger."""

    migration_id: str
    version: str
    filename: str
    source: str
    applied_at: Any
    checksum: str
    reconciled_from_legacy: bool
    adopted_from: str | None = None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _migration_from_path(path: Path, source: str) -> Migration:
    match = _MIGRATION_RE.fullmatch(path.name)
    if match is None:
        raise MigrationDiscoveryError(
            f"Invalid migration filename {path.name!r}; expected NNN[_suffix]_name.sql"
        )

    number, suffix, _name = match.groups()
    version = f"{number}{suffix}"
    # Empty suffix sorts before a letter suffix (015 before 015b).  The initial
    # snapshot must precede the historical CRM 001 migration on a fresh DB.
    suffix_order = 0 if not suffix else ord(suffix) - ord("a") + 1
    baseline_order = 0 if path.name == "001_init.sql" else 1
    return Migration(
        migration_id=path.stem,
        version=version,
        filename=path.name,
        source=source,
        path=path,
        checksum=_sha256(path),
        order=(int(number), suffix_order, baseline_order, path.name),
    )


def _manifest_paths() -> list[tuple[str, Path]]:
    if not _MIGRATION_MANIFEST.is_file():
        raise MigrationDiscoveryError(
            f"Canonical migration manifest is missing: {_MIGRATION_MANIFEST}"
        )

    paths: list[tuple[str, Path]] = []
    for line_number, raw_line in enumerate(
        _MIGRATION_MANIFEST.read_text(encoding="utf-8").splitlines(), start=1
    ):
        entry = raw_line.strip()
        if not entry or entry.startswith("#"):
            continue
        parts = entry.split("/", 1)
        if len(parts) != 2 or parts[0] not in {"infra", "crm"}:
            raise MigrationDiscoveryError(
                f"Invalid manifest entry on line {line_number}: {entry!r}"
            )
        source, filename = parts
        if Path(filename).name != filename:
            raise MigrationDiscoveryError(f"Migration manifest entry must be a filename: {entry!r}")

        bundled = _PACKAGE_MIGRATIONS_DIR / source / filename
        development = _REPO_ROOT / source / "migrations" / filename
        path = bundled if bundled.is_file() else development
        if not path.is_file():
            raise MigrationDiscoveryError(f"Migration listed in manifest is missing: {entry}")
        paths.append((source, path))
    return paths


def _discover(migrations_dir: Path | None = None) -> list[Migration]:
    """Discover the ordered migration chain and reject identity collisions.

    Passing ``migrations_dir`` is intended for tests and controlled tooling;
    default production discovery is manifest-based so ignored, local, or
    instance-specific SQL files can never be applied accidentally.
    """

    if migrations_dir is None:
        candidates = _manifest_paths()
    else:
        directory = Path(migrations_dir)
        if not directory.is_dir():
            raise MigrationDiscoveryError(f"Migration directory does not exist: {directory}")
        candidates = [(directory.name, path) for path in directory.glob("*.sql")]

    migrations = [_migration_from_path(path, source) for source, path in candidates]
    migrations.sort(key=lambda migration: migration.order)

    seen_ids: dict[str, Path] = {}
    seen_filenames: dict[str, Path] = {}
    for migration in migrations:
        prior_id = seen_ids.get(migration.migration_id)
        if prior_id is not None:
            raise MigrationDiscoveryError(
                f"Duplicate immutable migration id {migration.migration_id!r}: "
                f"{prior_id} and {migration.path}"
            )
        prior_filename = seen_filenames.get(migration.filename)
        if prior_filename is not None:
            raise MigrationDiscoveryError(
                f"Duplicate migration filename {migration.filename!r}: "
                f"{prior_filename} and {migration.path}"
            )
        seen_ids[migration.migration_id] = migration.path
        seen_filenames[migration.filename] = migration.path

    if not migrations:
        raise MigrationDiscoveryError("No migration files found")
    return migrations


def _version_key(version: str) -> tuple[int, int] | None:
    """``"015b"`` -> ``(15, 2)``; None for a version that does not parse."""
    match = _VERSION_RE.fullmatch(str(version or ""))
    if match is None:
        return None
    number, suffix = match.groups()
    return int(number), (ord(suffix) - ord("a") + 1) if suffix else 0


def newer_than_manifest(migrations: list[Migration], version: str) -> bool:
    """Is ``version`` strictly beyond every migration in ``migrations``?

    True only for a parseable version above the manifest's highest one. Equal
    is not newer (a renamed file keeps its number), and an unparseable version
    is never newer: unknown is refused, not excused.
    """
    key = _version_key(version)
    known = [k for k in (_version_key(m.version) for m in migrations) if k is not None]
    return key is not None and bool(known) and key > max(known)


def manifest_count() -> int:
    """Number of migrations listed in the canonical manifest."""

    return len(_manifest_paths())


def _baseline_schema_present(conn: Any) -> bool:
    """True when schema exists that this runner did not necessarily create."""

    cursor = conn.cursor()
    cursor.execute("SELECT to_regclass(%s)", (f"public.{BASELINE_EVIDENCE_TABLE}",))
    row = cursor.fetchone()
    return bool(row and row[0] is not None)


def _ledger_is_unverified(applied: dict[str, AppliedMigration]) -> bool:
    """True when nothing in the ledger was written or vouched for by this runner.

    Emptiness is *not* the test.  An instance migrated by the retired
    ``robothor upgrade`` glob carries the legacy ``schema_migrations`` table
    that ``018_migration_tracking.sql`` backfills with 18 rows; reconciliation
    copies those into the v2 ledger, so the ledger is non-empty while every row
    in it is still hearsay about a file this runner never ran.  A row written
    by ``apply()`` — or explicitly adopted by the operator — is the only thing
    that makes the ledger trustworthy.

    Deliberately *not* ``len(applied) < manifest_count()``: a partially applied
    ledger is the ordinary state of every instance between releases.
    """

    return not any(
        (not record.reconciled_from_legacy) or record.adopted_from is not None
        for record in applied.values()
    )


def _legacy_yaml_ledger_path() -> Path:
    workspace = Path(os.environ.get("ROBOTHOR_WORKSPACE", Path.home() / "robothor"))
    return workspace / _LEGACY_YAML_LEDGER


def _legacy_yaml_filenames() -> set[str]:
    """Migration filenames the retired ``robothor upgrade`` glob recorded.

    An absent file means no evidence and returns an empty set.  A file that
    exists but cannot be parsed is *not* the same thing: it is evidence that
    cannot be read, and degrading it to "no evidence" would silently narrow
    the adoption to the baseline alone.  That raises.
    """

    path = _legacy_yaml_ledger_path()
    if not path.is_file():
        return set()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise MigrationHistoryError(
            f"Legacy migration ledger {path} exists but could not be read: {error}. "
            "It is the record of what the retired upgrade path applied — repair or "
            "remove it rather than migrating past it."
        ) from error
    if data is None:
        data = {}
    entries = data.get("migrations") if isinstance(data, dict) else None
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise MigrationHistoryError(
            f"Legacy migration ledger {path} exists but could not be read: its "
            f"'migrations' key is {type(entries).__name__}, expected a list."
        )
    return {
        Path(str(entry["file"])).name
        for entry in entries
        if isinstance(entry, dict) and entry.get("file")
    }


def _resolve_adopt_through(migrations: list[Migration], adopt_through: str | None) -> set[str]:
    """Ids up to and including ``adopt_through``, validating the id itself.

    Called before any adoption decision so a misspelled id refuses even when
    the guard turns out to be inert — an ignored typo is how an operator comes
    to believe they adopted a range they did not.
    """

    if adopt_through is None:
        return set()
    by_id = {migration.migration_id: index for index, migration in enumerate(migrations)}
    if adopt_through not in by_id:
        raise MigrationSelectionError(
            f"Unknown migration id for --adopt-through: {adopt_through!r}. "
            "Use the full immutable id exactly as `robothor migrate --status` prints it."
        )
    return {migration.migration_id for migration in migrations[: by_id[adopt_through] + 1]}


def _adopt_without_executing(
    conn: Any,
    migrations: list[Migration],
    applied: dict[str, AppliedMigration],
    through_ids: set[str],
) -> list[tuple[str, str]]:
    """Record history the operator vouches for, running none of its SQL.

    Adopts the manifest's first entry (the baseline every install has run),
    everything up to and including ``adopt_through`` when given, and every
    entry the legacy YAML side-ledger names.  Anything unnamed stays pending
    and is applied normally, so this narrows the replay to files with no
    evidence of having run.

    Refuses outright in the one case where the adoption set would be a lie: the
    legacy ``schema_migrations`` table vouches for migrations past the baseline
    — so the schema is further along than 001 — while nothing says how much
    further.  Adopting the baseline alone there and executing the remainder is
    the very replay this guard exists to prevent, so the operator has to say
    where the schema actually is.
    """

    baseline_id = migrations[0].migration_id
    yaml_filenames = _legacy_yaml_filenames()

    if not through_ids and not yaml_filenames:
        hearsay_beyond_baseline = sorted(
            record.migration_id
            for record in applied.values()
            if record.reconciled_from_legacy and record.migration_id != baseline_id
        )
        if hearsay_beyond_baseline:
            pending = [
                migration.migration_id
                for migration in migrations
                if migration.migration_id not in applied
            ]
            next_pending = pending[0] if pending else "the remaining migrations"
            raise MigrationHistoryError(
                f"The ledger vouches for {len(hearsay_beyond_baseline)} migration(s) past "
                f"the baseline (through {hearsay_beyond_baseline[-1]}) from the legacy "
                "schema_migrations table alone, and no side-ledger was found at "
                f"{_legacy_yaml_ledger_path()} to say how far the schema really got. "
                f"Adopting only the baseline would then execute {next_pending} onward "
                "over live data. Re-run with `--adopt-through <migration_id>` naming the "
                "last migration this database already holds; `robothor migrate --status` "
                "lists the ids."
            )

    adopted: list[tuple[str, str]] = []
    for migration in migrations:
        if migration.migration_id in applied:
            continue
        if migration.migration_id == baseline_id:
            source = "baseline"
        elif migration.migration_id in through_ids:
            source = "operator"
        elif migration.filename in yaml_filenames:
            source = "yaml_ledger"
        else:
            continue
        _insert_history(conn, migration, adopted_from=source)
        adopted.append((migration.migration_id, source))
    conn.commit()
    return adopted


def _strip_outer_transaction(sql: str) -> str:
    """Remove a file's outer BEGIN/COMMIT so the runner owns atomicity.

    Historical files commonly contain their own wrapper.  Leaving it in place
    would commit the SQL before the history row is written.  Only standalone
    first/last statements are removed; PL/pgSQL ``BEGIN`` blocks are untouched.
    """

    lines = sql.splitlines(keepends=True)
    meaningful = [
        index
        for index, line in enumerate(lines)
        if line.strip() and not line.lstrip().startswith("--")
    ]
    if (
        meaningful
        and lines[meaningful[0]].strip().upper() == "BEGIN;"
        and lines[meaningful[-1]].strip().upper() == "COMMIT;"
    ):
        del lines[meaningful[-1]]
        del lines[meaningful[0]]
    return "".join(lines)


@contextmanager
def _connection(connection: Any | None) -> Iterator[Any]:
    if connection is not None:
        yield connection
        return
    with get_connection() as pooled_connection:
        yield pooled_connection


@contextmanager
def _advisory_lock(conn: Any) -> Iterator[None]:
    """Hold a session-level PostgreSQL advisory lock for the whole run."""

    cursor = conn.cursor()
    cursor.execute("SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
    # Session locks survive commits.  End the lock-acquisition transaction so
    # each migration can own a clean transaction.
    conn.commit()
    failed = False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        try:
            # Clear an aborted transaction before issuing the unlock query.
            conn.rollback()
            unlock_cursor = conn.cursor()
            unlock_cursor.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
            result = unlock_cursor.fetchone()
            conn.commit()
            if result is not None and not result[0]:
                raise MigrationError("PostgreSQL migration advisory lock was not held")
        except Exception:
            if not failed:
                raise


def _ensure_history_table(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS {_HISTORY_TABLE} (
            migration_id            TEXT PRIMARY KEY,
            version                 TEXT NOT NULL,
            filename                TEXT NOT NULL UNIQUE,
            source                  TEXT NOT NULL,
            applied_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            checksum                TEXT NOT NULL CHECK (length(checksum) = 64),
            reconciled_from_legacy  BOOLEAN NOT NULL DEFAULT FALSE
        )
    """)
    # Provenance for rows adopted by --adopt-baseline: 'baseline' for the
    # manifest's first entry, 'yaml_ledger' for entries the retired side-ledger
    # named.  NULL means this runner executed the file itself.
    cursor.execute(f"ALTER TABLE {_HISTORY_TABLE} ADD COLUMN IF NOT EXISTS adopted_from TEXT")


def _insert_history(
    conn: Any,
    migration: Migration,
    *,
    applied_at: Any = None,
    reconciled_from_legacy: bool = False,
    adopted_from: str | None = None,
) -> None:
    cursor = conn.cursor()
    cursor.execute(
        f"""
        INSERT INTO {_HISTORY_TABLE} (
            migration_id, version, filename, source, applied_at,
            checksum, reconciled_from_legacy, adopted_from
        )
        VALUES (%s, %s, %s, %s, COALESCE(%s, NOW()), %s, %s, %s)
        ON CONFLICT (migration_id) DO NOTHING
        """,
        (
            migration.migration_id,
            migration.version,
            migration.filename,
            migration.source,
            applied_at,
            migration.checksum,
            reconciled_from_legacy,
            adopted_from,
        ),
    )


def _reconcile_legacy_history(conn: Any, migrations: list[Migration]) -> list[tuple[str, str]]:
    """Adopt the old numeric-key ledger without conflating duplicate IDs.

    Exact historical filenames take precedence.  Thus an old ``071`` row for
    ``071_memory_vault.sql`` adopts only that migration and leaves
    ``071_user_accounts.sql`` pending.  A filename-less duplicate numeric key
    is rejected unless its checksum identifies exactly one file.

    A legacy row that matches no manifest entry by filename, checksum, or
    version is instance-local SQL the manifest deliberately excludes (for
    example the delphi persona set) rather than a reconciliation failure.
    Such rows are skipped and returned as ``(version, filename)`` pairs so
    callers can surface them, instead of raising.  A numeric version that
    *does* collide with a manifest version, but not exactly, remains a hard
    error: that is genuine ambiguity/rename risk, not an excluded migration.
    """

    cursor = conn.cursor()
    cursor.execute("SELECT to_regclass(%s)", ("public.schema_migrations",))
    relation = cursor.fetchone()
    if not relation or relation[0] is None:
        return []

    cursor.execute(
        "SELECT version, filename, applied_at, checksum "
        "FROM schema_migrations ORDER BY applied_at, version"
    )
    legacy_rows = cursor.fetchall()
    by_filename = {migration.filename: migration for migration in migrations}
    by_version: dict[str, list[Migration]] = {}
    by_checksum: dict[str, list[Migration]] = {}
    for discovered_migration in migrations:
        by_version.setdefault(discovered_migration.version, []).append(discovered_migration)
        by_checksum.setdefault(discovered_migration.checksum, []).append(discovered_migration)

    unmanaged: list[tuple[str, str]] = []
    for legacy_version, legacy_filename, applied_at, legacy_checksum in legacy_rows:
        filename = Path(str(legacy_filename)).name if legacy_filename else ""
        migration: Migration | None = by_filename.get(filename)

        if migration is None and legacy_checksum:
            checksum_matches = by_checksum.get(str(legacy_checksum), [])
            if len(checksum_matches) == 1:
                migration = checksum_matches[0]

        if migration is None:
            version_matches = by_version.get(str(legacy_version), [])
            if len(version_matches) == 1:
                migration = version_matches[0]
            elif len(version_matches) > 1:
                choices = ", ".join(item.filename for item in version_matches)
                raise MigrationHistoryError(
                    f"Legacy migration version {legacy_version!r} is ambiguous "
                    f"without an exact filename/checksum; candidates: {choices}"
                )
            else:
                display_filename = filename or str(legacy_filename or "")
                logger.warning(
                    "legacy migration %r/%r not in canonical manifest — treated as "
                    "instance-local, left unmanaged",
                    legacy_version,
                    display_filename,
                )
                unmanaged.append((str(legacy_version), display_filename))
                continue

        if legacy_checksum and str(legacy_checksum) != migration.checksum:
            raise MigrationDriftError(
                f"Legacy migration drift for {migration.migration_id}: "
                f"database={legacy_checksum}, file={migration.checksum}"
            )

        _insert_history(
            conn,
            migration,
            applied_at=applied_at,
            reconciled_from_legacy=True,
        )

    return unmanaged


def _prepare_history(conn: Any, migrations: list[Migration]) -> list[tuple[str, str]]:
    _ensure_history_table(conn)
    unmanaged = _reconcile_legacy_history(conn, migrations)
    conn.commit()
    return unmanaged


def _applied(conn: Any) -> dict[str, AppliedMigration]:
    cursor = conn.cursor()
    cursor.execute(
        f"""
        SELECT migration_id, version, filename, source, applied_at, checksum,
               reconciled_from_legacy, adopted_from
        FROM {_HISTORY_TABLE}
        ORDER BY applied_at, migration_id
        """
    )
    return {
        row[0]: AppliedMigration(
            migration_id=row[0],
            version=row[1],
            filename=row[2],
            source=row[3],
            applied_at=row[4],
            checksum=row[5],
            reconciled_from_legacy=bool(row[6]),
            adopted_from=row[7],
        )
        for row in cursor.fetchall()
    }


def _validate_history(migrations: list[Migration], applied: dict[str, AppliedMigration]) -> None:
    discovered = {migration.migration_id: migration for migration in migrations}
    ahead: list[str] = []
    for migration_id, record in applied.items():
        migration = discovered.get(migration_id)
        if migration is None:
            if newer_than_manifest(migrations, record.version):
                ahead.append(migration_id)
                continue
            raise MigrationHistoryError(
                f"Applied migration {migration_id!r} is missing from the canonical manifest"
            )
        mismatches: list[str] = []
        if record.filename != migration.filename:
            mismatches.append(f"filename database={record.filename!r} file={migration.filename!r}")
        if record.version != migration.version:
            mismatches.append(f"version database={record.version!r} file={migration.version!r}")
        if record.source != migration.source:
            mismatches.append(f"source database={record.source!r} file={migration.source!r}")
        if record.checksum != migration.checksum:
            mismatches.append(f"checksum database={record.checksum!r} file={migration.checksum!r}")
        if mismatches:
            raise MigrationDriftError(
                f"Applied migration {migration_id!r} has drifted: " + "; ".join(mismatches)
            )
    if not ahead:
        return
    pending = [m.migration_id for m in migrations if m.migration_id not in applied]
    if pending:
        raise MigrationHistoryError(
            f"Applied migration(s) {', '.join(ahead)} are newer than this release, but its "
            f"own {pending[0]} is pending: the ledger is not this release's chain plus a "
            "later release's, so it is not a rollback this runner can start on"
        )
    logger.warning(
        "Schema is ahead of this release: %s applied but not shipped here. Starting "
        "anyway (strictly newer than the manifest, so a later release's forward "
        "migrations); roll forward to clear this.",
        ", ".join(ahead),
    )


def _select_migrations(migrations: list[Migration], selector: str | None) -> list[Migration]:
    if selector is None:
        return migrations

    exact = [
        migration
        for migration in migrations
        if selector in {migration.migration_id, migration.filename}
    ]
    if exact:
        return exact

    version_matches = [migration for migration in migrations if migration.version == selector]
    if len(version_matches) == 1:
        return version_matches
    if len(version_matches) > 1:
        choices = ", ".join(migration.migration_id for migration in version_matches)
        raise MigrationSelectionError(
            f"Migration version {selector!r} is ambiguous; use one of: {choices}"
        )
    raise MigrationSelectionError(f"Unknown migration selector: {selector!r}")


def status(
    migrations_dir: Path | None = None,
    *,
    connection: Any | None = None,
) -> list[dict[str, Any]]:
    """Return canonical migration status, including drift/missing history."""

    migrations = _discover(migrations_dir)
    with _connection(connection) as conn, _advisory_lock(conn):
        unmanaged = _prepare_history(conn, migrations)
        applied = _applied(conn)
        pending_exists = any(migration.migration_id not in applied for migration in migrations)
        baseline_unadopted = (
            pending_exists and _ledger_is_unverified(applied) and _baseline_schema_present(conn)
        )

    rows: list[dict[str, Any]] = []
    discovered_ids = {migration.migration_id for migration in migrations}
    baseline_id = migrations[0].migration_id
    for migration in migrations:
        record = applied.get(migration.migration_id)
        row_status = "pending"
        applied_at = None
        if record is not None:
            applied_at = record.applied_at
            row_status = "applied"
            if (
                record.filename != migration.filename
                or record.version != migration.version
                or record.source != migration.source
                or record.checksum != migration.checksum
            ):
                row_status = "DRIFT"
        row: dict[str, Any] = {
            "migration_id": migration.migration_id,
            "version": migration.version,
            "filename": migration.filename,
            "source": migration.source,
            "status": row_status,
            "applied_at": applied_at,
        }
        # The baseline's own row carries the warning: one row per manifest
        # entry, so a caller counting rows still counts migrations.
        if baseline_unadopted and migration.migration_id == baseline_id:
            row["status"] = BASELINE_UNADOPTED_STATUS
            row["message"] = BASELINE_UNADOPTED_MESSAGE
        rows.append(row)

    for migration_id, record in applied.items():
        if migration_id not in discovered_ids:
            rows.append(
                {
                    "migration_id": migration_id,
                    "version": record.version,
                    "filename": record.filename,
                    "source": record.source,
                    "status": (
                        AHEAD_STATUS
                        if newer_than_manifest(migrations, record.version)
                        else "MISSING"
                    ),
                    "applied_at": record.applied_at,
                }
            )

    for legacy_version, legacy_filename in unmanaged:
        rows.append(
            {
                "migration_id": f"unmanaged:{legacy_filename or legacy_version}",
                "version": legacy_version,
                "filename": legacy_filename,
                "source": "",
                "status": "unmanaged",
                "applied_at": None,
            }
        )
    return rows


#: PostgreSQL's SQLSTATE for insufficient_privilege. Matched on the code rather
#: than the exception class so callers need not import psycopg2.
INSUFFICIENT_PRIVILEGE = "42501"


class LedgerNotInitialisedError(MigrationError):
    """The ledger table does not exist, so nothing has ever been recorded."""


def readonly_status(
    migrations_dir: Path | None = None,
    *,
    connection: Any | None = None,
) -> list[dict[str, Any]]:
    """The same verdicts as :func:`status`, using SELECT only.

    ``status()`` creates the ledger table if absent and takes an advisory lock.
    The recommended deployment runs its services as a role that can do
    neither, with migrations applied by the schema owner -- so on exactly the
    correctly configured instance, ``status()`` raises.

    What this path CANNOT do, and why it is a fallback rather than the
    implementation: it does not reconcile the legacy numeric ledger and does
    not notice an unadopted baseline. Both need writes. Where ``status()``
    works it stays the authority.
    """
    migrations = _discover(migrations_dir)
    with _connection(connection) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT to_regclass(%s)", (_HISTORY_TABLE,))
        found = cursor.fetchone()
        if not found or found[0] is None:
            raise LedgerNotInitialisedError(_HISTORY_TABLE)
        cursor.execute(  # noqa: S608 - the table name is a module constant
            f"SELECT migration_id, version, filename, source, checksum, applied_at "  # noqa: S608
            f"FROM {_HISTORY_TABLE}"
        )
        applied = {str(row[0]): row for row in cursor.fetchall()}

    rows: list[dict[str, Any]] = []
    discovered: set[str] = set()
    for migration in migrations:
        discovered.add(migration.migration_id)
        record = applied.get(migration.migration_id)
        if record is None:
            rows.append({"migration_id": migration.migration_id, "status": "pending"})
            continue
        drifted = (
            record[1] != migration.version
            or record[2] != migration.filename
            or record[3] != migration.source
            or record[4] != migration.checksum
        )
        rows.append(
            {
                "migration_id": migration.migration_id,
                "status": "DRIFT" if drifted else "applied",
            }
        )
    rows.extend(
        {
            "migration_id": migration_id,
            "status": (
                AHEAD_STATUS if newer_than_manifest(migrations, str(record[1])) else "MISSING"
            ),
        }
        for migration_id, record in applied.items()
        if migration_id not in discovered
    )
    return rows


@dataclass(frozen=True)
class LedgerVerdict:
    """What a set of status rows means, for anything that reports on them.

    ``broken`` is ``DRIFT``/``MISSING`` (``"<id> (<STATUS>)"``), which no
    amount of applying fixes; ``ahead`` is a later release's rows, which the
    migrator refuses beside a pending one of this release's; and an unadopted
    baseline is refused by ``apply()`` until it is adopted. ``conflicts`` is
    what makes a ledger one ``genus migrate`` cannot fix: every broken row, an
    unadopted baseline, and AHEAD rows ONLY beside a pending migration. AHEAD
    alone is what a supported rollback leaves -- the release starts with a
    warning (see the module header) -- so it is not a conflict.
    """

    pending: list[str]
    broken: list[str]
    ahead: list[str]
    baseline_unadopted: list[str]

    @property
    def conflicts(self) -> list[str]:
        return [
            *self.broken,
            *(f"{mid} ({AHEAD_STATUS})" for mid in (self.ahead if self.pending else [])),
            *(f"{mid} ({BASELINE_UNADOPTED_STATUS})" for mid in self.baseline_unadopted),
        ]


def classify(rows: list[dict[str, Any]]) -> LedgerVerdict:
    """Sort status rows into the verdicts callers act on."""

    def _ids(*statuses: str) -> list[str]:
        return [str(row["migration_id"]) for row in rows if row.get("status") in statuses]

    return LedgerVerdict(
        pending=_ids("pending"),
        broken=[
            f"{row['migration_id']} ({row['status']})"
            for row in rows
            if row.get("status") in {"DRIFT", "MISSING"}
        ],
        ahead=_ids(AHEAD_STATUS),
        baseline_unadopted=_ids(BASELINE_UNADOPTED_STATUS),
    )


def status_with_fallback(
    migrations_dir: Path | None = None,
    *,
    connection: Any | None = None,
    readonly_connection: Callable[[], AbstractContextManager[Any]] | None = None,
) -> list[dict[str, Any]]:
    """Ledger status through :func:`status` where the role may, by SELECT where not.

    A role's privileges decide HOW the question is asked, never WHETHER it is
    answered: only SQLSTATE 42501 falls back; any other error propagates.
    ``readonly_connection`` is a connection factory for the fallback (the
    doctor passes its own); without one the fallback uses ``connection``.
    """
    try:
        return status(migrations_dir, connection=connection)
    except Exception as exc:
        if getattr(exc, "pgcode", "") != INSUFFICIENT_PRIVILEGE:
            raise
    if readonly_connection is None:
        return readonly_status(migrations_dir, connection=connection)
    with readonly_connection() as conn:
        return readonly_status(migrations_dir, connection=conn)


def apply(
    version: str | None = None,
    dry_run: bool = False,
    migrations_dir: Path | None = None,
    *,
    connection: Any | None = None,
    adopt_baseline: bool = False,
    adopt_through: str | None = None,
) -> list[str]:
    """Apply selected pending migrations and return their immutable IDs.

    ``version`` is retained for API compatibility, but accepts the preferred
    full migration ID or filename.  A numeric prefix works only when unique.

    ``adopt_baseline`` covers databases whose schema was created by the retired
    ``docker-entrypoint-initdb.d`` mount: the ledger is empty but the baseline
    already ran.  The flag records the manifest's first migration as applied
    *without executing it*, then continues with the rest of the chain.  Without
    the flag such a database is refused outright — replaying the baseline over
    live data is exactly the accident this guard prevents.

    ``adopt_through`` names the last migration the schema already holds and
    adopts everything up to and including it, again without executing.  It
    implies ``adopt_baseline`` and is the answer when the ledger's only
    evidence is the legacy table and no side-ledger survives to bound the
    adoption.
    """

    migrations = _discover(migrations_dir)
    selected = _select_migrations(migrations, version)
    # Validate before touching the database: an unknown id is a mistake whether
    # or not the adoption path ends up being reached.
    through_ids = _resolve_adopt_through(migrations, adopt_through)

    if dry_run:
        for migration in selected:
            print(
                f"-- {migration.migration_id} "
                f"({migration.source}/{migration.filename}, sha256={migration.checksum})"
            )
            print(_strip_outer_transaction(migration.path.read_text(encoding="utf-8")))
        return [migration.migration_id for migration in selected]

    with _connection(connection) as conn, _advisory_lock(conn):
        _prepare_history(conn, migrations)
        applied = _applied(conn)
        _validate_history(migrations, applied)
        to_apply = [migration for migration in selected if migration.migration_id not in applied]

        # Only a replay can hurt, so the guard is skipped when nothing is
        # pending — an unverified but complete ledger has nothing to re-run.
        adoption_requested = adopt_baseline or adopt_through is not None
        if to_apply and _ledger_is_unverified(applied) and _baseline_schema_present(conn):
            if not adoption_requested:
                raise MigrationHistoryError(BASELINE_UNADOPTED_MESSAGE)
            for migration_id, adoption_source in _adopt_without_executing(
                conn, migrations, applied, through_ids
            ):
                print(f"Adopted {migration_id} into the ledger from {adoption_source}.")
            applied = _applied(conn)
            _validate_history(migrations, applied)
            to_apply = [
                migration for migration in selected if migration.migration_id not in applied
            ]
        elif adoption_requested:
            # Say so rather than no-op quietly: a flag that did nothing must not
            # be indistinguishable from a flag that worked.
            flags = ["--adopt-baseline"] if adopt_baseline else []
            if adopt_through is not None:
                flags.append(f"--adopt-through {adopt_through}")
            print(
                f"{' and '.join(flags)} ignored: this database needs no adoption "
                "(its ledger already has history this runner wrote or you adopted)."
            )

        if not to_apply:
            print("Nothing to apply.")
            return []

        applied_ids: list[str] = []
        for migration in to_apply:
            sql = _strip_outer_transaction(migration.path.read_text(encoding="utf-8"))
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                _insert_history(conn, migration)
                conn.commit()
            except Exception as error:
                conn.rollback()
                print(f"FAILED {migration.filename}: {error}", file=sys.stderr)
                raise
            print(f"Applied {migration.filename} ({migration.migration_id})")
            applied_ids.append(migration.migration_id)
        if applied_ids:
            # Anything that caches "this schema object does not exist yet"
            # has just been made wrong by this call. In-process callers
            # (`genus doctor --fix`, tests, an embedded migrate) would
            # otherwise keep the stale answer for the life of the process;
            # a separate `genus migrate` process is covered by the caches'
            # own expiry instead, since nothing here can reach it.
            from robothor.goals.compat import reset_probe

            reset_probe()
        return applied_ids


def main() -> None:
    """Module CLI entry point."""

    args = sys.argv[1:]
    try:
        if not args or args[0] == "status":
            rows = status()
            print(f"{'Migration ID':<38} {'Source':<8} {'Status':<18} {'Applied At'}")
            print("-" * 90)
            for row in rows:
                applied_at = str(row["applied_at"])[:19] if row["applied_at"] else ""
                print(
                    f"{row['migration_id']:<38} {row['source']:<8} {row['status']:<18} {applied_at}"
                )
                message = row.get("message")
                if message:
                    print(f"  {message}")
            print()
            print(f"Manifest: {manifest_count()} migration(s).")
        elif args[0] == "apply":
            selector: str | None = None
            adopt_through: str | None = None
            rest = list(args[1:])
            while rest:
                argument = rest.pop(0)
                if argument == "--adopt-through":
                    if not rest:
                        print("--adopt-through requires a migration id", file=sys.stderr)
                        raise SystemExit(1)
                    adopt_through = rest.pop(0)
                elif argument.startswith("--adopt-through="):
                    adopt_through = argument.split("=", 1)[1]
                elif argument in {"--dry-run", "--adopt-baseline"}:
                    continue
                elif selector is None:
                    selector = argument
            apply(
                version=selector,
                dry_run="--dry-run" in args,
                adopt_baseline="--adopt-baseline" in args,
                adopt_through=adopt_through,
            )
        else:
            print(f"Unknown command: {args[0]}", file=sys.stderr)
            print(
                "Usage: python -m robothor.db.migrate [status|apply [ID] [--dry-run] "
                "[--adopt-baseline] [--adopt-through MIGRATION_ID]]"
            )
            raise SystemExit(1)
    except MigrationError as error:
        print(f"Migration error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
