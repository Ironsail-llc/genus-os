"""A plugin declares the skills it ships with a ``skills:`` key.

Each entry is a package-relative directory holding a ``SKILL.md`` (and any
file the skill reads beside it). Install writes it to the instance skills tree,
``brain/skills/<directory name>/``, through the same ledger as ``files:``, so
remove takes it back unless the operator has edited it. Like the other asset
keys, ``skills:`` names no tool and is not a contribution declaration.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from robothor.cli.plugins import cmd_plugin
from robothor.engine.tests import test_plugin_workspace_assets as _assets
from robothor.engine.tests.test_plugin_workspace_assets import DIST, _args, _install
from robothor.plugins import installer

#: The asset tests' workspace fixture, reused under this name.
plugin_ws = _assets.ws

if TYPE_CHECKING:
    from pathlib import Path

_BASE = (
    "name: example-agent\ncontract_version: 1\nhandlers:\n  - example_probe\n"
    "entry_points:\n  genus.tools:\n    - example\n"
)
_SKILL = "---\nname: intake-triage\ndescription: Sort one inbound event\n---\n\nSort it.\n"
_PKG = DIST.replace("-", "_")


def _with_skill(**extra: str) -> dict[str, str]:
    files = {
        f"{_PKG}/skills/intake-triage/SKILL.md": _SKILL,
        f"{_PKG}/skills/intake-triage/checklist.md": "1. read\n2. sort\n",
    }
    files.update(extra)
    return files


def _skill_dir(root: Path) -> Path:
    return root / "brain" / "skills" / "intake-triage"


def test_install_writes_the_skill_into_the_instance_skills_tree(plugin_ws, capsys) -> None:
    manifest = _BASE + "skills:\n  - skills/intake-triage\n"
    assert _install(plugin_ws, manifest=manifest, extra=_with_skill()) == 0, capsys.readouterr().err
    assert (_skill_dir(plugin_ws) / "SKILL.md").read_text() == _SKILL
    assert (_skill_dir(plugin_ws) / "checklist.md").read_text() == "1. read\n2. sort\n"


def test_remove_takes_the_skill_back(plugin_ws, capsys) -> None:
    manifest = _BASE + "skills:\n  - skills/intake-triage\n"
    assert _install(plugin_ws, manifest=manifest, extra=_with_skill()) == 0
    assert (_skill_dir(plugin_ws) / "SKILL.md").is_file()
    assert cmd_plugin(_args("remove", name=DIST)) == 0, capsys.readouterr().err
    assert not (_skill_dir(plugin_ws) / "SKILL.md").exists()
    assert not (_skill_dir(plugin_ws) / "checklist.md").exists()


def test_remove_keeps_a_skill_the_operator_edited(plugin_ws) -> None:
    manifest = _BASE + "skills:\n  - skills/intake-triage\n"
    assert _install(plugin_ws, manifest=manifest, extra=_with_skill()) == 0
    (_skill_dir(plugin_ws) / "SKILL.md").write_text(_SKILL + "\nTuned.\n")
    assert cmd_plugin(_args("remove", name=DIST)) == 0
    assert (_skill_dir(plugin_ws) / "SKILL.md").read_text().endswith("Tuned.\n")


def test_a_directory_without_a_skill_file_is_refused_before_pip(plugin_ws, capsys) -> None:
    manifest = _BASE + "skills:\n  - skills/intake-triage\n"
    extra = {f"{_PKG}/skills/intake-triage/checklist.md": "1. read\n"}
    pip = installer._run_pip
    assert _install(plugin_ws, manifest=manifest, extra=extra) == 2
    assert "Traceback" not in capsys.readouterr().err
    assert pip.calls == []
    assert not _skill_dir(plugin_ws).exists()


def test_an_instance_skill_the_plugin_did_not_write_is_not_replaced(plugin_ws, capsys) -> None:
    _skill_dir(plugin_ws).mkdir(parents=True)
    (_skill_dir(plugin_ws) / "SKILL.md").write_text("the operator's own\n")
    manifest = _BASE + "skills:\n  - skills/intake-triage\n"
    assert _install(plugin_ws, manifest=manifest, extra=_with_skill()) != 0
    assert (_skill_dir(plugin_ws) / "SKILL.md").read_text() == "the operator's own\n"


def test_skills_is_not_a_contribution_declaration() -> None:
    from robothor.plugins.manifest import parse_manifest

    parsed = parse_manifest(_BASE + "skills:\n  - skills/intake-triage\n")
    assert parsed is not None
    assert "skills" not in parsed.declared


def test_the_scan_names_the_skills_a_wheel_ships(tmp_path) -> None:
    from robothor.plugins import scan
    from robothor.plugins.wheel import open_wheel

    path = tmp_path / f"{_PKG}-1.0.0-py3-none-any.whl"
    _assets._wheel(
        path, manifest=_BASE + "skills:\n  - skills/intake-triage\n", extra=_with_skill()
    )
    result = scan.scan_wheel(open_wheel(path, tmp_path / "u"))
    assert result.verdict == scan.REVIEW
    assert any("brain/skills/intake-triage" in r for r in result.reasons)
