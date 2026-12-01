"""Reinstalling the shipped email-responder keeps the instance's own instructions.

An instance can point its email-responder manifest at its own instruction file,
``brain/agents/EMAIL_RESPONDER.md``. The installer treats a file that the agent's
own installed manifest declares as an update it may replace, so a bundle that
declared that same path would overwrite the operator's instructions every time
the standard preset was rerun, without a prompt. The bundle writes its own
starter file instead, and the instance file survives.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from robothor.templates.catalog import Catalog
from robothor.templates.installer import install

REPO = Path(__file__).resolve().parents[3]
CATALOG_DIR = REPO / "templates" / "agents"
SCHEMA_PATH = REPO / "docs" / "agents" / "schema.yaml"
INSTANCE_INSTRUCTIONS = "brain/agents/EMAIL_RESPONDER.md"
OPERATOR_TEXT = "# Email responder\n\nAlice's own rules: reply to Bob within a day.\n"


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


def test_reinstall_leaves_the_instance_instruction_file_alone(workspace):
    (workspace / "docs" / "agents" / "email-responder.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "email-responder",
                "name": "Email Responder",
                "description": "the instance's installed responder",
                "version": "1.0.0",
                "department": "email",
                "instruction_file": INSTANCE_INSTRUCTIONS,
            }
        )
    )
    instance_file = workspace / INSTANCE_INSTRUCTIONS
    instance_file.write_text(OPERATOR_TEXT)

    template_path = Catalog(CATALOG_DIR).find_template("email-responder")
    assert template_path is not None

    install(
        str(template_path),
        overrides={},
        auto_yes=True,
        instance_dir=workspace / ".robothor",
        repo_root=workspace,
    )

    assert instance_file.read_text() == OPERATOR_TEXT
