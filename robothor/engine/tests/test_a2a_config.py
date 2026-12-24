"""Tests for A2A manifest config, schema, event bus stream, metrics, and retention."""

from __future__ import annotations

from robothor.engine import manifest_schema, metrics, retention
from robothor.engine.config import manifest_to_agent_config
from robothor.events.bus import VALID_STREAMS


def test_manifest_to_agent_config_parses_a2a_block() -> None:
    manifest = {
        "id": "agent-beta",
        "name": "Agent Beta",
        "description": "Structured worker",
        "version": "2026-01-01",
        "department": "operations",
        "a2a": {
            "exposed": True,
            "visibility": "federation",
            "accepts_from": ["agent-alpha", "agent-gamma"],
            "skills": [
                {
                    "id": "audit-check",
                    "name": "Audit Check",
                    "description": "Run consistency checks",
                    "tags": ["audit", "ops"],
                    "input_modes": ["text/plain", "application/json"],
                    "output_modes": ["application/json"],
                    "examples": ["Check latest batch"],
                }
            ],
        },
    }

    cfg = manifest_to_agent_config(manifest)
    assert cfg.a2a.exposed is True
    assert cfg.a2a.visibility == "federation"
    assert cfg.a2a.accepts_from == ("agent-alpha", "agent-gamma")
    assert len(cfg.a2a.skills) == 1
    skill = cfg.a2a.skills[0]
    assert skill.id == "audit-check"
    assert skill.tags == ("audit", "ops")
    assert skill.output_modes == ("application/json",)


def test_manifest_to_agent_config_a2a_defaults() -> None:
    cfg = manifest_to_agent_config({"id": "agent-alpha", "name": "Agent Alpha"})
    assert cfg.a2a.exposed is False
    assert cfg.a2a.visibility == "local"
    assert cfg.a2a.accepts_from == ()
    assert cfg.a2a.skills == ()


def test_manifest_schema_accepts_a2a_block() -> None:
    manifest = {
        "id": "agent-beta",
        "name": "Agent Beta",
        "description": "Structured worker",
        "version": "2026-01-01",
        "department": "operations",
        "a2a": {
            "exposed": True,
            "visibility": "local",
            "accepts_from": ["agent-alpha"],
            "skills": [
                {
                    "id": "summarize",
                    "name": "Summarize",
                    "description": "Summarize inputs",
                    "tags": ["summary"],
                }
            ],
        },
    }
    issues = manifest_schema.validate(manifest)
    a2a_issues = [i for i in issues if i.path.startswith("a2a")]
    assert a2a_issues == [], f"Unexpected schema issues on a2a block: {a2a_issues}"


def test_event_bus_includes_a2a_stream() -> None:
    assert "a2a" in VALID_STREAMS


def test_retention_includes_a2a_tasks_90_days() -> None:
    assert "a2a_tasks" in retention.RETENTION_POLICY
    policy = retention.RETENTION_POLICY["a2a_tasks"]
    assert policy["days"] == 90
    assert "TASK_STATE_COMPLETED" in (policy.get("extra_where") or "")


def test_metrics_export_a2a_counters_and_histogram() -> None:
    assert hasattr(metrics, "A2A_TASKS_TOTAL")
    assert hasattr(metrics, "A2A_TASK_DURATION")
    assert metrics.A2A_TASKS_TOTAL._name == "robothor_a2a_tasks"
    assert metrics.A2A_TASK_DURATION._name == "robothor_a2a_task_duration_seconds"
    metrics.record_a2a_task("agent-beta", "local", "TASK_STATE_COMPLETED")
    metrics.record_a2a_task_duration("agent-beta", "local", 1.25)
