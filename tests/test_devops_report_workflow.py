"""docs/workflows/devops-report-pipeline.yaml: an instance that works from a
checkout runs this tracked file as it is."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[1] / "docs" / "workflows" / "devops-report-pipeline.yaml"
)


@pytest.mark.parametrize(
    ("step_id", "setting"),
    [("collect-jira", "DEVOPS_JIRA_PROJECTS"), ("collect-github", "DEVOPS_GITHUB_REPOS")],
)
def test_the_collector_sees_only_the_instances_own_list(
    step_id: str, setting: str, tmp_path: Path
) -> None:
    """A list written into the command would win over the instance's setting."""
    python = tmp_path / "robothor" / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\necho "${setting}"\n')
    python.chmod(0o755)
    steps = {step["id"]: step for step in yaml.safe_load(WORKFLOW.read_text())["steps"]}

    for own_list in ("the-instance's-own", ""):
        seen = subprocess.run(
            ["sh", "-c", steps[step_id]["tool_args"]["command"]],
            env={**os.environ, "HOME": str(tmp_path), setting: own_list},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert seen == own_list
