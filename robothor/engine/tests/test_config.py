"""Tests for engine config loading and system prompt building."""

from __future__ import annotations

from pathlib import Path

from robothor.engine.config import (
    BOOTSTRAP_TOTAL_MAX_CHARS,
    EngineConfig,
    _resolve_env_vars,
    build_system_prompt,
    load_agent_config,
    load_all_manifests,
    load_manifest,
    load_manifest_dir,
    manifest_to_agent_config,
)
from robothor.engine.models import (
    AgentConfig,
    AgentHook,
    DeliveryMode,
    HeartbeatConfig,
    WorkerConfig,
)


class TestEngineConfig:
    def test_from_env_defaults(self, monkeypatch):
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.delenv("ROBOTHOR_ENGINE_PORT", raising=False)
        config = EngineConfig.from_env()
        assert config.port == 18800
        from robothor.constants import DEFAULT_TENANT

        assert config.tenant_id == DEFAULT_TENANT
        assert config.max_iterations == 20
        assert config.bot_token == ""
        assert config.default_chat_id == ""

    def test_from_env_custom(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", "my-token")
        monkeypatch.setenv("ROBOTHOR_ENGINE_PORT", "19000")
        monkeypatch.setenv("ROBOTHOR_TENANT_ID", "custom-tenant")
        config = EngineConfig.from_env()
        assert config.bot_token == "my-token"
        assert config.port == 19000
        assert config.tenant_id == "custom-tenant"

    def test_default_chat_agent_default(self, monkeypatch):
        """default_chat_agent defaults to 'main'."""
        monkeypatch.delenv("ROBOTHOR_DEFAULT_CHAT_AGENT", raising=False)
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        config = EngineConfig.from_env()
        assert config.default_chat_agent == "main"

    def test_default_chat_agent_from_env(self, monkeypatch):
        """default_chat_agent reads from ROBOTHOR_DEFAULT_CHAT_AGENT."""
        monkeypatch.setenv("ROBOTHOR_DEFAULT_CHAT_AGENT", "custom-chat")
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        config = EngineConfig.from_env()
        assert config.default_chat_agent == "custom-chat"

    def test_operator_name_default(self, monkeypatch):
        """operator_name defaults to empty string."""
        monkeypatch.delenv("ROBOTHOR_OPERATOR_NAME", raising=False)
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        config = EngineConfig.from_env()
        assert config.operator_name == ""

    def test_operator_name_from_env(self, monkeypatch):
        """operator_name reads from ROBOTHOR_OPERATOR_NAME."""
        monkeypatch.setenv("ROBOTHOR_OPERATOR_NAME", "Alice")
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        config = EngineConfig.from_env()
        assert config.operator_name == "Alice"


class TestManifestLoading:
    def test_load_manifest_valid(self, sample_manifest):
        path = sample_manifest / "test-agent.yaml"
        data = load_manifest(path)
        assert data is not None
        assert data["id"] == "test-agent"
        assert data["name"] == "Test Agent"

    def test_load_manifest_missing(self, tmp_path):
        result = load_manifest(tmp_path / "nonexistent.yaml")
        assert result is None

    def test_load_manifest_invalid_yaml(self, tmp_path):
        bad = tmp_path / "bad.yaml"
        bad.write_text("not: valid: yaml: [")
        result = load_manifest(bad)
        assert result is None

    def test_load_manifest_no_id(self, tmp_path):
        no_id = tmp_path / "no-id.yaml"
        no_id.write_text("name: No ID Agent\ndescription: Missing ID field\n")
        result = load_manifest(no_id)
        assert result is None

    def test_load_all_manifests(self, sample_manifest):
        manifests = load_all_manifests(sample_manifest)
        assert len(manifests) == 1
        assert manifests[0]["id"] == "test-agent"

    def test_load_all_manifests_empty_dir(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        assert load_all_manifests(empty) == []

    def test_load_all_manifests_nonexistent(self, tmp_path):
        assert load_all_manifests(tmp_path / "nope") == []


class TestManifestToAgentConfig:
    def test_basic_conversion(self):
        manifest = {
            "id": "my-agent",
            "name": "My Agent",
            "description": "Test",
            "model": {
                "primary": "openrouter/test/model",
                "fallbacks": ["openrouter/test/fb1"],
            },
            "schedule": {
                "cron": "*/30 * * * *",
                "timezone": "UTC",
                "timeout_seconds": 300,
            },
            "delivery": {
                "mode": "announce",
                "channel": "telegram",
                "to": "12345",
            },
            "tools_allowed": ["list_tasks"],
            "tools_denied": ["message"],
            "instruction_file": "brain/MY_AGENT.md",
            "bootstrap_files": ["brain/AGENTS.md"],
            "task_protocol": True,
            "sla": {"urgent": "30m"},
        }
        config = manifest_to_agent_config(manifest)
        assert config.id == "my-agent"
        assert config.model_primary == "openrouter/test/model"
        assert config.model_fallbacks == ["openrouter/test/fb1"]
        assert config.cron_expr == "*/30 * * * *"
        assert config.delivery_mode == DeliveryMode.ANNOUNCE
        assert config.delivery_to == "12345"
        assert config.tools_allowed == ["list_tasks"]
        assert config.tools_denied == ["message"]
        assert config.task_protocol is True
        assert config.sla == {"urgent": "30m"}

    def test_minimal_manifest(self):
        config = manifest_to_agent_config({"id": "bare"})
        assert config.id == "bare"
        assert config.name == "bare"
        assert config.model_primary == ""
        assert config.delivery_mode == DeliveryMode.NONE
        assert config.tools_allowed == []

    def test_invalid_delivery_mode(self):
        config = manifest_to_agent_config({"id": "x", "delivery": {"mode": "invalid_mode"}})
        assert config.delivery_mode == DeliveryMode.NONE

    def test_max_iterations_from_manifest(self):
        """max_iterations is read from the schedule section."""
        manifest = {
            "id": "limited-agent",
            "schedule": {"max_iterations": 8},
        }
        config = manifest_to_agent_config(manifest)
        assert config.max_iterations == 8

    def test_max_iterations_default(self):
        """max_iterations defaults to 20 when not specified."""
        config = manifest_to_agent_config({"id": "bare"})
        assert config.max_iterations == 20

    def test_hooks_parsed_from_manifest(self):
        """Hooks are parsed from manifest into AgentHook dataclasses."""
        manifest = {
            "id": "hooked-agent",
            "hooks": [
                {"stream": "email", "event_type": "email.new", "message": "New mail"},
                {"stream": "calendar", "event_type": "calendar.new"},
            ],
        }
        config = manifest_to_agent_config(manifest)
        assert len(config.hooks) == 2
        assert isinstance(config.hooks[0], AgentHook)
        assert config.hooks[0].stream == "email"
        assert config.hooks[0].event_type == "email.new"
        assert config.hooks[0].message == "New mail"
        assert config.hooks[1].message == ""  # Default

    def test_hooks_invalid_entries_skipped(self):
        """Invalid hook entries are silently skipped."""
        manifest = {
            "id": "bad-hooks",
            "hooks": [
                {"stream": "email"},  # Missing event_type
                {"event_type": "email.new"},  # Missing stream
                "not-a-dict",
                {"stream": "email", "event_type": "email.new", "message": "Valid"},
            ],
        }
        config = manifest_to_agent_config(manifest)
        assert len(config.hooks) == 1
        assert config.hooks[0].event_type == "email.new"

    def test_hooks_empty_list(self):
        """Empty hooks list produces empty hooks field."""
        config = manifest_to_agent_config({"id": "bare", "hooks": []})
        assert config.hooks == []

    def test_hooks_missing(self):
        """No hooks field produces empty hooks field."""
        config = manifest_to_agent_config({"id": "bare"})
        assert config.hooks == []

    def test_heartbeat_parsed_from_manifest(self):
        """Heartbeat section creates HeartbeatConfig on AgentConfig."""
        manifest = {
            "id": "main",
            "name": "Robothor",
            "schedule": {"timezone": "America/New_York"},
            "heartbeat": {
                "cron": "0 6-22/4 * * *",
                "instruction_file": "brain/HEARTBEAT.md",
                "session_target": "isolated",
                "max_iterations": 15,
                "timeout_seconds": 600,
                "delivery": {
                    "mode": "announce",
                    "channel": "telegram",
                    "to": "99999999",
                },
                "context_files": ["brain/memory/status.md"],
                "peer_agents": ["email-classifier"],
                "bootstrap_files": ["brain/AGENTS.md"],
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert isinstance(config.heartbeat, HeartbeatConfig)
        assert config.heartbeat.cron_expr == "0 6-22/4 * * *"
        assert config.heartbeat.instruction_file == "brain/HEARTBEAT.md"
        assert config.heartbeat.session_target == "isolated"
        assert config.heartbeat.max_iterations == 15
        assert config.heartbeat.timeout_seconds == 600
        assert config.heartbeat.delivery_mode == DeliveryMode.ANNOUNCE
        assert config.heartbeat.delivery_channel == "telegram"
        assert config.heartbeat.delivery_to == "99999999"
        assert config.heartbeat.warmup_context_files == ["brain/memory/status.md"]
        assert config.heartbeat.warmup_peer_agents == ["email-classifier"]
        assert config.heartbeat.bootstrap_files == ["brain/AGENTS.md"]
        # token_budget is auto-derived at runtime, not parsed from YAML
        assert config.heartbeat.token_budget == 0

    def test_heartbeat_missing_is_none(self):
        """No heartbeat key → None."""
        config = manifest_to_agent_config({"id": "bare"})
        assert config.heartbeat is None

    def test_heartbeat_without_cron_is_none(self):
        """Heartbeat without cron → None."""
        manifest = {
            "id": "test",
            "heartbeat": {
                "instruction_file": "brain/HEARTBEAT.md",
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is None

    def test_heartbeat_inherits_timezone(self):
        """Heartbeat inherits timezone from schedule when not specified."""
        manifest = {
            "id": "test",
            "schedule": {"timezone": "US/Eastern"},
            "heartbeat": {"cron": "0 * * * *"},
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.timezone == "US/Eastern"

    def test_heartbeat_overrides_timezone(self):
        """Heartbeat can override timezone from schedule."""
        manifest = {
            "id": "test",
            "schedule": {"timezone": "US/Eastern"},
            "heartbeat": {"cron": "0 * * * *", "timezone": "UTC"},
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.timezone == "UTC"

    def test_heartbeat_tools_allowed_parsed(self):
        """`heartbeat_tools_allowed` restricts scout's tool list without
        touching the parent agent's `tools_allowed`."""
        manifest = {
            "id": "main",
            "heartbeat": {
                "cron": "0 * * * *",
                "heartbeat_tools_allowed": [
                    "list_tasks",
                    "create_task",
                    "update_task",
                    "read_file",
                ],
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.tools_allowed == [
            "list_tasks",
            "create_task",
            "update_task",
            "read_file",
        ]

    def test_heartbeat_tools_allowed_default_empty(self):
        """When not set, heartbeat.tools_allowed is empty (inherits parent)."""
        manifest = {"id": "main", "heartbeat": {"cron": "0 * * * *"}}
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.tools_allowed == []

    def test_heartbeat_task_authorship_agent(self):
        """`task_authorship_agent` lets scout file tasks under a distinct
        author id (e.g. 'scout') for CRM timeline attribution."""
        manifest = {
            "id": "main",
            "heartbeat": {
                "cron": "0 * * * *",
                "task_authorship_agent": "scout",
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.task_authorship_agent == "scout"


class TestWorkerConfigParsing:
    """`worker:` block parses into WorkerConfig (symmetric to heartbeat)."""

    def test_worker_parsed_from_manifest(self):
        manifest = {
            "id": "main",
            "name": "Robothor",
            "schedule": {"timezone": "America/New_York"},
            "worker": {
                "cron": "0 */2 7-22 * * *",
                "instruction_file": "brain/WORKER.md",
                "session_target": "persistent",
                "max_iterations": 30,
                "timeout_seconds": 900,
                "cost_budget_usd": 2.0,
                "persistent_history_limit": 6,
                "delivery": {
                    "mode": "announce",
                    "channel": "telegram",
                    "to": "99999999",
                },
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.worker is not None
        assert isinstance(config.worker, WorkerConfig)
        assert config.worker.cron_expr == "0 */2 7-22 * * *"
        assert config.worker.instruction_file == "brain/WORKER.md"
        assert config.worker.session_target == "persistent"
        assert config.worker.max_iterations == 30
        assert config.worker.timeout_seconds == 900
        assert config.worker.cost_budget_usd == 2.0
        assert config.worker.persistent_history_limit == 6
        assert config.worker.delivery_mode == DeliveryMode.ANNOUNCE
        assert config.worker.delivery_to == "99999999"

    def test_worker_missing_is_none(self):
        config = manifest_to_agent_config({"id": "bare"})
        assert config.worker is None

    def test_worker_without_cron_is_none(self):
        manifest = {
            "id": "main",
            "worker": {"instruction_file": "brain/WORKER.md"},
        }
        config = manifest_to_agent_config(manifest)
        assert config.worker is None

    def test_worker_inherits_timezone(self):
        manifest = {
            "id": "main",
            "schedule": {"timezone": "US/Eastern"},
            "worker": {"cron": "0 */2 * * *"},
        }
        config = manifest_to_agent_config(manifest)
        assert config.worker is not None
        assert config.worker.timezone == "US/Eastern"


class TestLoadAgentConfig:
    def test_load_by_filename(self, sample_manifest):
        config = load_agent_config("test-agent", sample_manifest)
        assert config is not None
        assert config.id == "test-agent"
        assert config.model_primary == "openrouter/test/model"

    def test_load_nonexistent(self, tmp_path):
        empty = tmp_path / "agents"
        empty.mkdir()
        assert load_agent_config("nonexistent", empty) is None


class TestBuildSystemPrompt:
    def test_instruction_only(self, tmp_path):
        (tmp_path / "instructions.md").write_text("You are a test agent.")
        config = AgentConfig(id="t", name="t", instruction_file="instructions.md")
        parts = build_system_prompt(config, tmp_path)
        prompt = parts.full_text()
        assert "You are a test agent." in prompt

    def test_instruction_plus_bootstrap(self, tmp_path):
        (tmp_path / "instr.md").write_text("Main instructions.")
        (tmp_path / "shared.md").write_text("Shared context.")
        config = AgentConfig(
            id="t",
            name="t",
            instruction_file="instr.md",
            bootstrap_files=["shared.md"],
        )
        parts = build_system_prompt(config, tmp_path)
        prompt = parts.full_text()
        assert "Main instructions." in prompt
        assert "Shared context." in prompt
        assert "---" in prompt  # separator

    def test_missing_instruction_file(self, tmp_path):
        config = AgentConfig(id="t", name="t", instruction_file="missing.md")
        parts = build_system_prompt(config, tmp_path)
        prompt = parts.full_text()
        # Only the time context is present when instruction file is missing
        assert "Current time:" in prompt

    def test_large_file_loads_fully(self, tmp_path):
        """Large instruction files are loaded in full — never truncated."""
        big_content = "HEADER\n" + "x" * 20_000 + "\nFOOTER"
        (tmp_path / "big.md").write_text(big_content)
        config = AgentConfig(id="t", name="t", instruction_file="big.md")
        parts = build_system_prompt(config, tmp_path)
        prompt = parts.full_text()
        assert "HEADER" in prompt
        assert "FOOTER" in prompt  # Would be lost under old truncation
        assert "Current time:" in prompt

    def test_total_limit_raises(self, tmp_path):
        """Exceeding the total char limit raises ValueError, not silent truncation."""
        import pytest

        overflow = BOOTSTRAP_TOTAL_MAX_CHARS // 2 + 100
        (tmp_path / "instr.md").write_text("i" * overflow)
        (tmp_path / "bs1.md").write_text("b" * overflow)
        config = AgentConfig(
            id="t",
            name="t",
            instruction_file="instr.md",
            bootstrap_files=["bs1.md"],
        )
        with pytest.raises(ValueError, match="system prompt is .* chars"):
            build_system_prompt(config, tmp_path)

    def test_no_files(self):
        config = AgentConfig(id="t", name="t")
        parts = build_system_prompt(config, Path("/nonexistent"))
        prompt = parts.full_text()
        # Only time context when no files exist
        assert "Current time:" in prompt
        assert "UTC offset:" in prompt


class TestOperatorStandingInstructions:
    """The operator's own fragment, ``brain/agents/<id>.d/operator.md``.

    It is the operator's, not the plugin's: an edit reaches the next run
    without touching the instruction file the agent ships with, and it sits
    after every file the manifest names, so it reads as the last word.
    """

    HEADING = "Standing instructions from the operator"

    @staticmethod
    def _fragment(workspace: Path, agent_id: str, text: str) -> Path:
        from robothor.engine.config import operator_fragment_path

        path = operator_fragment_path(agent_id, workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_the_fragment_lives_beside_the_agents_own_fragments(self, tmp_path):
        from robothor.engine.config import operator_fragment_path

        assert operator_fragment_path("example-agent", tmp_path) == (
            tmp_path / "brain" / "agents" / "example-agent.d" / "operator.md"
        )

    def test_it_comes_after_the_bootstrap_files_under_a_fixed_heading(self, tmp_path):
        (tmp_path / "instr.md").write_text("Shipped instructions.")
        (tmp_path / "shared.md").write_text("Shared context.")
        self._fragment(tmp_path, "si-order", "Copy Bob on every reply.")
        config = AgentConfig(
            id="si-order",
            name="t",
            instruction_file="instr.md",
            bootstrap_files=["shared.md"],
        )

        body = build_system_prompt(config, tmp_path).static_body

        assert body.index("Shipped instructions.") < body.index("Shared context.")
        assert body.index("Shared context.") < body.index(self.HEADING)
        assert body.index(self.HEADING) < body.index("Copy Bob on every reply.")

    def test_an_edit_reaches_the_next_prompt(self, tmp_path):
        import os

        (tmp_path / "instr.md").write_text("Shipped instructions.")
        path = self._fragment(tmp_path, "si-edit", "First version.")
        config = AgentConfig(id="si-edit", name="t", instruction_file="instr.md")
        assert "First version." in build_system_prompt(config, tmp_path).static_body

        path.write_text("Second version.")
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

        body = build_system_prompt(config, tmp_path).static_body
        assert "Second version." in body
        assert "First version." not in body

    def test_an_empty_or_missing_fragment_adds_nothing(self, tmp_path):
        (tmp_path / "instr.md").write_text("Shipped instructions.")
        missing = AgentConfig(id="si-missing", name="t", instruction_file="instr.md")
        assert self.HEADING not in build_system_prompt(missing, tmp_path).static_body

        self._fragment(tmp_path, "si-empty", "  \n\n")
        empty = AgentConfig(id="si-empty", name="t", instruction_file="instr.md")
        assert self.HEADING not in build_system_prompt(empty, tmp_path).static_body

    def test_it_counts_toward_the_total_limit(self, tmp_path):
        import pytest

        (tmp_path / "instr.md").write_text("i" * (BOOTSTRAP_TOTAL_MAX_CHARS - 1_000))
        self._fragment(tmp_path, "si-limit", "o" * 5_000)
        config = AgentConfig(id="si-limit", name="t", instruction_file="instr.md")

        with pytest.raises(ValueError, match="system prompt is .* chars"):
            build_system_prompt(config, tmp_path)

    @staticmethod
    def _linked_agents(workspace: Path, target: Path, agent_id: str, text: str) -> None:
        (target / f"{agent_id}.d").mkdir(parents=True)
        (target / f"{agent_id}.d" / "operator.md").write_text(text)
        (workspace / "brain").mkdir(exist_ok=True)
        (workspace / "brain" / "agents").symlink_to(target, target_is_directory=True)

    def test_a_linked_agents_directory_outside_the_workspace_never_stops_a_run(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "instr.md").write_text("Shipped instructions.")
        self._linked_agents(workspace, tmp_path / "outside", "si-linked-out", "Outside.")
        config = AgentConfig(id="si-linked-out", name="t", instruction_file="instr.md")

        body = build_system_prompt(config, workspace).static_body

        assert "Shipped instructions." in body
        assert "Outside." not in body
        assert self.HEADING not in body

    def test_a_linked_fragment_is_skipped_like_the_store_refuses_it(self, tmp_path):
        """The dashboard cannot read or save through a link, so the prompt does
        not use one either: what the panel shows is what the agent gets."""
        (tmp_path / "instr.md").write_text("Shipped instructions.")
        self._linked_agents(tmp_path, tmp_path / "real-agents", "si-linked-in", "Linked.")
        config = AgentConfig(id="si-linked-in", name="t", instruction_file="instr.md")

        body = build_system_prompt(config, tmp_path).static_body

        assert "Linked." not in body

    @staticmethod
    def _age(path: Path, seconds: int) -> None:
        import os

        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + seconds * 1_000_000_000))

    def test_deleting_it_behind_a_newer_fragment_drops_it(self, tmp_path):
        """The cache stamp must see a change to any one file, not only the
        newest: a plugin fragment newer than the operator's must not hide the
        operator's file going away."""
        (tmp_path / "instr.md").write_text("Shipped instructions.")
        plugin = tmp_path / "brain" / "agents" / "si-delete.d" / "plugin.md"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("Plugin fragment.")
        path = self._fragment(tmp_path, "si-delete", "Copy Bob on every reply.")
        self._age(plugin, 100)
        config = AgentConfig(
            id="si-delete",
            name="t",
            instruction_file="instr.md",
            bootstrap_files=["brain/agents/si-delete.d/plugin.md"],
        )
        assert "Copy Bob on every reply." in build_system_prompt(config, tmp_path).static_body

        path.unlink()

        body = build_system_prompt(config, tmp_path).static_body
        assert "Copy Bob on every reply." not in body
        assert self.HEADING not in body

    def test_an_edit_older_than_a_newer_fragment_still_reaches_the_prompt(self, tmp_path):
        """A restore that keeps the file's old mtime (``cp -p``, a backup tool)
        still changes the prompt when another file is newer."""
        (tmp_path / "instr.md").write_text("Shipped instructions.")
        plugin = tmp_path / "brain" / "agents" / "si-older.d" / "plugin.md"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("Plugin fragment.")
        path = self._fragment(tmp_path, "si-older", "First version.")
        self._age(plugin, 100)
        config = AgentConfig(
            id="si-older",
            name="t",
            instruction_file="instr.md",
            bootstrap_files=["brain/agents/si-older.d/plugin.md"],
        )
        assert "First version." in build_system_prompt(config, tmp_path).static_body

        path.write_text("Second version.")
        self._age(path, 10)

        body = build_system_prompt(config, tmp_path).static_body
        assert "Second version." in body
        assert "First version." not in body

    def test_an_agent_on_a_pinned_snapshot_is_unaffected(self, tmp_path):
        self._fragment(tmp_path, "si-pinned", "Unreviewed standing instruction.")
        config = AgentConfig(
            id="si-pinned",
            name="t",
            instruction_file="brain/WORKER.md",
            fleet_release_id="release-1",
            knowledge_snapshot=(("brain/WORKER.md", "Pinned knowledge."),),
        )

        body = build_system_prompt(config, tmp_path).static_body

        assert "Pinned knowledge." in body
        assert "Unreviewed standing instruction." not in body
        assert self.HEADING not in body


class TestResolveEnvVars:
    def test_expands_string(self, monkeypatch):
        monkeypatch.setenv("MY_VAR", "hello")
        assert _resolve_env_vars("${MY_VAR}") == "hello"

    def test_missing_var_becomes_empty(self, monkeypatch):
        monkeypatch.delenv("MISSING_VAR", raising=False)
        assert _resolve_env_vars("${MISSING_VAR}") == ""

    def test_nested_dict(self, monkeypatch):
        monkeypatch.setenv("CHAT_ID", "12345")
        data = {"delivery": {"to": "${CHAT_ID}", "mode": "announce"}}
        result = _resolve_env_vars(data)
        assert isinstance(result, dict)
        delivery = result["delivery"]
        assert isinstance(delivery, dict)
        assert delivery["to"] == "12345"
        assert delivery["mode"] == "announce"

    def test_nested_list(self, monkeypatch):
        monkeypatch.setenv("VAL", "resolved")
        data = ["${VAL}", "plain"]
        result = _resolve_env_vars(data)
        assert result == ["resolved", "plain"]

    def test_non_string_passthrough(self):
        assert _resolve_env_vars(42) == 42
        assert _resolve_env_vars(True) is True
        assert _resolve_env_vars(None) is None

    def test_manifest_env_var_expansion(self, tmp_path, monkeypatch):
        """load_manifest expands ${VAR} patterns from env vars."""
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "99999999")
        manifest = tmp_path / "test.yaml"
        manifest.write_text('id: test\ndelivery:\n  to: "${ROBOTHOR_TELEGRAM_CHAT_ID}"\n')
        data = load_manifest(manifest)
        assert data is not None
        assert data["delivery"]["to"] == "99999999"


class TestDeliveryToFallbackChain:
    """delivery_to falls back from ROBOTHOR_TELEGRAM_CHAT_ID to TELEGRAM_CHAT_ID."""

    def test_agent_delivery_to_prefers_prefixed_var(self, monkeypatch):
        """ROBOTHOR_TELEGRAM_CHAT_ID takes priority over TELEGRAM_CHAT_ID."""
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "111")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "222")
        config = manifest_to_agent_config({"id": "test", "delivery": {"mode": "announce"}})
        assert config.delivery_to == "111"

    def test_agent_delivery_to_falls_back_to_unprefixed(self, monkeypatch):
        """When ROBOTHOR_TELEGRAM_CHAT_ID is missing, TELEGRAM_CHAT_ID is used."""
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "222")
        config = manifest_to_agent_config({"id": "test", "delivery": {"mode": "announce"}})
        assert config.delivery_to == "222"

    def test_agent_delivery_to_manifest_value_wins(self, monkeypatch):
        """Explicit delivery.to in manifest overrides env vars."""
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "111")
        manifest = {"id": "test", "delivery": {"mode": "announce", "to": "999"}}
        config = manifest_to_agent_config(manifest)
        assert config.delivery_to == "999"

    def test_heartbeat_delivery_to_falls_back_to_unprefixed(self, monkeypatch):
        """Heartbeat delivery_to uses TELEGRAM_CHAT_ID when prefixed is missing."""
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "333")
        manifest = {
            "id": "main",
            "heartbeat": {
                "cron": "0 * * * *",
                "delivery": {"mode": "announce", "channel": "telegram"},
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.delivery_to == "333"

    def test_heartbeat_delivery_to_prefers_prefixed(self, monkeypatch):
        """Heartbeat delivery_to prefers ROBOTHOR_TELEGRAM_CHAT_ID."""
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "444")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "555")
        manifest = {
            "id": "main",
            "heartbeat": {
                "cron": "0 * * * *",
                "delivery": {"mode": "announce"},
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.delivery_to == "444"

    def test_heartbeat_delivery_to_manifest_wins(self, monkeypatch):
        """Explicit heartbeat delivery.to overrides env vars."""
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "444")
        manifest = {
            "id": "main",
            "heartbeat": {
                "cron": "0 * * * *",
                "delivery": {"mode": "announce", "to": "777"},
            },
        }
        config = manifest_to_agent_config(manifest)
        assert config.heartbeat is not None
        assert config.heartbeat.delivery_to == "777"

    def test_both_missing_gives_empty(self, monkeypatch):
        """When both env vars are missing, delivery_to is empty."""
        monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        config = manifest_to_agent_config({"id": "test", "delivery": {"mode": "announce"}})
        assert config.delivery_to == ""


# ── Goals parsing ──────────────────────────────────────────────────────


class TestGoalsParsing:
    """Tests for parsing goals: section from agent manifests."""

    def test_goals_parsed_from_manifest(self):
        manifest = {
            "id": "email-classifier",
            "goals": [
                {
                    "id": "high-completion",
                    "metric": "completion_rate",
                    "target": ">0.95",
                    "weight": 1.0,
                },
                {
                    "id": "fast-classification",
                    "metric": "avg_duration_ms",
                    "target": "<1800000",
                    "weight": 0.5,
                },
            ],
        }
        config = manifest_to_agent_config(manifest)
        assert len(config.goals) == 2
        assert config.goals[0]["id"] == "high-completion"
        assert config.goals[0]["metric"] == "completion_rate"
        assert config.goals[0]["target"] == ">0.95"
        assert config.goals[1]["weight"] == 0.5

    def test_no_goals_defaults_to_empty(self):
        config = manifest_to_agent_config({"id": "bare"})
        assert config.goals == []

    def test_goals_empty_list(self):
        config = manifest_to_agent_config({"id": "bare", "goals": []})
        assert config.goals == []


# The incident's exact defect: a list item at 4 spaces inside a 6-space
# `fallbacks:` list. This is what went into docs/agents/main.yaml at 09:38 on
# 2026-08-23 and took the primary agent off the air for 3h48m.
INCIDENT_YAML = """\
id: main
name: Main
model:
  primary: openrouter/stealth/ox-alpha
heartbeat:
  model:
    fallbacks:
      - openrouter/xiaomi/mimo-v2.5
      - openrouter/anthropic/claude-sonnet-4.6
    - ollama_chat/qwen3.8:27b
  max_iterations: 0
"""


class TestManifestScan:
    """`load_manifest` answers "here is the manifest, or nothing". Nothing is
    the same answer for four different situations, and on 2026-08-23 that cost
    the fleet its primary agent: a YAML typo made main.yaml unreadable,
    `load_all_manifests` silently dropped it, and five minutes later the
    scheduler's reconcile — unable to tell "broken" from "deleted" — DELETED
    main's heartbeat and worker schedules. Nothing alerted.

    `load_manifest_dir` exists so a caller can ask WHY a file yielded nothing.
    """

    def test_scan_reports_parse_failure_with_reason(self, tmp_path):
        (tmp_path / "main.yaml").write_text(INCIDENT_YAML)

        scan = load_manifest_dir(tmp_path)

        assert scan.manifests == ()
        assert [f.filename for f in scan.failures] == ["main.yaml"]
        assert scan.failures[0].error_type == "YAMLError"
        assert scan.failures[0].detail, "a failure with no detail is not actionable"
        assert not scan.clean

    def test_failure_never_carries_an_absolute_path(self, tmp_path):
        """Rule 1/2: platform code must not surface instance paths. This detail
        goes into an operator page, so it must be a bare filename."""
        (tmp_path / "main.yaml").write_text(INCIDENT_YAML)

        failure = load_manifest_dir(tmp_path).failures[0]

        assert failure.filename == "main.yaml"
        assert str(tmp_path) not in failure.filename
        assert str(tmp_path) not in failure.detail

    def test_scan_does_not_flag_defaults_or_schema_as_failures(self, tmp_path):
        """The anti-fatigue test, and the reason `skipped` exists.

        docs/agents/ ships _defaults.yaml and schema.yaml. Both are valid YAML,
        neither has an `id`, and both hit `load_manifest`'s `return None` on
        EVERY load. Classify those as failures and the guard fires forever on a
        healthy box, gets muted within a week, and becomes one more inert
        control.
        """
        (tmp_path / "_defaults.yaml").write_text("model:\n  primary: x\n")
        (tmp_path / "schema.yaml").write_text("required_fields:\n  - id\n")
        (tmp_path / "main.yaml").write_text("id: main\nname: Main\n")

        scan = load_manifest_dir(tmp_path)

        assert scan.failures == ()
        assert scan.clean
        assert [m["id"] for m in scan.manifests] == ["main"]
        assert set(scan.skipped) == {"_defaults.yaml", "schema.yaml"}

    def test_deleted_manifest_is_not_a_failure(self, tmp_path):
        """The discriminator. An agent the operator deliberately removed leaves
        no trace in any bucket; a broken one leaves a ManifestFailure. That
        difference is what lets reconcile prune the first and refuse the
        second."""
        (tmp_path / "worker.yaml").write_text("id: worker\nname: Worker\n")

        scan = load_manifest_dir(tmp_path)

        assert scan.clean
        assert [m["id"] for m in scan.manifests] == ["worker"]
        assert "main.yaml" not in [f.filename for f in scan.failures]
        assert "main.yaml" not in scan.skipped

    def test_scan_reports_unreadable_dir(self, tmp_path):
        """An unmounted workspace currently looks exactly like "the operator
        deleted every agent". It must not."""
        scan = load_manifest_dir(tmp_path / "does-not-exist")

        assert not scan.dir_readable
        assert not scan.clean
        assert scan.manifests == ()

    def test_scan_counts_what_it_looked_at(self, tmp_path):
        (tmp_path / "a.yaml").write_text("id: a\n")
        (tmp_path / "b.yaml").write_text("id: b\n")
        (tmp_path / "broken.yaml").write_text("not: valid: yaml: [")

        scan = load_manifest_dir(tmp_path)

        assert scan.scanned == 3
        assert len(scan.manifests) == 2
        assert len(scan.failures) == 1

    def test_load_all_manifests_still_drops_broken_files(self, tmp_path):
        """The 12 non-test call sites of load_all_manifests are deliberately
        untouched. Turning a one-file break into a fleet-wide exception would
        be a worse outage than the one being fixed."""
        (tmp_path / "good.yaml").write_text("id: good\nname: Good\n")
        (tmp_path / "bad.yaml").write_text("not: valid: yaml: [")

        result = load_all_manifests(tmp_path)

        assert [m["id"] for m in result] == ["good"]

    def test_load_manifest_contract_is_unchanged(self, tmp_path):
        """`load_manifest` still returns dict | None. The swallow was never the
        bug — the bug was that nobody above it could ask why."""
        bad = tmp_path / "bad.yaml"
        bad.write_text("not: valid: yaml: [")
        assert load_manifest(bad) is None

        good = tmp_path / "good.yaml"
        good.write_text("id: good\nname: Good\n")
        assert load_manifest(good)["id"] == "good"


class TestTelegramNamesAreCollapsed:
    """One canonical name per value, read through the settings registry.

    engine/config.py used to carry the fallback chain itself, in four separate
    places: `ROBOTHOR_TELEGRAM_CHAT_ID or TELEGRAM_CHAT_ID`, copy-pasted. The
    old name still works -- it is a declared alias -- but it is deprecated, and
    reading it says so once instead of silently resolving to whichever was set.
    """

    def test_engine_config_reads_the_canonical_name(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_BOT_TOKEN", "canonical-token")
        monkeypatch.setenv("ROBOTHOR_TELEGRAM_CHAT_ID", "111")
        config = EngineConfig.from_env()
        assert config.bot_token == "canonical-token"
        assert config.default_chat_id == "111"

    def test_the_deprecated_alias_still_works_and_warns_once(self, monkeypatch):
        import warnings

        from robothor.settings.aliases import reset_alias_warnings

        monkeypatch.delenv("ROBOTHOR_TELEGRAM_CHAT_ID", raising=False)
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "222")
        reset_alias_warnings()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            first = EngineConfig.from_env()
            manifest_to_agent_config({"id": "test", "delivery": {"mode": "announce"}})

        assert first.default_chat_id == "222"
        messages = [
            str(w.message)
            for w in caught
            if issubclass(w.category, DeprecationWarning) and "TELEGRAM_CHAT_ID" in str(w.message)
        ]
        assert len(messages) == 1, messages
        assert "ROBOTHOR_TELEGRAM_CHAT_ID" in messages[0]

    def test_engine_config_reads_no_telegram_names_itself(self):
        """The fallback chains are gone from the module, not just from one path."""
        from pathlib import Path

        import robothor.engine.config as module

        source = Path(module.__file__).read_text(encoding="utf-8")
        assert 'os.environ.get("TELEGRAM_BOT_TOKEN"' not in source
        assert 'os.environ.get("TELEGRAM_CHAT_ID"' not in source
        assert 'os.environ.get("ROBOTHOR_TELEGRAM_CHAT_ID"' not in source
