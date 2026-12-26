"""Operator validation is useful before any structural recall consumer exists."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from robothor.memory.structural import compute_source_hash
from scripts import validate_structural_memory


def _fixture(root: Path) -> tuple[Path, Path]:
    source = root / "repos" / "example" / "src" / "service.txt"
    source.parent.mkdir(parents=True)
    source.write_text("Synthetic service owns the queue.\n")
    manifest = root / "brain" / "workflows" / ".structural-manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "records": [
                    {
                        "id": "queue-owner",
                        "tenant_id": "example-tenant",
                        "kind": "invariant",
                        "scope": "agent:example-agent",
                        "subject": "synthetic-queue",
                        "summary": "Synthetic service owns the queue.",
                        "observed_at": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                        "sources": [
                            {
                                "path": "repos/example/src/service.txt",
                                "sha256": compute_source_hash(source.read_bytes()),
                            }
                        ],
                    }
                ],
            }
        )
    )
    return source, manifest


def test_validation_reports_counts_without_claim_or_source_text(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    source, _manifest = _fixture(tmp_path)
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: tmp_path)
    assert validate_structural_memory.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {"current": 1, "records": 1, "stale_ids": []}
    assert "Synthetic service owns" not in json.dumps(report)

    source.write_text("The queue moved.\n")
    assert validate_structural_memory.main() == 1
    assert json.loads(capsys.readouterr().out)["stale_ids"] == ["queue-owner"]


def test_missing_manifest_is_an_error(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: tmp_path)
    assert validate_structural_memory.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "structural manifest not installed"
