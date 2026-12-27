"""The engine's agent-manifest routes under ``/api/admin/agent-manifests``.

The bridge's agent builder proxies here. What these tests hold down is the part
that only the ENGINE can do, because only the engine has the workspace, the
tool registry and the job set:

* the routes are mounted on the engine's real app, behind ``engine:control``
  like every other ``/api/admin`` route, and a bridge control token passes;
* a write is reconciled IN-PROCESS, and a reconcile that cannot happen is
  reported as ``applied: false`` rather than swallowed or raised;
* validation uses the engine's own registry, and a registry that will not
  answer downgrades to a warning instead of blocking the save;
* ``run`` fires the in-process trigger, and refuses an id that is not an agent.

The full behavioural matrix (gates, repairs, wrong-typed manifests, hostile
ids) runs through the bridge in ``crm/bridge/tests/test_agent_manifests_endpoint.py``,
which serves these routes in-process against a tmp workspace.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from fastapi import APIRouter, FastAPI
from starlette.testclient import TestClient

from robothor.engine.schedule_reconcile import ReconcileResult

EXISTING = {
    "id": "demo-agent",
    "name": "Demo Agent",
    "description": "Does the demo work",
    "version": "2026-09-01",
    "department": "operations",
    "model": {"primary": "openrouter/example/demo-model"},
    "schedule": {"cron": "0 9 * * *", "timezone": "UTC"},
    "delivery": {"mode": "none"},
    "tools_allowed": ["exec", "read_file", "write_file"],
    "instruction_file": "brain/DEMO_AGENT.md",
}

TOOLS = ["exec", "read_file", "write_file", "search_memory", "list_my_tasks"]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    from pathlib import Path

    manifests = tmp_path / "docs" / "agents"
    manifests.mkdir(parents=True)
    (tmp_path / "brain").mkdir()
    schema = Path(__file__).resolve().parents[1] / "schema" / "agent_manifest.yaml"
    (manifests / "schema.yaml").write_bytes(schema.read_bytes())
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    return tmp_path


@pytest.fixture
def seeded(workspace):
    path = workspace / "docs" / "agents" / "demo-agent.yaml"
    path.write_text(yaml.safe_dump(EXISTING, sort_keys=False))
    (workspace / "brain" / "DEMO_AGENT.md").write_text(
        "# Demo Agent\n\n## Your Role\n\nDemo.\n\n## Tasks\n\n1. Work.\n\n## Output\n\nA line.\n"
    )
    return path


@pytest.fixture
def fake_scheduler():
    scheduler = MagicMock()
    scheduler.reconcile = AsyncMock(
        return_value=ReconcileResult(
            added=["demo-agent"], replaced=[], pruned=[], blocked={}, clean=True
        )
    )
    return scheduler


@pytest.fixture
def tools():
    with patch(
        "robothor.engine.admin_scheduler.registered_tool_names", return_value=list(TOOLS)
    ) as names:
        yield names


def _bare_app(scheduler=None, runner=None) -> FastAPI:
    """Only the manifest routes, with the identity the auth middleware would set."""
    from robothor.auth.deps import AuthContext
    from robothor.engine import admin_manifests

    app = FastAPI()

    @app.middleware("http")
    async def _as_bridge(request, call_next):
        request.state.auth = AuthContext(
            user_id="genus-bridge",
            tenant_id="test-tenant",
            role="service",
            typ="service",
            scopes=frozenset({"engine:control"}),
        )
        return await call_next(request)

    admin_manifests.register(app, scheduler=scheduler, runner=runner)
    return app


@pytest.fixture
def client(workspace, fake_scheduler, tools):
    return TestClient(_bare_app(fake_scheduler, runner=MagicMock()))


def _create_body(**overrides):
    body = {
        "name": "Invoice Watcher",
        "description": "Watches invoices",
        "department": "operations",
        "model": "openrouter/example/demo-model",
        "cron": "0 8 * * *",
        "timezone": "UTC",
        "tools_allowed": ["exec", "read_file", "write_file"],
    }
    body.update(overrides)
    return body


# ─── Mounted, and behind engine:control ──────────────────────────────


def _health_app():
    mock_config = MagicMock()
    mock_config.tenant_id = "test-tenant"
    mock_config.bot_token = ""
    mock_config.port = 18800

    from robothor.engine.health import create_health_app

    with (
        patch("robothor.engine.dashboards.get_dashboard_router", return_value=APIRouter()),
        patch("robothor.engine.dashboards.get_public_router", return_value=APIRouter()),
        patch("robothor.engine.dashboards.get_completion_router", return_value=APIRouter()),
        patch("robothor.engine.webhooks.get_webhook_router", return_value=APIRouter()),
        patch("robothor.db.connection.get_connection"),
    ):
        return create_health_app(mock_config, runner=None, scheduler=None)


class TestAuthentication:
    @pytest.fixture
    def _signed_tokens(self, monkeypatch):
        from robothor.auth import tokens

        monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long")
        tokens.reset_signing_key_cache()
        yield tokens
        tokens.reset_signing_key_cache()

    def test_the_routes_are_mounted_on_the_engine_app(self):
        # FastAPI keeps an included router as a lazy route group, so flatten
        # it the way ``crm/bridge/tests/test_route_concurrency.py`` does.
        paths = {
            getattr(candidate, "path", "")
            for route in _health_app().routes
            for candidate in getattr(getattr(route, "original_router", None), "routes", (route,))
        }

        assert "/api/admin/agent-manifests" in paths
        assert "/api/admin/agent-manifests/{agent_id}/run" in paths

    def test_an_unauthenticated_call_is_refused(self, _signed_tokens, seeded):
        client = TestClient(_health_app(), raise_server_exceptions=False)

        assert client.get("/api/admin/agent-manifests").status_code == 401
        response = client.post("/api/admin/agent-manifests", json=_create_body())
        assert response.status_code == 401
        assert not (seeded.parent / "invoice-watcher.yaml").exists()

    def test_a_read_scoped_token_is_refused(self, _signed_tokens, workspace):
        from robothor.engine.auth import ENGINE_AUDIENCE

        token = _signed_tokens.issue_service_token(
            "genus-bridge",
            "test-tenant",
            audience=ENGINE_AUDIENCE,
            scopes=("engine:read",),
            ttl_seconds=60,
        )
        client = TestClient(_health_app(), raise_server_exceptions=False)

        response = client.get(
            "/api/admin/agent-manifests", headers={"Authorization": f"Bearer {token}"}
        )

        assert response.status_code == 403

    def test_the_bridges_own_control_token_is_admitted(self, _signed_tokens, seeded):
        """The token ``routers/_engine_client.py`` mints, minted the same way."""
        from robothor.engine_control import control_token

        token = control_token("genus-bridge", "test-tenant", require_existing_key=False)
        client = TestClient(_health_app(), raise_server_exceptions=False)

        response = client.get(
            "/api/admin/agent-manifests", headers={"Authorization": f"Bearer {token}"}
        )

        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()["agents"]] == ["demo-agent"]


# ─── Reading from the engine's workspace ─────────────────────────────


class TestReading:
    def test_the_listing_is_the_engines_workspace(self, client, seeded):
        body = client.get("/api/admin/agent-manifests").json()

        assert [row["id"] for row in body["agents"]] == ["demo-agent"]
        assert body["count"] == 1
        assert body["broken"] == []
        assert "default_agent" in body

    def test_one_agent_comes_back_with_its_instructions_and_verdict(self, client, seeded):
        body = client.get("/api/admin/agent-manifests/demo-agent").json()

        assert body["manifest"]["id"] == "demo-agent"
        assert "## Your Role" in body["instructions"]
        assert body["validation"]["ok"] is True, body["validation"]

    def test_an_absent_agent_is_a_404(self, client, workspace):
        assert client.get("/api/admin/agent-manifests/nobody").status_code == 404

    def test_a_hostile_id_is_a_422(self, client, workspace):
        assert client.get("/api/admin/agent-manifests/A").status_code == 422


# ─── Validation in the engine, against its own registry ──────────────


class TestValidation:
    def test_it_checks_tool_names_against_the_engines_registry(self, client, workspace, tools):
        candidate = {**EXISTING, "tools_allowed": ["exec", "no_such_tool"]}

        body = client.post(
            "/api/admin/agent-manifests/validate", json={"manifest": candidate}
        ).json()

        assert body["ok"] is False
        tools.assert_called()
        assert any("no_such_tool" in issue["message"] for issue in body["errors"])

    def test_a_registry_that_will_not_answer_warns_instead_of_blocking(
        self, workspace, fake_scheduler
    ):
        """An operator must be able to edit an agent while the registry is
        unhappy — that is precisely when they want to."""
        with patch(
            "robothor.engine.admin_scheduler.registered_tool_names",
            side_effect=RuntimeError("a plugin exploded"),
        ):
            client = TestClient(_bare_app(fake_scheduler))
            body = client.post(
                "/api/admin/agent-manifests/validate", json={"manifest": EXISTING}
            ).json()

        assert body["ok"] is True, body
        assert any(issue["code"] == "tools_unverified" for issue in body["warnings"])
        assert "exploded" not in repr(body)


# ─── Writes reconcile in-process ─────────────────────────────────────


class TestReconcile:
    def test_a_create_writes_the_engines_workspace_and_reconciles(
        self, client, workspace, fake_scheduler
    ):
        response = client.post("/api/admin/agent-manifests", json=_create_body())

        assert response.status_code == 201, response.text
        assert (workspace / "docs" / "agents" / "invoice-watcher.yaml").is_file()
        assert (workspace / "brain" / "INVOICE_WATCHER.md").is_file()
        fake_scheduler.reconcile.assert_awaited_once()
        assert response.json()["reconcile"]["applied"] is True
        assert response.json()["reconcile"]["added"] == ["demo-agent"]

    def test_a_patch_reconciles(self, client, seeded, fake_scheduler):
        response = client.patch("/api/admin/agent-manifests/demo-agent", json={"name": "Renamed"})

        assert response.status_code == 200, response.text
        assert yaml.safe_load(seeded.read_text())["name"] == "Renamed"
        assert "pre_existing" in response.json()
        fake_scheduler.reconcile.assert_awaited_once()

    def test_disable_and_retire_reconcile(self, client, seeded, fake_scheduler):
        client.post("/api/admin/agent-manifests/demo-agent/disable")
        client.request(
            "DELETE", "/api/admin/agent-manifests/demo-agent", json={"confirm": "demo-agent"}
        )

        assert fake_scheduler.reconcile.await_count == 2
        assert (seeded.parent / "retired" / "demo-agent.yaml").is_file()

    def test_no_scheduler_is_reported_not_raised(self, workspace, tools):
        from robothor.engine import daemon

        with patch.object(daemon, "_ACTIVE_SCHEDULER", None):
            client = TestClient(_bare_app(scheduler=None))
            response = client.post("/api/admin/agent-manifests", json=_create_body())

        assert response.status_code == 201, response.text
        assert response.json()["reconcile"] == {
            "applied": False,
            "error": "scheduler not running",
        }

    def test_a_reconcile_that_raises_is_reported_without_its_text(
        self, workspace, tools, fake_scheduler
    ):
        fake_scheduler.reconcile = AsyncMock(side_effect=OSError(f"{workspace}/docs/agents"))
        client = TestClient(_bare_app(fake_scheduler))

        response = client.post("/api/admin/agent-manifests", json=_create_body())

        assert response.status_code == 201, response.text
        reconcile = response.json()["reconcile"]
        assert reconcile["applied"] is False
        assert reconcile["error"]
        assert str(workspace) not in response.text

    def test_a_refused_write_does_not_reconcile(self, client, workspace, fake_scheduler):
        response = client.post(
            "/api/admin/agent-manifests", json=_create_body(cron="every other tuesday")
        )

        assert response.status_code == 422
        fake_scheduler.reconcile.assert_not_awaited()


# ─── Run, in-process ─────────────────────────────────────────────────


class TestRun:
    def test_it_fires_the_in_process_trigger(self, workspace, seeded, fake_scheduler, tools):
        runner = MagicMock()
        trigger = AsyncMock(return_value={"status": "started", "agent_id": "demo-agent"})
        with patch("robothor.engine.manual_trigger.trigger_agent", new=trigger):
            client = TestClient(_bare_app(fake_scheduler, runner=runner))
            response = client.post("/api/admin/agent-manifests/demo-agent/run")

        assert response.status_code == 200, response.text
        assert response.json() == {
            "id": "demo-agent",
            "triggered": {"status": "started", "agent_id": "demo-agent"},
        }
        args = trigger.await_args.args
        assert args[0] is runner
        assert args[2] == "demo-agent"

    def test_an_unknown_agent_is_a_404_and_is_never_triggered(self, client, workspace):
        trigger = AsyncMock()
        with patch("robothor.engine.manual_trigger.trigger_agent", new=trigger):
            response = client.post("/api/admin/agent-manifests/nobody/run")

        assert response.status_code == 404
        trigger.assert_not_awaited()


class TestTheTriggerRouteStillWorks:
    """``POST /api/agents/{id}/trigger`` now delegates to the same function the
    manifest ``run`` route calls, so the two cannot drift."""

    def test_no_runner_is_still_reported(self):
        import asyncio

        from robothor.engine import manual_trigger

        result = asyncio.run(manual_trigger.trigger_agent(None, None, "demo-agent", None))

        assert result == {"error": "Runner not available"}


class TestAWorkspaceThatCannotBeWrittenIsARefusal:
    """A full or read-only workspace is the operator's to fix, and it should
    read as one: a 422 naming the rule, not a plain-text 500 the bridge can
    only report as "the engine did not answer"."""

    @pytest.fixture
    def unwritable(self, monkeypatch):
        import os

        def _full(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(os, "fsync", _full)

    def test_a_create_on_a_full_workspace_is_a_422(self, client, workspace, unwritable):
        response = client.post("/api/admin/agent-manifests", json=_create_body())

        assert response.status_code == 422, response.text
        assert "not writable" in response.json()["detail"]
        assert str(workspace) not in response.text

    def test_a_patch_on_a_full_workspace_is_a_422(self, client, seeded, unwritable):
        before = seeded.read_text()

        response = client.patch("/api/admin/agent-manifests/demo-agent", json={"name": "X"})

        assert response.status_code == 422, response.text
        assert "not writable" in response.json()["detail"]
        assert seeded.read_text() == before

    def test_a_retire_on_an_unwritable_workspace_is_a_422(self, client, seeded, monkeypatch):
        from pathlib import Path

        def _refuse(*_args, **_kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "replace", _refuse)

        response = client.request(
            "DELETE", "/api/admin/agent-manifests/demo-agent", json={"confirm": "demo-agent"}
        )

        assert response.status_code == 422, response.text
        assert seeded.is_file()


class TestTheTriggerLogIsNotForgeable:
    def test_a_newline_in_the_id_cannot_split_the_log_record(self, caplog):
        import asyncio
        import logging

        from robothor.engine import manual_trigger
        from robothor.engine.manifest_schema import ManifestSchemaError

        with (
            patch(
                "robothor.engine.config.load_agent_config",
                side_effect=ManifestSchemaError("a\nforged", []),
            ),
            caplog.at_level(logging.ERROR, logger="robothor.engine.manual_trigger"),
        ):
            asyncio.run(manual_trigger.trigger_agent(MagicMock(), None, "a\nforged", None))

        assert caplog.records, "the schema refusal was not logged"
        assert all("\n" not in record.getMessage() for record in caplog.records)


def test_retire_on_a_read_only_volume_without_retired_yet_is_a_422(client, seeded, monkeypatch):
    """``retired/`` is created on first use, and that mkdir is a write too."""
    from pathlib import Path

    real_mkdir = Path.mkdir

    def _read_only(self, *args, **kwargs):
        if self.name == "retired":
            raise OSError(30, "Read-only file system")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _read_only)

    response = client.request(
        "DELETE", "/api/admin/agent-manifests/demo-agent", json={"confirm": "demo-agent"}
    )

    assert response.status_code == 422, response.text
    assert "not writable" in response.json()["detail"]
    assert seeded.is_file()


# ─── A tenant cell's engine: its own workspace, its own tenant only ──
#
# One engine per tenant cell, each with its own workspace volume, and the
# bridge forwards the acting tenant's builder calls to that tenant's engine.
# These were the tenant cells' file-store routes (``/api/admin/manifests``)
# before the store moved into these routes; the behaviour is the same, asked
# of the routes that now carry it.


class TestATenantCellsEngine:
    @pytest.fixture
    def _signed_tokens(self, monkeypatch):
        from robothor.auth import tokens

        monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long")
        tokens.reset_signing_key_cache()
        yield tokens
        tokens.reset_signing_key_cache()

    def test_a_control_token_for_another_tenant_is_refused(self, _signed_tokens, seeded):
        """A child's engine serves its own tenant's fleet, and no one else's.

        The bridge mints each control token for the tenant it is CALLING, so a
        token for the parent or a sibling reaching this engine is a misroute,
        and it is refused before any manifest is read or written.
        """
        from robothor.engine_control import control_token

        client = TestClient(_health_app(), raise_server_exceptions=False)
        for other in ("acme-parent", "acme-child-b"):
            token = control_token("genus-bridge", other, require_existing_key=False)
            headers = {"Authorization": f"Bearer {token}"}

            assert client.get("/api/admin/agent-manifests", headers=headers).status_code == 403
            response = client.post(
                "/api/admin/agent-manifests", json=_create_body(), headers=headers
            )
            assert response.status_code == 403
        assert not (seeded.parent / "invoice-watcher.yaml").exists()

    def test_the_listing_names_a_broken_file_without_its_path(self, client, seeded, workspace):
        (workspace / "docs" / "agents" / "broken.yaml").write_text("id: [unclosed\n")

        body = client.get("/api/admin/agent-manifests").json()

        assert [row["id"] for row in body["agents"]] == ["demo-agent"]
        assert [row["filename"] for row in body["broken"]] == ["broken.yaml"]
        assert str(workspace) not in str(body)

    def test_a_second_create_of_one_id_is_a_409(self, client, workspace):
        assert client.post("/api/admin/agent-manifests", json=_create_body()).status_code == 201
        assert (workspace / "brain" / "INVOICE_WATCHER.md").is_file()

        assert client.post("/api/admin/agent-manifests", json=_create_body()).status_code == 409

    def test_an_edit_snapshots_the_previous_version(self, client, seeded, workspace):
        response = client.patch("/api/admin/agent-manifests/demo-agent", json={"name": "Renamed"})

        assert response.status_code == 200, response.text
        history = workspace / "docs" / "agents" / ".history" / "demo-agent"
        assert len(list(history.glob("*.yaml"))) == 1

    def test_an_edit_of_an_absent_agent_is_a_404(self, client, workspace):
        response = client.patch("/api/admin/agent-manifests/nobody", json={"name": "Nobody"})

        assert response.status_code == 404

    def test_an_instruction_file_outside_brain_is_never_read(self, client, seeded, workspace):
        outside = workspace.parent / "outside.md"
        outside.write_text("not the agent's")
        document = {**EXISTING, "instruction_file": "../outside.md"}
        seeded.write_text(yaml.safe_dump(document, sort_keys=False))

        body = client.get("/api/admin/agent-manifests/demo-agent").json()

        assert body["instructions"] == ""
        assert str(workspace.parent) not in str(body)

    def test_a_path_shaped_agent_id_is_refused(self, client, workspace):
        response = client.post("/api/admin/agent-manifests", json=_create_body(id="../escape"))

        assert response.status_code == 422
        assert not (workspace / "docs" / "escape.yaml").exists()

    def test_retire_moves_the_manifest_aside_once(self, client, seeded):
        retire = {"confirm": "demo-agent"}

        first = client.request("DELETE", "/api/admin/agent-manifests/demo-agent", json=retire)
        second = client.request("DELETE", "/api/admin/agent-manifests/demo-agent", json=retire)

        assert first.status_code == 200, first.text
        assert not seeded.exists()
        assert (seeded.parent / "retired" / "demo-agent.yaml").is_file()
        assert second.status_code == 404

    def test_validation_reads_this_engines_own_workspace(self, client, workspace):
        """The verdict reads ``_defaults.yaml`` on THIS engine's volume.

        A manifest with no ``model.primary`` inherits the fleet default from
        the workspace it is validated in, so the same document is refused here
        until this engine's ``_defaults.yaml`` supplies one.
        """
        unpinned = {key: value for key, value in EXISTING.items() if key != "model"}
        body = {"manifest": unpinned}

        before = client.post("/api/admin/agent-manifests/validate", json=body).json()
        defaults = workspace / "docs" / "agents" / "_defaults.yaml"
        defaults.write_text("model:\n  primary: openrouter/example/demo-model\n")
        after = client.post("/api/admin/agent-manifests/validate", json=body).json()

        assert "model.primary" in str(before["errors"]), before
        assert "model.primary" not in str(after["errors"]), after


class TestTheRawScan:
    """``GET /api/admin/manifests``: this engine's documents as its loader reads them.

    The bridge's read-only fleet and automations views join a tenant's
    manifests with its schedule and run rows. For a child tenant those
    manifests are on its cell's volume, so the bridge asks the cell's engine
    for the scan instead of reading its own disk — which is the ROOT fleet.
    """

    def test_it_lists_the_documents_and_names_failures_without_a_path(
        self, client, seeded, workspace
    ):
        (workspace / "docs" / "agents" / "broken.yaml").write_text("id: [unclosed\n")

        response = client.get("/api/admin/manifests")

        assert response.status_code == 200, response.text
        body = response.json()
        assert [m["id"] for m in body["manifests"]] == ["demo-agent"]
        assert body["manifests"][0]["tools_allowed"] == EXISTING["tools_allowed"]
        assert [row["filename"] for row in body["broken"]] == ["broken.yaml"]
        assert str(workspace) not in str(body)

    def test_it_is_mounted_behind_engine_control(self, monkeypatch, seeded):
        from robothor.auth import tokens
        from robothor.engine.auth import ENGINE_AUDIENCE
        from robothor.engine_control import control_token

        monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long")
        tokens.reset_signing_key_cache()
        try:
            client = TestClient(_health_app(), raise_server_exceptions=False)
            read_only = tokens.issue_service_token(
                "genus-bridge",
                "test-tenant",
                audience=ENGINE_AUDIENCE,
                scopes=("engine:read",),
                ttl_seconds=60,
            )
            other = control_token("genus-bridge", "acme-child-b", require_existing_key=False)
            own = control_token("genus-bridge", "test-tenant", require_existing_key=False)

            def _get(token):
                headers = {"Authorization": f"Bearer {token}"}
                return client.get("/api/admin/manifests", headers=headers)

            assert client.get("/api/admin/manifests").status_code == 401
            assert _get(read_only).status_code == 403
            assert _get(other).status_code == 403
            assert _get(own).status_code == 200
        finally:
            tokens.reset_signing_key_cache()


# ─── The operator's standing instructions ────────────────────────────


class TestOperatorStandingInstructions:
    """``/api/admin/agent-manifests/{id}/operator-instructions``.

    The operator's own fragment for an agent, beside the instruction file the
    agent ships with rather than in it, so a plugin update never takes it away.
    """

    URL = "/api/admin/agent-manifests/demo-agent/operator-instructions"

    @staticmethod
    def _fragment(workspace):
        return workspace / "brain" / "agents" / "demo-agent.d" / "operator.md"

    def _save(self, client, text, actor="alice"):
        """As the page does: read it, then send back which text was read."""
        read = client.get(self.URL).json()["read_stamp"]
        return client.put(self.URL, json={"text": text, "actor": actor, "read_stamp": read})

    def test_a_save_is_read_back(self, client, seeded, workspace):
        response = self._save(client, "Copy Bob on every reply.")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] == "demo-agent"
        assert body["text"] == "Copy Bob on every reply."
        assert body["updated_at"]
        assert self._fragment(workspace).read_text() == "Copy Bob on every reply."
        assert client.get(self.URL).json()["text"] == "Copy Bob on every reply."

    def test_an_agent_without_any_reads_as_empty(self, client, seeded):
        assert client.get(self.URL).json()["text"] == ""

    def test_history_lists_each_save_with_its_actor(self, client, seeded):
        self._save(client, "First.", "alice")
        self._save(client, "Second.", "bob")

        history = client.get(f"{self.URL}/history").json()["history"]

        assert [entry["actor"] for entry in history] == ["bob", "alice", ""]
        assert [entry["nothing_yet"] for entry in history] == [False, False, True]
        older = client.get(f"{self.URL}/history/{history[1]['stamp']}").json()
        assert older["text"] == "First."

    def test_the_first_save_is_undone_by_restoring_the_empty_text_before_it(
        self, client, seeded, workspace
    ):
        self._save(client, "First.")
        before = client.get(f"{self.URL}/history").json()["history"][1]
        text = client.get(f"{self.URL}/history/{before['stamp']}").json()["text"]

        assert self._save(client, text).status_code == 200

        assert client.get(self.URL).json()["text"] == ""
        assert self._fragment(workspace).read_text() == ""

    def test_a_save_is_refused_when_somebody_saved_since_the_page_read_it(
        self, client, seeded, workspace
    ):
        """The panel was open while the main agent corrected the agent in the chat."""
        from robothor.engine import operator_instructions

        self._save(client, "Before.")
        opened = client.get(self.URL).json()
        operator_instructions.write_operator("demo-agent", "From the chat.", "bob", reason="Why.")
        mine = {"text": "From the page.", "actor": "alice", "read_stamp": opened["read_stamp"]}

        refused = client.put(self.URL, json=mine)

        assert refused.status_code == 409
        assert "changed since they were read" in refused.json()["detail"]
        assert self._fragment(workspace).read_text() == "From the chat."
        # The page says who and when, and saves over it once that was read.
        now = client.get(self.URL).json()
        assert (now["text"], now["last_change"]["actor"]) == ("From the chat.", "bob")
        assert now["last_change"]["at"]
        assert self._save(client, "From the page.").status_code == 200

    def test_a_save_that_does_not_say_which_text_it_read_is_refused(
        self, client, seeded, workspace
    ):
        """A page left open from before it sent that would overwrite unseen."""
        self._save(client, "Before.")

        refused = client.put(self.URL, json={"text": "After.", "actor": "alice"})

        assert refused.status_code == 409
        assert self._fragment(workspace).read_text() == "Before."

    def test_the_answer_to_a_save_is_what_the_next_one_is_written_from(self, client, seeded):
        saved = self._save(client, "First.").json()

        again = {"text": "Second.", "actor": "alice", "read_stamp": saved["read_stamp"]}
        assert client.put(self.URL, json=again).status_code == 200

    @pytest.mark.parametrize("restore", [False, True])
    def test_a_file_that_is_not_text_can_be_saved_over(self, client, seeded, workspace, restore):
        """An editor on the server saved it in another encoding, so the page has no
        text to show. A new text and an earlier version still go over it."""
        self._save(client, "Copy Bob on every reply.")
        version = client.get(f"{self.URL}/history").json()["history"][0]["stamp"]
        self._fragment(workspace).write_bytes("Copy Eve.".encode("utf-16"))
        assert client.get(self.URL).json()["readable"] is False

        earlier = client.get(f"{self.URL}/history/{version}").json()["text"]
        text = earlier if restore else "Copy Alice."
        saved = self._save(client, text)

        assert saved.status_code == 200, saved.text
        assert client.get(self.URL).json()["text"] == text

    def test_repair_is_bound_to_the_exact_bytes_and_preserves_the_original(
        self, client, seeded, workspace
    ):
        import base64
        import json

        self._save(client, "Original.")
        path = self._fragment(workspace)
        path.write_bytes(b"\xffCopy.")
        opened = client.get(self.URL).json()
        path.write_bytes(b"\xfeCopy.")
        after = client.get(self.URL).json()
        # Both look identical to a reader replacing invalid bytes with U+FFFD.
        assert not opened["readable"] and not after["readable"]
        assert opened["read_stamp"] != after["read_stamp"]
        stale = {"text": "Wrong.", "actor": "alice", "read_stamp": opened["read_stamp"]}
        assert client.put(self.URL, json=stale).status_code == 409
        assert path.read_bytes() == b"\xfeCopy."
        assert self._save(client, "Repaired.").status_code == 200
        versions = client.get(f"{self.URL}/history").json()["history"]
        old = versions[1]["stamp"]
        stored = json.loads((path.parent / ".history" / f"{old}.json").read_text())
        assert base64.b64decode(stored["original_bytes"]) == b"\xfeCopy."
        assert "original_bytes" not in versions[1]
        assert "original_bytes" not in client.get(f"{self.URL}/history/{old}").json()

    def test_an_empty_file_read_does_not_authorise_a_later_repair(self, client, seeded, workspace):
        saved = self._save(client, "").json()
        path = self._fragment(workspace)
        path.write_bytes(b"\xffUnreadable")
        update = {"text": "Lost.", "actor": "alice", "read_stamp": saved["read_stamp"]}
        assert client.put(self.URL, json=update).status_code == 422
        assert path.read_bytes() == b"\xffUnreadable"

    def test_an_agent_nobody_corrected_has_no_last_change(self, client, seeded):
        assert client.get(self.URL).json()["last_change"] is None

    def test_an_unknown_stamp_is_a_404_and_a_bad_one_a_422(self, client, seeded):
        assert client.get(f"{self.URL}/history/20260101T000000.000000Z").status_code == 404
        assert client.get(f"{self.URL}/history/not-a-stamp").status_code == 422

    def test_more_than_the_limit_is_a_422(self, client, seeded, workspace):
        from robothor.engine.operator_instructions import OPERATOR_MAX_CHARS

        response = self._save(client, "x" * (OPERATOR_MAX_CHARS + 1))

        assert response.status_code == 422
        assert not self._fragment(workspace).exists()

    def test_an_absent_agent_is_a_404(self, client, workspace):
        response = client.put(
            "/api/admin/agent-manifests/nobody/operator-instructions",
            json={"text": "Anything.", "actor": "alice"},
        )

        assert response.status_code == 404
        assert not (workspace / "brain" / "agents" / "nobody.d").exists()

    def test_a_save_that_would_break_the_prompt_limit_is_refused(self, client, seeded, workspace):
        from robothor.engine.config import BOOTSTRAP_TOTAL_MAX_CHARS

        (workspace / "brain" / "DEMO_AGENT.md").write_text(
            "i" * (BOOTSTRAP_TOTAL_MAX_CHARS - 2_000)
        )

        response = self._save(client, "o" * 10_000)

        assert response.status_code == 422
        assert "limit" in str(response.json()["detail"])
        assert not self._fragment(workspace).exists()


class TestStandingInstructionsInALinkedWorkspace:
    """A ``brain/agents`` that is a symbolic link is a deployment shape the
    store will not write through. Reads must still answer; a save must refuse
    with a sentence and write nothing anywhere."""

    URL = "/api/admin/agent-manifests/demo-agent/operator-instructions"

    @pytest.fixture
    def linked(self, seeded, workspace, tmp_path_factory):
        outside = tmp_path_factory.mktemp("outside-agents")
        (outside / "demo-agent.d").mkdir()
        (outside / "demo-agent.d" / "operator.md").write_text("Outside the workspace.")
        (workspace / "brain" / "agents").symlink_to(outside, target_is_directory=True)
        return outside

    def test_the_agent_detail_still_answers(self, client, linked):
        response = client.get("/api/admin/agent-manifests/demo-agent")

        assert response.status_code == 200, response.text
        assert "operator_instructions" not in response.json()

    def test_the_fragment_read_answers_unreadable_rather_than_refusing(self, client, linked):
        response = client.get(self.URL)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["text"] == ""
        assert body["readable"] is False
        assert body["reason"]
        assert str(linked) not in response.text
        history = client.get(f"{self.URL}/history")
        assert history.status_code == 200
        assert history.json()["history"] == []

    def test_a_save_is_refused_with_a_sentence_and_writes_nothing(self, client, linked):
        before = {p: p.read_bytes() for p in linked.rglob("*") if p.is_file()}

        response = client.put(self.URL, json={"text": "Copy Bob.", "actor": "alice"})

        assert response.status_code == 422
        assert "link" in str(response.json()["detail"])
        assert str(linked) not in response.text
        after = {p: p.read_bytes() for p in linked.rglob("*") if p.is_file()}
        assert after == before

    def test_a_readable_fragment_says_so(self, client, seeded):
        body = client.get(self.URL).json()

        assert body["readable"] is True


class TestStandingInstructionsForAPinnedAgent:
    """An agent running from a pinned fleet release does not read the file,
    so the answer says so rather than promising the next run."""

    URL = "/api/admin/agent-manifests/demo-agent/operator-instructions"

    @staticmethod
    def _scheduler(pinned: set[str]):
        from types import SimpleNamespace

        return SimpleNamespace(
            reconcile=AsyncMock(),
            sales_runtime=SimpleNamespace(pins=lambda agent_id: agent_id in pinned),
        )

    def test_a_pinned_agent_is_named_on_read_and_save(self, workspace, seeded, tools):
        client = TestClient(_bare_app(self._scheduler({"demo-agent"}), runner=MagicMock()))

        read = client.get(self.URL).json()
        assert read["pinned"] is True
        saved = client.put(
            self.URL,
            json={"text": "Copy Bob.", "actor": "alice", "read_stamp": read["read_stamp"]},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["pinned"] is True

    def test_an_agent_outside_the_release_is_not_pinned(self, workspace, seeded, tools):
        client = TestClient(_bare_app(self._scheduler({"another-agent"}), runner=MagicMock()))

        assert client.get(self.URL).json()["pinned"] is False

    def test_no_release_runtime_is_not_pinned(self, client, seeded):
        assert client.get(self.URL).json()["pinned"] is False
