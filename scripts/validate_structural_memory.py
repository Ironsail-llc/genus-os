"""Validate the configured workspace's operator-managed structural manifest.

Reads the fixed protected path and hashes bounded repository sources. It
prints status and record IDs, never source contents or claim summaries.
"""

from __future__ import annotations

import json
from pathlib import Path

from robothor.memory.structural_manifest import StructuralManifestProvider


def operator_workspace() -> Path:
    """Use the configured operator workspace, never a caller-selected root."""
    from robothor.config import get_config

    return Path(get_config().workspace)


def manifest_path(workspace: Path) -> Path:
    return workspace / "brain" / "workflows" / ".structural-manifest.json"


def main() -> int:
    workspace = Path(operator_workspace())
    manifest = manifest_path(workspace)
    if not manifest.is_file():
        print(json.dumps({"error": "structural manifest not installed"}))
        return 1
    try:
        provider = StructuralManifestProvider.from_file(
            manifest,
            source_root=workspace,
            source_prefix="repos",
        )
        report = provider.audit_sources()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": "structural manifest invalid", "type": type(exc).__name__}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0 if not report["stale_ids"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
