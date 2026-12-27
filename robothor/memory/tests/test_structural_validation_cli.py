"""Operator validation is useful before any structural recall consumer exists."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from robothor.memory.structural import compute_source_hash
from scripts import validate_structural_memory

if TYPE_CHECKING:
    from pathlib import Path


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


def test_manifest_corrupted_after_load_does_not_report_a_clean_audit(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _source, manifest = _fixture(tmp_path)
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: tmp_path)
    real_load = validate_structural_memory.StructuralManifestProvider.from_file

    def edit_after_load(*args, **kwargs):
        provider = real_load(*args, **kwargs)
        manifest.write_text("{malformed")
        return provider

    monkeypatch.setattr(
        validate_structural_memory.StructuralManifestProvider,
        "from_file",
        edit_after_load,
    )
    assert validate_structural_memory.main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "error": "structural manifest invalid",
        "type": "JSONDecodeError",
    }


def test_operator_workspace_symlink_alias_keeps_repository_confinement(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "workspace-alias"
    alias.symlink_to(actual, target_is_directory=True)
    _source, manifest = _fixture(alias)
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: alias)
    assert validate_structural_memory.main() == 0
    assert json.loads(capsys.readouterr().out)["current"] == 1

    outside = tmp_path / "outside.txt"
    outside.write_text("not a repository source\n")
    linked = actual / "repos" / "example" / "src" / "linked.txt"
    linked.symlink_to(outside)
    raw = json.loads(manifest.read_text())
    raw["records"][0]["sources"][0]["path"] = "repos/example/src/linked.txt"
    raw["records"][0]["sources"][0]["sha256"] = compute_source_hash(outside.read_bytes())
    manifest.write_text(json.dumps(raw))
    assert validate_structural_memory.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "structural manifest invalid"


def test_operator_validator_rejects_nonrepository_and_hidden_sources(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _source, manifest = _fixture(tmp_path)
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: tmp_path)
    raw = json.loads(manifest.read_text())
    for forbidden in ("brain/workflows/note.txt", "repos/example/.env"):
        raw["records"][0]["sources"][0]["path"] = forbidden
        manifest.write_text(json.dumps(raw))
        assert validate_structural_memory.main() == 1
        report = json.loads(capsys.readouterr().out)
        assert report["error"] == "structural manifest invalid"
        assert "Synthetic service owns" not in json.dumps(report)


def test_free_text_record_id_cannot_reach_stale_id_output(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    source, manifest = _fixture(tmp_path)
    raw = json.loads(manifest.read_text())
    raw["records"][0]["id"] = "synthetic private note: keep this out of logs"
    manifest.write_text(json.dumps(raw))
    source.write_text("Changed source.\n")
    monkeypatch.setattr(validate_structural_memory, "operator_workspace", lambda: tmp_path)

    assert validate_structural_memory.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["error"] == "structural manifest invalid"
    assert "private note" not in json.dumps(report)
