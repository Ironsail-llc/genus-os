"""CI runs the unit suite in parallel parts, and together they run all of it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
# One test starts three pytest processes, each allowed 60 s.
pytestmark = pytest.mark.timeout(200)

SAMPLE = "tests/test_instance_leak_check.py"


def _collect(part: str | None) -> list[str]:

    env = {k: v for k, v in os.environ.items() if k != "CI_TEST_PART"}
    if part is not None:
        env["CI_TEST_PART"] = part
    run = subprocess.run(
        [sys.executable, "-m", "pytest", SAMPLE, "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return [line for line in run.stdout.splitlines() if "::" in line]


def _ci_jobs() -> dict:
    return yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def test_the_parts_together_run_every_test_exactly_once():
    whole = _collect(None)
    parts = [_collect(f"{n}/2") for n in (1, 2)]

    assert all(parts), "a part collected nothing"
    assert sorted(parts[0] + parts[1]) == sorted(whole)


def test_ci_runs_every_part():
    job = _ci_jobs()["test-part"]
    matrix = job["strategy"]["matrix"]
    run = next(s for s in job["steps"] if "CI_TEST_PART" in s.get("env", {}))
    total = int(run["env"]["CI_TEST_PART"].rsplit("/", 1)[1])

    assert matrix["part"] == list(range(1, total + 1))


def test_the_required_check_runs_even_when_a_part_fails():
    # A job skipped because its dependency failed counts as passing for branch
    # protection, so the check must run and fail by itself.
    job = _ci_jobs()["test"]

    assert job["needs"] == "test-part"
    assert job["if"] == "${{ !cancelled() }}"
    first = job["steps"][0]
    assert first["env"] == {"RESULT": "${{ needs.test-part.result }}"}
    assert '"$RESULT" != success' in first["run"]
    assert (
        job["strategy"]["matrix"]["python-version"]
        == (_ci_jobs()["test-part"]["strategy"]["matrix"]["python-version"])
    )
