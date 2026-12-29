"""Keep staff skill history under the same file-tool policy as other operator edits."""

from __future__ import annotations

import pytest

from robothor.engine import operator_paths, skills


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("archived", [False, True])
def test_staff_history_is_protected_in_live_and_archived_skills(
    monkeypatch, tmp_path, custom, archived
):
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    root = tmp_path / "brain" / "skills"
    if custom:
        root = tmp_path / "another" / "catalog"
    monkeypatch.setattr(skills, "instance_skills_dir", lambda: root)
    folder = root / ".archive" / "requests" if archived else root / "requests"
    folder.mkdir(parents=True)
    history = folder / ".history"
    link = tmp_path / "linked"
    link.symlink_to(folder, target_is_directory=True)
    for directory in (history, link / ".history"):
        assert operator_paths.path_refusal(directory)
        for name in (".publishing.json", "20260101T010101.000000Z.json"):
            target = directory / name
            assert operator_paths.path_refusal(target)
            assert operator_paths.command_refusal(f"touch {target}", cwd=str(tmp_path))
            assert operator_paths.code_refusal(f'Path("{target}")', cwd=str(tmp_path))
        assert operator_paths.command_refusal("rm -rf .history", cwd=str(directory.parent))
    assert operator_paths.command_refusal("rm -rf requests", cwd=str(folder.parent))
    assert operator_paths.path_refusal(folder / "notes.md") is None
    assert operator_paths.command_refusal("touch notes.md", cwd=str(folder)) is None
    assert operator_paths.command_refusal("cat .history/entry.json", cwd=str(folder)) is None


def test_skill_history_command_and_code_checks_cover_the_sandbox_and_editor_modules(
    monkeypatch, tmp_path
):
    from robothor.engine.sandbox import SANDBOX_WORKDIR

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    path = f"{SANDBOX_WORKDIR}/brain/skills/demo/.history/revision.json"
    assert operator_paths.path_refusal(path)
    for module in ("operator_skills", "admin_skills"):
        text = f"from robothor.engine import {module}"
        assert operator_paths.code_refusal(text, cwd=str(tmp_path))
        assert operator_paths.command_refusal(f'python -c "{text}"', cwd=str(tmp_path))
