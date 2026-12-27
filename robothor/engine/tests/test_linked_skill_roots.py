"""A configured skill root can be an alias. Its contents must be ordinary files."""

import asyncio
from types import SimpleNamespace

import pytest

from robothor.engine import operator_paths, operator_skills, skills
from robothor.engine.manifest_store import ManifestError
from robothor.engine.tools.handlers import skills as handlers


@pytest.fixture(params=["brain", "skills", "configured"])
def location(tmp_path, monkeypatch, request):
    root = tmp_path / "workspace"
    real = tmp_path / "storage"
    real.mkdir()
    manifests = root / "docs" / "agents"
    manifests.mkdir(parents=True)
    (manifests / "demo-agent.yaml").write_text(
        "id: demo-agent\nname: Demo\ndescription: Route requests\ndepartment: operations\n"
        "version: '2026-01-01'\nmodel: {primary: example/demo}\ndelivery: {mode: none}\n"
        "tools_allowed: [skill_view]\nskills: [route-requests]\n"
    )
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(root))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    configured = root / "brain" / "skills"
    if request.param == "brain":
        configured.parent.symlink_to(real, target_is_directory=True)
    else:
        if request.param == "configured":
            configured = root / "custom"
        configured.parent.mkdir(exist_ok=True)
        configured.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(skills, "instance_skills_dir", lambda: configured)
    monkeypatch.setattr(skills, "_skills_cache", None)
    return configured


def tool(action):
    return asyncio.run(
        handlers.HANDLERS[action](
            {
                "name": "route-requests",
                "description": "Route requests.",
                "reason": "Changed team.",
                "content": "Ask the team.",
            },
            SimpleNamespace(agent_id="author"),
        )
    )


def test_linked_root_supports_tool_and_operator_writes(location):
    assert "error" not in tool("create_skill")
    name = "route-requests"
    first = operator_skills.read("demo-agent", name)
    assert first["editable"] and first["text"] == "Ask the team."
    change = operator_skills.SkillWrite(
        text="Ask the owner.", actor="editor", reason="New process.", read_stamp=first["read_stamp"]
    )
    edited = operator_skills.save("demo-agent", name, change)
    assert edited["text"] == skills.get_skill_content(name) == "Ask the owner."
    assert len(list(operator_skills.HISTORY.versions(name))) == 2
    assert "error" not in tool("update_skill")
    assert skills.get_skill_content(name) == "Ask the team."
    for root in (location, location.resolve()):
        history = root / name / ".history" / ".publishing.json"
        assert operator_paths.path_refusal(history)
        assert operator_paths.command_refusal(f"touch {history}", cwd=str(root))
        assert operator_paths.code_refusal(f'Path("{history}")', cwd=str(root))
    assert "error" not in tool("skill_archive")
    assert (location.resolve() / ".archive" / name / ".history").is_dir()


@pytest.mark.parametrize(
    "child",
    [
        "route-requests",
        "route-requests/.history",
        "route-requests/meta.json",
        "route-requests/SKILL.md",
    ],
)
def test_links_below_the_configured_root_are_still_refused(location, child, tmp_path):
    location.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "external"
    target.mkdir()
    link = location / child
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    name, _, suffix = child.partition("/")
    with pytest.raises(ManifestError, match="linked"):
        operator_skills._local(name, suffix or "SKILL.md")
    assert not list(target.iterdir())
