"""Tests for checkpointing."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from robothor.engine.checkpoint import CHECKPOINT_INTERVAL, CheckpointManager


class TestCheckpointManager:
    def test_should_checkpoint_at_interval(self):
        mgr = CheckpointManager(run_id="test", interval=5)
        for _ in range(4):
            mgr.record_success()
            assert not mgr.should_checkpoint()
        mgr.record_success()
        assert mgr.should_checkpoint()

    def test_should_not_checkpoint_at_zero(self):
        mgr = CheckpointManager(run_id="test")
        assert not mgr.should_checkpoint()

    def test_default_interval(self):
        mgr = CheckpointManager()
        assert mgr.interval == CHECKPOINT_INTERVAL

    def test_save_best_effort(self):
        """save() doesn't raise on DB failure."""
        mgr = CheckpointManager(run_id="test")
        with patch("robothor.db.connection.get_connection", side_effect=Exception("no db")):
            result = mgr.save(1, [{"role": "user", "content": "hi"}])
        assert result is False

    def test_save_success(self):
        """save() returns True when DB write succeeds."""
        mgr = CheckpointManager(run_id="test")
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = MagicMock()

        with patch("robothor.db.connection.get_connection", return_value=mock_conn):
            result = mgr.save(5, [{"role": "user", "content": "test"}], {"tool_calls": 3})
        assert result is True
        assert mgr._checkpoint_count == 1

    def test_load_latest_returns_none_on_failure(self):
        """load_latest() returns None when DB is unavailable."""
        with patch("robothor.db.connection.get_connection", side_effect=Exception("no db")):
            result = CheckpointManager.load_latest("nonexistent")
        assert result is None

    def test_load_checks_the_run_in_its_own_tenant_before_using_saved_state(self):
        from robothor.db.connection import current_tenant_scope
        from robothor.engine.checkpoint import CHECKPOINT_SCHEMA_VERSION

        opened = []

        def acquire():
            opened.append(current_tenant_scope())
            conn = MagicMock()
            conn.__enter__.return_value.cursor.return_value.fetchone.side_effect = [
                {"schema_version": CHECKPOINT_SCHEMA_VERSION, "scratchpad": {}},
                {"tenant_id": "owner"},
            ]
            return conn

        before = current_tenant_scope()
        with patch("robothor.db.connection.get_connection", side_effect=acquire):
            assert CheckpointManager.load_latest("prior", tenant_id="other") is None
            assert CheckpointManager.load_latest("prior", tenant_id="owner") is not None
        assert opened == ["other", "owner"]
        assert current_tenant_scope() == before


class TestCheckpointImages:
    """A turn's image blocks are not copied into every checkpoint row."""

    def _saved_messages(self, messages):
        import json

        mgr = CheckpointManager(run_id="test")
        mgr.record_success()
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        cursor = MagicMock()
        mock_conn.cursor.return_value = cursor
        with patch("robothor.db.connection.get_connection", return_value=mock_conn):
            assert mgr.save(1, messages) is True
        return json.loads(cursor.execute.call_args.args[1][2])

    def test_image_blocks_become_a_short_placeholder(self):
        data = "A" * 200_000
        turn = {
            "role": "user",
            "content": [
                {"type": "text", "text": "look at this\n   path: /inbox/shot.png"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
            ],
        }
        saved = self._saved_messages([{"role": "system", "content": "sys"}, turn])
        assert data not in str(saved)
        content = saved[1]["content"]
        assert content[0] == turn["content"][0]
        assert content[1]["type"] == "text"
        assert "image" in content[1]["text"]
        assert len(str(saved)) < 1_000

    def test_the_callers_messages_are_not_changed(self):
        block = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        turn = {"role": "user", "content": [{"type": "text", "text": "x"}, block]}
        self._saved_messages([turn])
        assert turn["content"][1] is block

    def test_text_only_messages_are_stored_as_they_are(self):
        msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
        assert self._saved_messages(msgs) == msgs


def test_a_tool_turn_survives_a_checkpoint_round_trip_unchanged():
    """A file the agent read keeps its ordinary values across save and resume,
    and a credential in it is still taken out."""
    import json

    from robothor.engine.checkpoint import _at_rest, _redacted

    file_text = '{"password": "test", "user": "alice"}'
    tool_turn = {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": json.dumps({"content": file_text, "path": "app.json"}),
    }
    saved = _at_rest([tool_turn])
    assert saved == [tool_turn]
    assert _redacted(saved) == [tool_turn]

    secret = "Fake" + "Value0123456789abcdXYZ"
    leaked = {**tool_turn, "content": json.dumps({"content": json.dumps({"password": secret})})}
    assert secret not in json.dumps(_at_rest([leaked]))


def test_a_stored_tool_turn_still_loses_a_short_named_credential():
    """Stored copies keep main's stricter ``NAME=value`` rule for tool turns.

    The live tool result keeps ``PASSWORD=hunter2x`` (too short to look like a
    credential), but a checkpoint outlives the turn and must not. Resume still
    reads the rest of the result, and a JSON member keeps its ordinary value.
    """
    import json

    from robothor.engine.checkpoint import _at_rest, _redacted

    for content in (
        "exit 0\nPASSWORD=hunter2x\nready",
        # Inside JSON an escaped newline is part of the value, as on main, so the
        # rest of the line is what resume must still read.
        json.dumps({"stdout": "PASSWORD=hunter2x ready", "exit_code": 0}),
    ):
        turn = {"role": "tool", "tool_call_id": "call_1", "content": content}
        saved = _at_rest([turn])
        assert "hunter2x" not in json.dumps(saved)
        assert "ready" in saved[0]["content"]
        resumed = _redacted(saved)
        assert resumed == saved

    kept = {"role": "tool", "tool_call_id": "call_2", "content": '{"password": "test"}'}
    assert _at_rest([kept]) == [kept]
