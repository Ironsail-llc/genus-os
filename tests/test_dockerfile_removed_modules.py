"""The image does not carry Pillow's ImageMath, the only part CVE-2026-137940 is in.

pip-audit judges a package by its version, so CI ignores that one id. That is
only true while the build really deletes the module, which this file checks. No
image is built here; the build itself fails if the module can still be imported.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _stage(name: str) -> str:
    dockerfile = (ROOT / "Dockerfile.python").read_text()
    match = re.search(
        rf"^FROM \S+ AS {name}\n(.*?)(?=^FROM |\Z)", dockerfile, re.MULTILINE | re.DOTALL
    )
    assert match, f"no stage {name}"
    return match.group(1)


def test_the_build_deletes_imagemath_after_the_last_dependency_install():
    # dev and prod-builder both start from build-deps and install nothing but
    # the project itself (--no-deps), so neither can bring the module back.
    stage = _stage("build-deps")
    removal = re.search(r"\brm ImageMath\.py _imagingmath\.\* __pycache__/ImageMath\.\*", stage)
    assert removal, "build-deps does not delete ImageMath"
    assert removal.start() > stage.rindex("uv pip install")


def test_nothing_we_ship_imports_imagemath():
    hits = subprocess.run(
        ["git", "grep", "-lw", "ImageMath", "--", "robothor", "crm"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    # 1 is "no match"; anything above is git failing, not a clean result.
    assert (hits.returncode, hits.stdout) == (1, "")


def test_the_pillow_exception_has_no_date_that_stops_releases():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "--ignore-vuln CVE-2026-137940" in workflow
    assert "expires=" not in workflow


def test_the_removal_goes_away_with_the_pillow_that_needs_it():
    # Fails in the pull request that upgrades Pillow, and only there.
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = {p["version"] for p in packages if p["name"] == "pillow"}
    assert locked == {"13.0.0"}, (
        "Pillow changed. If this version fixes CVE-2026-137940, delete the ImageMath step in "
        "Dockerfile.python, the ignored id in ci.yml, the SECURITY.md row and this file. "
        "If it does not, put the new version here and in SECURITY.md."
    )
