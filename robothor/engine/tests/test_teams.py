"""Tests for agent teams and scratchpad."""

from __future__ import annotations

from unittest.mock import MagicMock

from robothor.engine.teams import Team, TeamManager, init_team_manager


class TestTeam:
    def test_default_timestamp(self):
        t = Team(team_id="t1", member_ids=["a", "b"])
        assert t.created_at > 0

    def test_fields(self):
        t = Team(team_id="research", member_ids=["main", "analyst"], objective="find data")
        assert t.team_id == "research"
        assert t.objective == "find data"
        assert len(t.member_ids) == 2


class TestTeamManager:
    def _mock_redis(self):
        """Create a mock Redis with in-memory hash storage."""
        r = MagicMock()
        store: dict[str, dict[str, str]] = {}

        def hset(key, *args, mapping=None, **kwargs):
            if mapping:
                store.setdefault(key, {}).update({str(k): str(v) for k, v in mapping.items()})
            elif len(args) >= 2:
                store.setdefault(key, {})[str(args[0])] = str(args[1])

        def hgetall(key):
            return {k.encode(): v.encode() for k, v in store.get(key, {}).items()}

        def hget(key, field):
            val = store.get(key, {}).get(field)
            return val.encode() if val else None

        def keys(pattern):
            import fnmatch

            return [k.encode() for k in store if fnmatch.fnmatch(k, pattern)]

        def delete(*del_keys):
            for k in del_keys:
                store.pop(k, None)

        r.hset = MagicMock(side_effect=hset)
        r.hgetall = MagicMock(side_effect=hgetall)
        r.hget = MagicMock(side_effect=hget)
        r.keys = MagicMock(side_effect=keys)
        r.delete = MagicMock(side_effect=delete)
        r.expire = MagicMock(return_value=True)
        r._store = store
        return r

    def test_create_team(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        team = tm.create_team("alpha", ["a", "b"], "research")
        assert team is not None
        assert team.team_id == "alpha"
        assert team.member_ids == ["a", "b"]

    def test_get_team(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("beta", ["x", "y"], "review")
        team = tm.get_team("beta")
        assert team is not None
        assert team.objective == "review"
        assert "x" in team.member_ids

    def test_get_nonexistent_team(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        assert tm.get_team("nope") is None

    def test_list_teams(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("t1", ["a"])
        tm.create_team("t2", ["b"])
        teams = tm.list_teams()
        assert len(teams) == 2
        ids = {t.team_id for t in teams}
        assert ids == {"t1", "t2"}

    def test_dissolve_team(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("doomed", ["a"])
        assert tm.dissolve_team("doomed") is True
        assert tm.get_team("doomed") is None

    def test_get_agent_teams(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("t1", ["agent-a", "agent-b"])
        tm.create_team("t2", ["agent-b", "agent-c"])
        assert tm.get_agent_teams("agent-b") == ["t1", "t2"]
        assert tm.get_agent_teams("agent-a") == ["t1"]
        assert tm.get_agent_teams("agent-z") == []

    def test_scratchpad_write_and_read(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("sp", ["a"])
        assert tm.scratchpad_write("sp", "status", "in_progress", agent_id="a") is True
        data = tm.scratchpad_read("sp", "status")
        assert "status" in data
        assert data["status"]["value"] == "in_progress"
        assert data["status"]["updated_by"] == "a"

    def test_scratchpad_read_all(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("sp2", ["a"])
        tm.scratchpad_write("sp2", "k1", "v1", agent_id="a")
        tm.scratchpad_write("sp2", "k2", "v2", agent_id="a")
        data = tm.scratchpad_read("sp2")
        assert "k1" in data
        assert "k2" in data

    def test_scratchpad_read_empty(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        data = tm.scratchpad_read("nonexistent")
        assert data == {}

    def test_no_redis(self):
        tm = TeamManager(redis_client=None)
        tm._get_redis = lambda: None  # type: ignore[method-assign]
        assert tm.create_team("x", ["a"]) is None
        assert tm.get_team("x") is None
        assert tm.list_teams() == []
        assert tm.dissolve_team("x") is False
        assert tm.scratchpad_write("x", "k", "v") is False
        assert tm.scratchpad_read("x") == {}


class TestTeamManagerSingleton:
    def test_init_and_get(self):
        from robothor.engine.teams import get_team_manager

        tm = init_team_manager(redis_client=MagicMock())
        assert get_team_manager() is tm


class TestTeamTenantIsolationAndTTL:
    def _mock_redis(self):
        return TestTeamManager()._mock_redis()

    def test_keys_are_scoped_by_tenant_id(self):
        from robothor.constants import DEFAULT_TENANT

        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("alpha", ["agent-alpha"], "research", tenant_id="tenant-a")
        tm.scratchpad_write("alpha", "k1", "v1", agent_id="agent-alpha", tenant_id="tenant-a")
        tm.create_team("beta", ["agent-beta"], "ops")

        assert "robothor:tenant-a:team:alpha" in r._store
        assert "robothor:tenant-a:team:alpha:scratchpad" in r._store
        assert f"robothor:{DEFAULT_TENANT}:team:beta" in r._store

    def test_teams_and_scratchpad_isolated_across_tenants(self):
        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        tm.create_team("shared-name", ["agent-alpha"], "tenant-a goal", tenant_id="tenant-a")
        tm.scratchpad_write(
            "shared-name", "note", "secret-a", agent_id="agent-alpha", tenant_id="tenant-a"
        )

        assert tm.get_team("shared-name", tenant_id="tenant-b") is None
        assert tm.list_teams(tenant_id="tenant-b") == []
        assert tm.get_agent_teams("agent-alpha", tenant_id="tenant-b") == []
        assert tm.scratchpad_read("shared-name", tenant_id="tenant-b") == {}

        # Dissolving in tenant-b must not affect tenant-a.
        tm.dissolve_team("shared-name", tenant_id="tenant-b")
        team_a = tm.get_team("shared-name", tenant_id="tenant-a")
        assert team_a is not None
        assert team_a.objective == "tenant-a goal"
        assert (
            tm.scratchpad_read("shared-name", "note", tenant_id="tenant-a")["note"]["value"]
            == "secret-a"
        )

    def test_default_ttl_applied_on_create_and_scratchpad_write(self, monkeypatch):
        from pydantic import ValidationError

        from robothor.engine import teams as teams_mod
        from robothor.settings import get_settings, reset_settings

        assert not hasattr(teams_mod, "TEAM_PREFIX")
        assert not hasattr(teams_mod, "TEAM_TTL_SECONDS")

        monkeypatch.delenv("ROBOTHOR_TEAM_TTL_SECONDS", raising=False)
        reset_settings()
        try:
            assert get_settings().engine.team_ttl_seconds == 604800
            r = self._mock_redis()
            tm = TeamManager(redis_client=r)
            tm.create_team("alpha", ["agent-alpha"], tenant_id="tenant-a")
            tm.scratchpad_write("alpha", "k", "v", agent_id="agent-alpha", tenant_id="tenant-a")

            r.expire.assert_any_call("robothor:tenant-a:team:alpha", 604800)
            r.expire.assert_any_call("robothor:tenant-a:team:alpha:scratchpad", 604800)

            monkeypatch.setenv("ROBOTHOR_TEAM_TTL_SECONDS", "3600")
            reset_settings()
            r2 = self._mock_redis()
            tm2 = TeamManager(redis_client=r2)
            tm2.create_team("beta", ["agent-alpha"], tenant_id="tenant-a")
            r2.expire.assert_any_call("robothor:tenant-a:team:beta", 3600)

            for bad in ("0", "-10", "not-an-int"):
                monkeypatch.setenv("ROBOTHOR_TEAM_TTL_SECONDS", bad)
                reset_settings()
                try:
                    get_settings()
                except ValidationError:
                    pass
                else:
                    raise AssertionError(
                        f"Expected ValidationError for ROBOTHOR_TEAM_TTL_SECONDS={bad!r}"
                    )
        finally:
            monkeypatch.delenv("ROBOTHOR_TEAM_TTL_SECONDS", raising=False)
            reset_settings()

    async def test_messaging_handlers_pass_tenant_id(self, monkeypatch):
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import messaging as handlers

        r = self._mock_redis()
        tm = TeamManager(redis_client=r)
        monkeypatch.setattr("robothor.engine.teams.get_team_manager", lambda: tm)

        ctx_a = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        ctx_b = ToolContext(agent_id="agent-beta", tenant_id="tenant-b")

        created = await handlers._handle_create_team(
            {"team_id": "t1", "members": ["agent-alpha"], "objective": "sync"}, ctx_a
        )
        assert created["team_id"] == "t1"
        assert "robothor:tenant-a:team:t1" in r._store

        written = await handlers._handle_team_scratchpad_write(
            {"team_id": "t1", "key": "status", "value": "ready"}, ctx_a
        )
        assert written["written"] is True
        assert "robothor:tenant-a:team:t1:scratchpad" in r._store

        read_a = await handlers._handle_team_scratchpad_read(
            {"team_id": "t1", "key": "status"}, ctx_a
        )
        assert read_a["data"]["status"]["value"] == "ready"

        read_b = await handlers._handle_team_scratchpad_read(
            {"team_id": "t1", "key": "status"}, ctx_b
        )
        assert read_b["data"] == {}
