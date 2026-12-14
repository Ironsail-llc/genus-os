"""Editing a task's tags without replacing them, and the tags the engine owns.

``update_task`` used to take only ``tags``, the whole list, so an agent adding
one tag silently dropped every other one, including the tags the engine reads
back (``escalation``, ``case:<key>``). The edit now has three parts, applied to
the task's CURRENT tags in one locked read-modify-write:

1. ``tags`` (when given) replaces the base list;
2. ``remove_tags`` removes the named tags from it;
3. ``add_tags`` appends the named tags that are not already there.

Order is kept, nothing is listed twice, and an engine-owned tag the task
carries survives unless the caller passes ``allow_dropping_engine_tags``. The
result says which engine-owned tags were kept that the call would have dropped.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from robothor.crm.task_tags import (
    ENGINE_OWNED_TAG_PREFIXES,
    ENGINE_OWNED_TAGS,
    apply_tag_edit,
    is_engine_owned,
)


class TestEngineOwnedSet:
    def test_escalation_and_case_prefix_are_engine_owned(self):
        assert "escalation" in ENGINE_OWNED_TAGS
        assert "case:" in ENGINE_OWNED_TAG_PREFIXES
        assert is_engine_owned("escalation")
        assert is_engine_owned("case:T-1")

    def test_ordinary_tags_are_not(self):
        for tag in ("billing", "thread", "escalations", "showcase:1", "Case", ""):
            assert not is_engine_owned(tag), tag


class TestAddAndRemove:
    def test_add_keeps_existing(self):
        result = apply_tag_edit(["billing", "urgent"], add=["follow-up"])
        assert result.tags == ["billing", "urgent", "follow-up"]
        assert result.kept_engine_tags == []

    def test_add_does_not_duplicate(self):
        result = apply_tag_edit(["billing", "urgent"], add=["urgent", "new", "new"])
        assert result.tags == ["billing", "urgent", "new"]

    def test_remove_removes_only_named(self):
        result = apply_tag_edit(["billing", "urgent", "thread"], remove=["urgent", "absent"])
        assert result.tags == ["billing", "thread"]

    def test_no_edit_leaves_tags(self):
        assert apply_tag_edit(["a", "b"]).tags == ["a", "b"]

    def test_current_none_is_empty(self):
        assert apply_tag_edit(None, add=["a"]).tags == ["a"]


class TestEngineOwnedTagsSurvive:
    def test_full_tags_drops_ordinary_keeps_engine_owned_and_reports(self):
        result = apply_tag_edit(["escalation", "billing", "case:T-1"], tags=["thread"])
        assert result.tags == ["thread", "escalation", "case:T-1"]
        assert result.kept_engine_tags == ["escalation", "case:T-1"]

    def test_full_tags_that_already_carry_them_reports_nothing(self):
        result = apply_tag_edit(["escalation", "case:T-1"], tags=["case:T-1", "escalation", "x"])
        assert result.tags == ["case:T-1", "escalation", "x"]
        assert result.kept_engine_tags == []

    def test_remove_cannot_drop_engine_owned(self):
        result = apply_tag_edit(
            ["escalation", "billing", "case:T-1"], remove=["case:T-1", "billing"]
        )
        assert result.tags == ["escalation", "case:T-1"]
        assert result.kept_engine_tags == ["case:T-1"]

    def test_override_drops_them_with_tags(self):
        result = apply_tag_edit(
            ["escalation", "billing", "case:T-1"],
            tags=["thread"],
            allow_dropping_engine_tags=True,
        )
        assert result.tags == ["thread"]
        assert result.kept_engine_tags == []

    def test_override_drops_them_with_remove(self):
        result = apply_tag_edit(
            ["escalation", "case:T-1"], remove=["escalation"], allow_dropping_engine_tags=True
        )
        assert result.tags == ["case:T-1"]

    def test_engine_owned_tag_the_call_introduces_is_not_protected(self):
        """Protection covers what the task carries, not what the call sends."""
        result = apply_tag_edit(["billing"], tags=["case:T-2"], remove=["case:T-2"])
        assert result.tags == []
        assert result.kept_engine_tags == []


class TestCombinedRule:
    def test_tags_sets_the_base_then_remove_then_add(self):
        result = apply_tag_edit(
            ["old", "escalation"],
            tags=["a", "b", "c"],
            remove=["b"],
            add=["c", "d"],
        )
        assert result.tags == ["a", "c", "escalation", "d"]
        assert result.kept_engine_tags == ["escalation"]

    def test_add_wins_over_remove_for_the_same_tag(self):
        result = apply_tag_edit(["a", "b"], remove=["b"], add=["b"])
        assert result.tags == ["a", "b"]

    def test_duplicates_in_full_tags_are_collapsed(self):
        assert apply_tag_edit([], tags=["a", "a", "b"]).tags == ["a", "b"]


# ── The DAL: one locked read-modify-write, scoped to the tenant ──


def _conn(current_row):
    cur = MagicMock()
    cur.fetchone.return_value = current_row
    cur.rowcount = 1
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    return conn, cur


def _update_params(cur) -> tuple[str, list]:
    for call in cur.execute.call_args_list:
        sql = call.args[0]
        if sql.lstrip().upper().startswith("UPDATE CRM_TASKS"):
            return sql, list(call.args[1])
    raise AssertionError("no UPDATE crm_tasks was executed")


class TestDalUpdateTaskTags:
    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_add_tags_reads_current_under_lock_and_writes_merged(self, get_conn, _audit):
        conn, cur = _conn({"status": "TODO", "tags": ["billing", "case:T-1"]})
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        result = update_task("t-1", tenant_id="test-tenant", add_tags=["thread"])

        select_sql, select_params = cur.execute.call_args_list[0].args
        assert "FOR UPDATE" in select_sql.upper()
        assert "tenant_id" in select_sql
        assert tuple(select_params) == ("t-1", "test-tenant")
        sql, params = _update_params(cur)
        assert "tags = %s" in sql
        assert ["billing", "case:T-1", "thread"] in params
        assert params[-2:] == ["t-1", "test-tenant"]
        assert result == {
            "success": True,
            "tags": ["billing", "case:T-1", "thread"],
            "kept_engine_tags": [],
        }
        conn.commit.assert_called_once()

    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_full_tags_keeps_engine_owned_and_reports(self, get_conn, _audit):
        conn, cur = _conn({"status": "TODO", "tags": ["escalation", "billing"]})
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        result = update_task("t-1", tenant_id="test-tenant", tags=["thread"])

        _sql, params = _update_params(cur)
        assert ["thread", "escalation"] in params
        assert result["kept_engine_tags"] == ["escalation"]

    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_override_drops_engine_owned(self, get_conn, _audit):
        conn, cur = _conn({"status": "TODO", "tags": ["escalation", "billing"]})
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        result = update_task(
            "t-1", tenant_id="test-tenant", tags=["thread"], allow_dropping_engine_tags=True
        )

        _sql, params = _update_params(cur)
        assert ["thread"] in params
        assert result["tags"] == ["thread"]

    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_missing_task_in_tenant_writes_nothing(self, get_conn, _audit):
        conn, cur = _conn(None)
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        assert update_task("t-1", tenant_id="other-tenant", add_tags=["x"]) is False
        assert all(
            not c.args[0].lstrip().upper().startswith("UPDATE") for c in cur.execute.call_args_list
        )

    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_status_and_tags_share_one_read(self, get_conn, _audit):
        conn, cur = _conn({"status": "TODO", "tags": ["a"]})
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        result = update_task(
            "t-1", tenant_id="test-tenant", status="IN_PROGRESS", remove_tags=["a"]
        )

        selects = [
            c for c in cur.execute.call_args_list if c.args[0].lstrip().upper().startswith("SELECT")
        ]
        assert len(selects) == 1
        assert result["tags"] == []

    @patch("robothor.crm.dal._safe_audit")
    @patch("robothor.crm.dal.get_connection")
    def test_update_without_tag_args_keeps_its_return_shape(self, get_conn, _audit):
        conn, _cur = _conn({"status": "TODO", "tags": ["a"]})
        get_conn.return_value = conn
        from robothor.crm.dal import update_task

        assert update_task("t-1", tenant_id="test-tenant", title="New") is True

    @pytest.mark.parametrize("bad", ["thread", [1, 2], {"a": 1}])
    def test_non_list_tag_args_are_refused(self, bad):
        from robothor.crm.dal import update_task

        result = update_task("t-1", tenant_id="test-tenant", add_tags=bad)
        assert isinstance(result, dict) and "error" in result
