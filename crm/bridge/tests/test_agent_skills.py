"""Skill editing through real tenant routing, session checks, file history and runtime reads."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from routers import _engine_client
from routers._operator import PLATFORM_TENANT

from robothor.engine import skills
from robothor.engine.config import EngineConfig
from robothor.engine.health import create_health_app
from robothor.engine.tools.handlers.skills import _skill_view
from robothor.engine_control import control_token

URL = "/api/agent-manifests/demo-agent/skills"
DOC = URL + "/route-requests"
ADMIN = "/api/admin/agent-manifests/demo-agent/skills"
CHANGE = {"text": "Ask the account owner first.", "reason": "Correct the recipient."}
ORIGINAL = "Ask the team first."


def _skill(parent, name, **extras):
    file = parent / name / "SKILL.md"
    file.parent.mkdir(parents=True)
    metadata = {"name": name, "description": "Route a request.", "custom": 17, **extras}
    file.write_text(
        "---\n# Preserve this comment.\n" + yaml.safe_dump(metadata) + "---\n\n" + ORIGINAL + "\n"
    )
    return file


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    monkeypatch.delenv("ROBOTHOR_INSTANCE_SKILLS_DIR", raising=False)
    manifests = tmp_path / "docs" / "agents"
    manifests.mkdir(parents=True)
    local = tmp_path / "brain" / "skills"
    allowed = [
        "route-requests",
        "standard-process",
        "installed-check",
        "needs-a-tool",
        "manual-notes",
    ]
    for agent, tools, names in (
        ("demo-agent", ["skill_view"], allowed),
        ("other-agent", ["skill_view"], ["unrelated"]),
        ("no-tool", ["read_file"], allowed),
        ("no-skills", ["skill_view"], []),
    ):
        (manifests / f"{agent}.yaml").write_text(
            yaml.safe_dump(
                {
                    "id": agent,
                    "name": "Demo agent",
                    "description": "Route requests",
                    "department": "operations",
                    "version": "2026-01-01",
                    "model": {"primary": "example/demo"},
                    "delivery": {"mode": "none"},
                    "tools_allowed": tools,
                    "skills": names,
                }
            )
        )
    for name in ("route-requests", "installed-check", "unrelated"):
        _skill(local, name)
        skills.write_skill_meta(
            name, skills.create_skill_meta(created_by="example-agent"), base=local
        )
    _skill(local, "manual-notes")
    _skill(local, "needs-a-tool", tools_required=["exec"])
    _skill(tmp_path / "agents" / "skills", "standard-process")
    ledger = tmp_path / ".robothor" / "plugin-assets.yaml"
    ledger.parent.mkdir()
    ledger.write_text(
        yaml.safe_dump(
            {
                "plugins": {
                    "example-plugin": {
                        "files": {"brain/skills/installed-check/SKILL.md": {"sha256": "old"}}
                    }
                }
            }
        )
    )
    return local


@pytest.fixture
def engine(workspace, monkeypatch, _controls_auth_key, active_teaching_account):
    monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)

    def connect(tenant=PLATFORM_TENANT):
        app = create_health_app(EngineConfig(tenant_id=tenant), restore_sessions=False)
        proxy = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
        monkeypatch.setattr(_engine_client, "_shared_client", lambda: proxy)
        return TestClient(app)

    return connect


@pytest.fixture
def page(engine, controls_client_as_admin):
    engine()
    return controls_client_as_admin


def _read(page, url=DOC):
    response = page.get(url)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers.get("Cache-Control", "")
    return response.json()


def _put(page, stamp, change=None, url=DOC):
    return page.put(url, json={"read_stamp": stamp, **(CHANGE if change is None else change)})


@pytest.mark.parametrize("root_is_alias", [True, False])
def test_plugin_ownership_preserved_when_registry_and_ledger_use_different_roots(
    page, workspace, tmp_path, monkeypatch, root_is_alias
):
    # An instance can configure an alias of the installed tree, or use a real
    # directory that the workspace reaches through its brain link.
    root = tmp_path / "custom"
    if root_is_alias:
        root.symlink_to(workspace, target_is_directory=True)
    else:
        workspace.rename(root)
        workspace.symlink_to(root, target_is_directory=True)
    monkeypatch.setattr(skills, "instance_skills_dir", lambda: root)
    catalog = {s["name"]: s for s in _read(page, URL)["skills"]}
    assert catalog["route-requests"]["editable"]
    url = URL + "/installed-check"
    initial = _read(page, url)
    denied = _put(page, initial["read_stamp"], url=url)
    assert denied.status_code == 403
    assert catalog["installed-check"]["source"] == "plugin"
    assert not initial["editable"]
    assert _read(page, url)["text"] == ORIGINAL
    assert not (root / "installed-check" / ".history").exists()


def test_list_matches_runtime_visibility_and_plugin_ownership(page):
    catalog = _read(page, URL)
    assert catalog["id"] == "demo-agent" and catalog["pinned"] is False
    rows = {row["name"]: row for row in catalog["skills"]}
    assert set(rows) == {"route-requests", "standard-process", "installed-check", "manual-notes"}
    assert rows["route-requests"]["source"] == "instance" and rows["route-requests"]["editable"]
    assert all("text" not in row and "path" not in row for row in rows.values())
    for name, source in [
        ("standard-process", "bundled"),
        ("installed-check", "plugin"),
        ("manual-notes", "managed"),
    ]:
        assert rows[name]["source"] == source and not rows[name]["editable"]
        url = URL + "/" + name
        detail = _read(page, url)
        assert detail["text"] == ORIGINAL
        assert _put(page, detail["read_stamp"], url=url).status_code == 403
    for agent in ("no-tool", "no-skills"):
        assert _read(page, URL.replace("demo-agent", agent))["skills"] == []
    for url in (
        DOC.replace("demo-agent", "other-agent"),
        URL + "/needs-a-tool",
        URL + "/unrelated",
        DOC.replace("demo-agent", "absent"),
    ):
        assert page.get(url).status_code == 404
        assert page.get(url + "/history").status_code == 404
        assert _put(page, "123", url=url).status_code == 404


def test_edit_changes_the_next_view_and_history_restores_body_only(page, workspace, monkeypatch):
    log = Mock()
    monkeypatch.setattr("routers._audit.log_event", log)
    file = workspace / "route-requests" / "SKILL.md"
    before = file.read_text()
    first = _read(page)
    assert first["text"] == ORIGINAL
    result = _put(page, first["read_stamp"])
    assert result.status_code == 200, result.text
    assert file.read_text() == before.replace(ORIGINAL, CHANGE["text"])
    assert result.json()["text"] == CHANGE["text"]
    assert result.json()["read_stamp"] != first["read_stamp"]
    assert _put(page, first["read_stamp"]).status_code == 409
    view = asyncio.run(_skill_view({"name": "route-requests"}, None))
    assert view["content"] == CHANGE["text"]
    assert skills.get_skill_content("unrelated") == ORIGINAL
    assert skills.read_skill_meta("route-requests")["revision"] == 2
    assert skills.read_skill_state("route-requests")["usage_count"] == 1
    history = _read(page, DOC + "/history")["history"]
    assert [h["text"] for h in history] == [CHANGE["text"], ORIGINAL]
    assert history[0]["actor"] == "human-1" and history[0]["reason"] == CHANGE["reason"]
    assert history[0]["at"] and history[1]["stamp"]
    restore = {"restored_from": history[1]["stamp"], "reason": "Revert the change."}
    assert _put(page, first["read_stamp"], restore).status_code == 409
    restored = _put(page, result.json()["read_stamp"], restore)
    assert restored.status_code == 200
    assert restored.json()["text"] == ORIGINAL
    assert skills.get_skill_content("route-requests") == ORIGINAL
    assert len(_read(page, DOC + "/history")["history"]) == 3
    assert skills.read_skill_state("route-requests")["usage_count"] == 1
    events = [c for c in log.call_args_list if c.args[0] == "helm.agent_manifest.skill"]
    assert len(events) == 2 and all(c.kwargs["actor"] == "human-1" for c in events)
    assert all(token not in str(events) for token in (CHANGE["text"], CHANGE["reason"], ORIGINAL))


def test_skill_save_refuses_forged_or_ambiguous_changes(page):
    stamp = _read(page)["read_stamp"]
    for extra in (
        {"actor": "someone"},
        {"tenant_id": "other"},
        {"reason": " "},
        {"reason": "x" * 201},
        {"text": " "},
        {"text": "x" * 10001},
        {"restored_from": "../other"},
    ):
        assert _put(page, stamp, CHANGE | extra).status_code == 422
    assert page.put(DOC, json=CHANGE).status_code == 422
    assert _put(page, stamp, {"reason": "check"}).status_code == 422
    assert _put(page, stamp, {"restored_from": "../other", "reason": "check"}).status_code == 422
    assert (
        _put(
            page, stamp, {"restored_from": "20260101T000000.000000Z", "reason": "check"}
        ).status_code
        == 404
    )
    assert _read(page)["text"] == ORIGINAL


def test_only_one_simultaneous_edit_can_win(page):
    stamp = _read(page)["read_stamp"]

    def save(i):
        return _put(page, stamp, CHANGE | {"text": f"Route {i}."}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, range(2))) == [200, 409]
    assert len(_read(page, DOC + "/history")["history"]) == 2


def test_existing_skill_changed_outside_the_page_is_not_overwritten(page, workspace):
    stamp = _read(page)["read_stamp"]
    file = workspace / "route-requests" / "SKILL.md"
    file.write_text(file.read_text().replace(ORIGINAL, "Corrected separately."))
    assert _put(page, stamp).status_code == 409
    assert "Corrected separately." in file.read_text()


def test_ownership_is_checked_again_on_save(page, workspace):
    stamp = _read(page)["read_stamp"]
    ledger = workspace.parents[1] / ".robothor" / "plugin-assets.yaml"
    ledger.write_text("invalid: [")
    assert _put(page, stamp).status_code == 403
    assert _read(page)["text"] == ORIGINAL


def test_linked_skill_or_history_cannot_escape_the_instance(page, workspace, tmp_path):
    file = workspace / "route-requests" / "SKILL.md"
    stamp = _read(page)["read_stamp"]
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (file.parent / ".history").symlink_to(outside, target_is_directory=True)
    assert _put(page, stamp).status_code in (403, 422)
    assert not list(outside.iterdir()) and ORIGINAL in file.read_text()
    moved = outside / "SKILL.md"
    file.rename(moved)
    file.symlink_to(moved)
    assert page.get(DOC).status_code in (403, 404, 422)
    assert _put(page, stamp).status_code in (403, 404, 422)
    assert ORIGINAL in moved.read_text()


@pytest.mark.parametrize(
    "fixture",
    ["controls_client_as_user", "controls_client_as_service", "controls_client_as_auditor"],
)
def test_human_operator_required_even_for_read(request, fixture, engine):
    engine()
    client = request.getfixturevalue(fixture)
    for path in (URL, DOC, DOC + "/history"):
        assert client.get(path).status_code == 403
    assert _put(client, "123").status_code == 403


def test_signed_tenant_and_bridge_identity_are_both_required(
    engine, controls_client_as_other_tenant_owner
):
    direct = engine()
    for service, tenant in (
        ("another-service", PLATFORM_TENANT),
        (_engine_client.SERVICE_ID, "other"),
    ):
        token = control_token(service, tenant, require_existing_key=False)
        response = direct.get(ADMIN, headers={"Authorization": "Bearer " + token})
        assert response.status_code in (401, 403)
    assert controls_client_as_other_tenant_owner.get(URL).status_code == 403
    engine("acme-corp")
    assert _read(controls_client_as_other_tenant_owner)["text"] == ORIGINAL


def test_restore_cannot_revive_a_stale_editor(page):
    original = _read(page)
    changed = _put(page, original["read_stamp"]).json()
    prior = _read(page, DOC + "/history")["history"][-1]
    restored = _put(
        page,
        changed["read_stamp"],
        {"restored_from": prior["stamp"], "reason": "Restore prior handling."},
    )
    assert restored.json()["text"] == ORIGINAL
    assert _put(page, original["read_stamp"]).status_code == 409


def test_older_mtime_must_not_pair_old_text_with_a_new_read_stamp(page, workspace):
    import os

    # Another skill was copied from a machine with a fast clock. It keeps
    # the catalog's highest mtime while the operator edits this one on disk.
    other = workspace / "unrelated" / "SKILL.md"
    future = other.stat().st_mtime + 600
    os.utime(other, (future, future))
    old = _read(page)
    file = workspace / "route-requests" / "SKILL.md"
    file.write_text(file.read_text().replace(ORIGINAL, "A newer decision on disk."))
    current = _read(page)
    assert current["read_stamp"] != old["read_stamp"]
    assert current["text"] == "A newer decision on disk."
    assert _put(page, current["read_stamp"]).status_code == 200
    assert _read(page, DOC + "/history")["history"][-1]["text"] == current["text"]


@pytest.mark.parametrize("which", [1, 2])
def test_an_edit_cannot_destroy_the_only_copy_when_history_storage_fails(page, monkeypatch, which):
    from robothor.engine import manifest_store

    stamp = _read(page)["read_stamp"]
    real = manifest_store.write_atomically
    recorded = []

    def broken(path, text, **kwargs):
        if path.parent.name == ".history":
            recorded.append(path)
            if len(recorded) == which:
                raise OSError("unavailable history")
        return real(path, text, **kwargs)

    monkeypatch.setattr(manifest_store, "write_atomically", broken)
    assert _put(page, stamp).status_code == 503
    assert _read(page)["text"] == ORIGINAL
    assert skills.get_skill_content("route-requests") == ORIGINAL
    assert skills.read_skill_meta("route-requests")["revision"] == 1
    assert CHANGE["text"] not in str(_read(page, DOC + "/history"))


def test_edit_recovers_after_failed_metadata_write(page, monkeypatch):
    stamp = _read(page)["read_stamp"]

    def unavailable(*args, **kwargs):
        raise OSError("read-only")

    with monkeypatch.context() as scope:
        scope.setattr(skills, "write_skill_meta", unavailable)
        assert _put(page, stamp).status_code == 503
    assert _read(page)["text"] == ORIGINAL
    assert CHANGE["text"] not in str(_read(page, DOC + "/history"))
    assert _put(page, stamp).status_code == 200


def test_staff_history_resolves_names_but_keeps_stable_actor_on_disk(page, workspace, monkeypatch):
    change = _put(page, _read(page)["read_stamp"])
    assert change.status_code == 200

    def named(rows):
        return [
            {**row, "actor": "Alice" if row["actor"] == "human-1" else row["actor"]} for row in rows
        ]

    monkeypatch.setattr("robothor.engine.operator_access.named", named)
    history = _read(page, DOC + "/history")["history"]
    assert history[0]["actor"] == "Alice"
    kept = workspace / "route-requests" / ".history" / (history[0]["stamp"] + ".json")
    assert "human-1" in kept.read_text()


def test_an_interrupted_skill_publication_cannot_offer_an_unapplied_version(page, monkeypatch):
    from robothor.engine import operator_skills

    request = operator_skills.SkillWrite(
        actor="human-1", read_stamp=_read(page)["read_stamp"], **CHANGE
    )

    def stop(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as crash:
        crash.setattr(skills, "replace_instance_body", stop)
        with pytest.raises(SystemExit):
            operator_skills.save("demo-agent", "route-requests", request)

    assert _read(page)["text"] == ORIGINAL
    assert CHANGE["text"] not in str(_read(page, DOC + "/history"))
    assert _put(page, request.read_stamp).status_code == 200


def test_an_applied_skill_retains_its_editor_and_undo_when_metadata_and_rollback_fail(
    page, monkeypatch
):
    from robothor.engine import manifest_store

    stamp = _read(page)["read_stamp"]
    write = manifest_store.write_atomically

    def refuse_undo(path, text, **kwargs):
        if path.name == "SKILL.md" and ORIGINAL in text:
            raise OSError("read-only")
        write(path, text, **kwargs)

    def unavailable(*args, **kwargs):
        raise OSError("read-only")

    with monkeypatch.context() as outage:
        outage.setattr(skills, "write_skill_meta", unavailable)
        outage.setattr(manifest_store, "write_atomically", refuse_undo)
        assert _put(page, stamp).status_code == 503

    current = _read(page)
    assert current["text"] == CHANGE["text"]
    assert skills.get_skill_content("route-requests") == CHANGE["text"]
    history = _read(page, DOC + "/history")["history"]
    assert [(row["text"], row["actor"]) for row in history] == [
        (CHANGE["text"], "human-1"),
        (ORIGINAL, ""),
    ]
    assert history == _read(page, DOC + "/history")["history"]
    assert skills.read_skill_meta("route-requests")["revision"] == 2
    undo = {"restored_from": history[1]["stamp"], "reason": "Restore the original."}
    assert _put(page, current["read_stamp"], undo).status_code == 200
    assert skills.get_skill_content("route-requests") == ORIGINAL
    assert skills.read_skill_meta("route-requests")["revision"] == 3


@pytest.mark.parametrize("problem", ["invalid", "missing-stamp", "collision", "digest"])
def test_damaged_pending_skill_revision_keeps_readable_content_and_refuses_save(
    page, workspace, problem
):
    first = _read(page)
    saved = _put(page, first["read_stamp"])
    assert saved.status_code == 200
    previous = _read(page, DOC + "/history")["history"]
    path = workspace / "route-requests" / ".history"
    latest = path / (previous[0]["stamp"] + ".json")
    row = json.loads(latest.read_text())
    if problem == "missing-stamp":
        del row["stamp"]
    elif problem == "digest":
        row["read_stamp"] = "invalid"
    damage = "{invalid" if problem == "invalid" else json.dumps(row)
    pending = path / ".publishing.json"
    pending.write_text(damage)

    read = page.get(DOC)
    assert read.status_code == 200, read.text
    assert read.json()["text"] == CHANGE["text"]
    history = page.get(DOC + "/history")
    assert history.status_code == 200, history.text
    assert history.json()["history"] == previous
    refused = _put(page, saved.json()["read_stamp"], CHANGE | {"text": "Next guidance."})
    assert refused.status_code == 423, refused.text
    assert "review" in refused.json()["detail"].lower()
    assert str(path) not in refused.text
    assert "Next guidance." not in refused.text
    assert skills.get_skill_content("route-requests") == CHANGE["text"]
    assert pending.read_text() == damage


def test_a_denial_cannot_create_a_history_directory(page, workspace):
    assert _put(page, "123", url=URL + "/unrelated").status_code == 404
    assert not (workspace / "unrelated" / ".history").exists()
    assert _put(page, "123", url=URL + "/installed-check").status_code == 403
    assert not (workspace / "installed-check" / ".history").exists()


@pytest.mark.parametrize("action", ["create_skill", "update_skill", "skill_archive"])
def test_tool_writers_and_editor_share_the_entire_read_modify_write(workspace, monkeypatch, action):
    import threading

    from robothor.engine import manifest_store, operator_skills
    from robothor.engine.tools.handlers import skills as handlers

    name = "route-requests"
    current = operator_skills.read("demo-agent", name)
    revision = operator_skills.SkillWrite(
        actor="human-1", read_stamp=current["read_stamp"], **CHANGE
    )
    writing = threading.Event()
    release = threading.Event()
    begun = threading.Event()
    real = manifest_store.write_atomically

    def blocked(path, text, **kwargs):
        if path.name == "SKILL.md":
            writing.set()
            assert release.wait(10)
        return real(path, text, **kwargs)

    monkeypatch.setattr(manifest_store, "write_atomically", blocked)
    args = {
        "name": name,
        "reason": "Updated route.",
        "description": "Route.",
        "content": "Next.",
        "overwrite": True,
    }

    def tool():
        begun.set()
        return asyncio.run(handlers.HANDLERS[action](args, Mock(agent_id="author")))

    with ThreadPoolExecutor(max_workers=2) as workers:
        saved = workers.submit(operator_skills.save, "demo-agent", name, revision)
        try:
            assert writing.wait(10)
            other = workers.submit(tool)
            assert begun.wait(10)
            with pytest.raises(TimeoutError):
                other.result(timeout=0.25)
        finally:
            release.set()
        assert saved.result(timeout=10)["text"] == CHANGE["text"]
        answer = other.result(timeout=10)
    assert "error" not in answer, answer
    if action == "update_skill":
        assert skills.read_skill_meta(name)["revision"] == 3
        assert skills.get_skill_content(name) == "Next."
        assert operator_skills.history("demo-agent", name)["history"][0]["text"] == CHANGE["text"]
    if action == "skill_archive":
        assert not (workspace / name).exists()
        assert CHANGE["text"] in (workspace / ".archive" / name / "SKILL.md").read_text()


def test_tool_writing_first_leaves_a_stale_staff_edit_refused(workspace, monkeypatch):
    import threading

    from robothor.engine import operator_skills
    from robothor.engine.manifest_store import ManifestError
    from robothor.engine.tools.handlers.skills import _update_skill

    name = "route-requests"
    current = operator_skills.read("demo-agent", name)
    revision = operator_skills.SkillWrite(
        actor="human-1", read_stamp=current["read_stamp"], **CHANGE
    )
    writing, release = threading.Event(), threading.Event()
    real = skills.write_skill_file

    def blocked(*args, **kwargs):
        writing.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(skills, "write_skill_file", blocked)
    request = {"name": name, "content": "Changed elsewhere.", "reason": "Different decision."}
    with ThreadPoolExecutor(max_workers=2) as workers:
        other = workers.submit(asyncio.run, _update_skill(request, Mock(agent_id="author")))
        try:
            assert writing.wait(10)
            saved = workers.submit(operator_skills.save, "demo-agent", name, revision)
            with pytest.raises(TimeoutError):
                saved.result(timeout=0.25)
        finally:
            release.set()
        assert "error" not in other.result(timeout=10)
        with pytest.raises(ManifestError) as conflict:
            saved.result(timeout=10)
        assert conflict.value.status_code == 409
    assert skills.get_skill_content(name) == "Changed elsewhere."
    assert skills.read_skill_meta(name)["revision"] == 2
