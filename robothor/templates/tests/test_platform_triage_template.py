"""End-to-end template tests for the shipped ``platform-triage`` A2A receiver bundle."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from robothor.a2a.card import compile_agent_card
from robothor.engine import manifest_schema
from robothor.engine.config import load_agent_config
from robothor.engine.models import DeliveryMode
from robothor.engine.tools.registry import builtin_schema_names
from robothor.templates.catalog import Catalog
from robothor.templates.installer import install
from robothor.templates.manifest_checks import load_schema, validate_agent
from robothor.templates.validators import validate_bundle

REPO = Path(__file__).resolve().parents[3]
CATALOG_DIR = REPO / "templates" / "agents"
BUNDLE_DIR = CATALOG_DIR / "engineering" / "platform-triage"
SCHEMA_PATH = REPO / "docs" / "agents" / "schema.yaml"
HAS_A2A_SDK = importlib.util.find_spec("a2a") is not None


@pytest.fixture
def real_catalog() -> Catalog:
    return Catalog(CATALOG_DIR)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    (ws / "docs" / "agents").mkdir(parents=True)
    (ws / "brain" / "agents").mkdir(parents=True)
    (ws / ".robothor").mkdir(parents=True)
    (ws / "brain" / "AGENTS.md").write_text("# Agents\n")
    (ws / "brain" / "TOOLS.md").write_text("# Tools\n")
    (ws / "templates" / "agents").mkdir(parents=True)
    shutil.copy(CATALOG_DIR / "_defaults.yaml", ws / "templates" / "agents" / "_defaults.yaml")
    (ws / "docs" / "agents" / "schema.yaml").write_text(SCHEMA_PATH.read_text())
    return ws


def test_catalog_registers_platform_triage_under_engineering(real_catalog: Catalog) -> None:
    eng_agents = real_catalog.get_department_agents("engineering")
    assert "platform-triage" in eng_agents
    resolved = real_catalog.find_template("platform-triage")
    assert resolved == BUNDLE_DIR


def test_bundle_files_exist_and_pass_validators() -> None:
    required_files = (
        "manifest.template.yaml",
        "instructions.template.md",
        "setup.yaml",
        "programmatic.json",
        "SKILL.md",
    )
    for filename in required_files:
        assert (BUNDLE_DIR / filename).is_file(), f"Missing bundle file: {filename}"

    issues = validate_bundle(BUNDLE_DIR)
    errors = [issue for issue in issues if issue.level == "error"]
    assert errors == [], f"Bundle validation errors: {errors}"

    meta = json.loads((BUNDLE_DIR / "programmatic.json").read_text())
    assert meta["id"] == "platform-triage"
    assert meta["department"] == "engineering"
    assert meta["format"] == "robothor-native/v1"


def test_install_renders_clean_manifest_instructions_and_passes_schema(
    real_catalog: Catalog, workspace: Path
) -> None:
    template_path = real_catalog.find_template("platform-triage")
    assert template_path is not None

    result = install(
        str(template_path),
        overrides={
            "jira_project": "ENG",
            "accepts_from": ["tenant-a:agent-alpha"],
        },
        auto_yes=True,
        instance_dir=workspace / ".robothor",
        repo_root=workspace,
    )
    assert result["agent_id"] == "platform-triage"

    manifest_path = workspace / "docs" / "agents" / "platform-triage.yaml"
    instruction_path = workspace / "brain" / "agents" / "PLATFORM_TRIAGE.md"
    assert manifest_path.is_file()
    assert instruction_path.is_file()

    manifest_text = manifest_path.read_text()
    instruction_text = instruction_path.read_text()
    assert "{{" not in manifest_text, f"Unresolved placeholder in manifest: {manifest_text}"
    assert "{{" not in instruction_text, (
        f"Unresolved placeholder in instructions: {instruction_text}"
    )

    # Fleet defaults (what `genus init` writes; templates name no model)
    (workspace / "docs" / "agents" / "_defaults.yaml").write_text(
        "model:\n  primary: openrouter/openai/gpt-5.4\n  fallbacks: []\n",
        encoding="utf-8",
    )

    # Validate against both template manifest_checks and engine manifest_schema
    raw_manifest = yaml.safe_load(manifest_text)
    _schema, required_fields, departments = load_schema(SCHEMA_PATH)
    assert required_fields
    assert raw_manifest.get("department") in departments

    results = validate_agent(
        raw_manifest,
        all_manifests={"platform-triage": raw_manifest},
        registered_tools=builtin_schema_names(),
        repo_root=workspace,
    )
    failures = [(r.check_id, r.message, r.details) for r in results if r.status == "FAIL"]
    assert failures == [], f"Template manifest checks failed: {failures}"

    engine_issues = [
        i
        for i in manifest_schema.validate(raw_manifest)
        if i.severity == "error" or i.code == "unknown_key"
    ]
    assert engine_issues == [], f"Engine manifest schema issues: {engine_issues}"

    # Verify instructions carry one-open-bug dedup, comment, status-check, & non-PHI contract guidance
    for expected_token in (
        "jira_search",
        "jira_get_issue",
        "jira_create_issue",
        "jira_add_comment",
        "check-platform-bug",
        "statusCategory != Done",
        "correlation_ref",
        "component",
        "severity",
        "error_code",
        "ENG",
    ):
        assert expected_token in instruction_text


def test_install_with_default_variables_and_verify_least_privilege_and_a2a_card(
    real_catalog: Catalog, workspace: Path
) -> None:
    template_path = real_catalog.find_template("platform-triage")
    assert template_path is not None

    install(
        str(template_path),
        overrides={},
        auto_yes=True,
        instance_dir=workspace / ".robothor",
        repo_root=workspace,
    )

    cfg = load_agent_config("platform-triage", workspace / "docs" / "agents")
    assert cfg is not None
    assert cfg.id == "platform-triage"
    assert cfg.name == "Platform Triage"
    assert cfg.department == "engineering"
    assert cfg.service_role == "platform_triage"

    # Least-privilege tools_allowed
    assert cfg.tools_allowed == [
        "jira_search",
        "jira_get_issue",
        "jira_create_issue",
        "jira_add_comment",
        "create_task",
        "update_task",
        "resolve_task",
    ]
    assert cfg.tools_denied == []

    # Schedule / delivery / protocol posture
    assert cfg.cron_expr == ""
    assert cfg.timeout_seconds == 300
    assert cfg.max_iterations == 8
    assert cfg.session_target == "isolated"
    assert cfg.delivery_mode == DeliveryMode.NONE
    assert cfg.task_protocol is False

    # A2A config
    assert cfg.a2a.exposed is True
    assert cfg.a2a.visibility == "org"
    assert cfg.a2a.accepts_from == ()
    assert len(cfg.a2a.skills) == 2
    skill_ids = [s.id for s in cfg.a2a.skills]
    assert skill_ids == ["file-platform-bug", "check-platform-bug"]
    skill = cfg.a2a.skills[0]
    assert skill.id == "file-platform-bug"
    assert skill.name == "File Platform Bug"
    assert skill.tags == ("engineering", "triage", "bugs")
    assert skill.input_modes == ("application/json",)
    assert skill.output_modes == ("application/json",)
    check_skill = cfg.a2a.skills[1]
    assert check_skill.id == "check-platform-bug"
    assert check_skill.input_modes == ("application/json",)
    assert check_skill.output_modes == ("application/json",)

    # Compiled AgentCard passes strict a2a-sdk v1.0 protobuf validation
    card = compile_agent_card(cfg, base_url="https://engine.example.com", tenant_id="tenant-a")
    wire = card.to_wire_dict()
    assert wire["name"] == "Platform Triage"
    assert [s["id"] for s in wire["skills"]] == ["file-platform-bug", "check-platform-bug"]
    assert wire["skills"][0]["tags"] == ["engineering", "triage", "bugs"]
    assert wire["skills"][0]["inputModes"] == ["application/json"]
    assert wire["skills"][0]["outputModes"] == ["application/json"]

    if not HAS_A2A_SDK:
        if os.environ.get("CI"):
            pytest.fail("a2a-sdk must be installed in CI for AgentCard conformance validation")
        pytest.skip("a2a-sdk not installed locally")

    import a2a.types as sdk
    from google.protobuf import json_format

    proto_card = sdk.AgentCard()
    json_format.ParseDict(wire, proto_card, ignore_unknown_fields=False)
    assert proto_card.name == "Platform Triage"
    assert proto_card.skills[0].id == "file-platform-bug"


def test_migration_204_seeds_platform_triage_role_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Migration 204 seeds narrow __default__ role_permissions for platform_triage."""
    from robothor.engine import permissions

    mig_sql = (REPO / "crm" / "migrations" / "204_a2a_phi_gate_hardening.sql").read_text()
    manifest_text = (BUNDLE_DIR / "manifest.template.yaml").read_text()
    assert "role_permissions" in mig_sql
    assert "'platform_triage'" in mig_sql

    allowed_tools = [
        "jira_search",
        "jira_get_issue",
        "jira_create_issue",
        "jira_add_comment",
        "create_task",
        "update_task",
        "resolve_task",
    ]
    for tool in allowed_tools:
        assert f"- {tool}" in manifest_text
        assert f"'{tool}'" in mig_sql, f"Migration 204 must seed role_permissions allow for {tool}"
    assert "'*'" in mig_sql and "'deny'" in mig_sql

    seeded_rows = [(tool, "allow", "__default__") for tool in allowed_tools] + [
        ("*", "deny", "__default__")
    ]
    permissions.invalidate_permission_cache()
    monkeypatch.setattr(
        permissions,
        "_cached_rows",
        lambda key, _sql, _params: (
            seeded_rows if key[0] == "role_permissions" and key[2] == "platform_triage" else []
        ),
    )
    try:
        for tool in allowed_tools:
            assert permissions.check_tool_permission("platform_triage", "tenant-a", tool) is None
        denial = permissions.check_tool_permission("platform_triage", "tenant-a", "exec")
        assert denial is not None and "denied" in denial.lower()
    finally:
        permissions.invalidate_permission_cache()
