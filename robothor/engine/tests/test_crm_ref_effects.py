# ruff: noqa: F811 - pytest fixtures arrive as parameters named like their imports
"""CRM writes keyed by an outside reference: their own fence, and a read-back.

``create_message``, ``create_conversation`` and the two ``resolve_*`` tools act
on one outside reference each (a conversation and message id, a ticket id, a
contact id), and the DAL is idempotent on it. So an uncertain call fences a
repeat on the same reference only, not every later call of the tool, and a
read-back settles it: the row exists (applied, with the row as the result) or
it does not (not applied; a retry cannot duplicate, the DAL dedupes on the
reference). The DAL lookups are stubbed; the ledger is a real database.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from robothor.engine.runtime import effect_tools, effects
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)

REF_TOOLS = {
    "create_message": ("conversationId", "externalId"),
    "create_conversation": ("externalSystem", "externalId"),
    "resolve_person_by_identifier": ("system", "identifier"),
    "resolve_company_by_identifier": ("system", "identifier"),
}


def _uncertain(ctx: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    row = effects.begin(ctx, "worker", "main", tool, args)
    assert effects.mark_dispatched(ctx, row["id"], "worker")
    assert effects.finish(ctx, row["id"], "worker", uncertain=True)
    return row


def _later(ctx: Any, n: int = 1) -> Any:
    return replace(ctx, request_id=f"later-{n}")


def _msg(conversation: int, external: str) -> dict[str, Any]:
    return {
        "conversationId": conversation,
        "content": "Where is my order?",
        "messageType": "incoming",
        "externalId": external,
    }


@pytest.fixture
def no_plugins(monkeypatch):
    monkeypatch.setattr(effect_tools, "plugin_specs", dict)


class TestDeclaredTargets:
    @pytest.mark.parametrize(("tool", "keys"), list(REF_TOOLS.items()))
    def test_each_tool_has_a_core_target_and_a_read_back(self, no_plugins, tool, keys):
        assert effect_tools.declared_target(tool) == keys
        assert effect_tools.fences_whole_tool(tool) is False
        assert effect_tools.has_verifier(tool) is True

    def test_the_target_is_the_reference_not_the_wording(self, no_plugins):
        target = effect_tools.target_of("create_message", _msg(7, "m-1"))
        assert target == {"conversationId": 7, "externalId": "m-1"}


class TestFence:
    def test_another_conversation_with_the_same_message_id_is_not_fenced(
        self, effect_db, no_plugins
    ):
        ctx = context()
        _uncertain(ctx, "create_message", _msg(1, "m-1"))
        row = effects.begin(_later(ctx), "worker", "main", "create_message", _msg(2, "m-1"))
        assert row["state"] == "prepared"

    def test_another_message_in_the_same_conversation_is_not_fenced(self, effect_db, no_plugins):
        ctx = context()
        _uncertain(ctx, "create_message", _msg(1, "m-1"))
        row = effects.begin(_later(ctx), "worker", "main", "create_message", _msg(1, "m-2"))
        assert row["state"] == "prepared"

    def test_the_same_reference_waits_until_read_back(self, effect_db, no_plugins):
        ctx = context()
        _uncertain(ctx, "create_message", _msg(1, "m-1"))
        reworded = {**_msg(1, "m-1"), "content": "reworded"}
        with pytest.raises(effects.EffectPendingError):
            effects.begin(_later(ctx), "worker", "main", "create_message", reworded)

    def test_another_ticket_is_not_fenced(self, effect_db, no_plugins):
        ctx = context()
        args = {"subject": "Refund", "externalSystem": "desk", "externalId": "T-1"}
        _uncertain(ctx, "create_conversation", args)
        other = {**args, "externalId": "T-2"}
        row = effects.begin(_later(ctx), "worker", "main", "create_conversation", other)
        assert row["state"] == "prepared"


class TestReadBack:
    def test_an_existing_message_settles_applied_and_the_retry_goes_ahead(
        self, effect_db, no_plugins
    ):
        ctx = context()
        row = _uncertain(ctx, "create_message", _msg(1, "m-1"))
        stored = {
            "id": 41,
            "conversation_id": 1,
            "content": "Where is my order?",
            "created_at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        }
        with patch("robothor.crm.dal.get_message_by_external_id", return_value=stored) as look:
            recovered = effect_tools.recover(ctx, row["id"])
        look.assert_called_once_with(1, "m-1", tenant_id=ctx.tenant_id)
        assert recovered is not None
        assert recovered["id"] == 41 and recovered["created"] is False
        json.dumps(recovered)  # stored in the ledger: JSON-safe
        assert effects.read(ctx, row["id"])["state"] == "confirmed"
        again = effects.begin(_later(ctx, 2), "worker", "main", "create_message", _msg(1, "m-1"))
        assert again["state"] == "prepared"

    def test_a_missing_message_settles_not_applied(self, effect_db, no_plugins):
        ctx = context()
        row = _uncertain(ctx, "create_message", _msg(1, "m-1"))
        with patch("robothor.crm.dal.get_message_by_external_id", return_value=None):
            assert effect_tools.recover(ctx, row["id"]) is None
        assert effects.read(ctx, row["id"])["state"] == "not_applied"
        again = effects.begin(_later(ctx), "worker", "main", "create_message", _msg(1, "m-1"))
        assert again["state"] == "prepared"

    def test_a_message_with_no_outside_id_cannot_be_read_back(self, effect_db, no_plugins):
        # No reference: a retry would add a second message, so it stays fenced
        # (on that conversation's unreferenced messages only).
        ctx = context()
        args = {"conversationId": 1, "content": "hello"}
        row = _uncertain(ctx, "create_message", args)
        with patch("robothor.crm.dal.get_message_by_external_id") as look:
            assert effect_tools.recover(ctx, row["id"]) is None
        look.assert_not_called()
        assert effects.read(ctx, row["id"])["state"] == "uncertain"
        with pytest.raises(effects.EffectPendingError):
            effects.begin(_later(ctx), "worker", "main", "create_message", args)
        row2 = effects.begin(_later(ctx, 2), "worker", "main", "create_message", _msg(1, "m-9"))
        assert row2["state"] == "prepared"

    def test_a_conversation_reads_back_by_its_reference(self, effect_db, no_plugins):
        ctx = context()
        args = {"subject": "Refund", "externalSystem": "desk", "externalId": "T-1"}
        row = _uncertain(ctx, "create_conversation", args)
        convo = {"id": 9, "subject": "Refund", "externalRef": {"system": "desk", "id": "T-1"}}
        with patch("robothor.crm.dal.get_conversation_by_reference", return_value=convo) as look:
            recovered = effect_tools.recover(ctx, row["id"])
        look.assert_called_once_with("desk", "T-1", tenant_id=ctx.tenant_id)
        assert recovered["id"] == 9 and recovered["created"] is False
        assert recovered["conversation"] == convo

    @pytest.mark.parametrize(
        ("tool", "lookup", "key"),
        [
            ("resolve_person_by_identifier", "get_person_by_identifier", "person"),
            ("resolve_company_by_identifier", "get_company_by_identifier", "company"),
        ],
    )
    def test_a_contact_reads_back_by_its_identifier(self, effect_db, no_plugins, tool, lookup, key):
        ctx = context()
        row = _uncertain(ctx, tool, {"system": "desk", "identifier": "u-1"})
        found = {"id": "11111111-1111-4111-8111-111111111111", "name": "x"}
        with patch(f"robothor.crm.dal.{lookup}", return_value=found) as look:
            recovered = effect_tools.recover(ctx, row["id"])
        look.assert_called_once_with("desk", "u-1", tenant_id=ctx.tenant_id)
        assert recovered["id"] == found["id"]
        assert recovered["created"] is False and recovered["deleted"] is False
        assert recovered[key] == found


def test_the_sweep_settles_them(effect_db, no_plugins):
    ctx = context()
    row = _uncertain(ctx, "create_message", _msg(1, "m-1"))
    with patch("robothor.crm.dal.get_message_by_external_id", return_value=None):
        effect_tools.sweep(ctx.tenant_id)
    assert effects.read(ctx, row["id"])["state"] == "not_applied"


# ── rows nothing can read back keep the 24-hour window and expire ────────────


def _age(effect_db: Any, effect_id: Any, *, hours: int = 25) -> None:
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_runtime_effects SET updated_at = now() - %s::interval WHERE id = %s",
            (f"{hours} hours", str(effect_id)),
        )


class TestUnreadableRowsStillLapse:
    """A create_message with no outside id cannot be read back, so it must keep
    the time limit every unverifiable write has: fenced for 24 hours, then
    released by the sweep. So must a row written before this tool declared a
    target (no target key, no outside id)."""

    def test_an_unreferenced_message_fence_lifts_after_the_window(self, effect_db, no_plugins):
        ctx = context()
        args = {"conversationId": 1, "content": "hello"}
        row = _uncertain(ctx, "create_message", args)
        _age(effect_db, row["id"])
        later = effects.begin(
            _later(ctx), "worker", "main", "create_message", {**args, "content": "x"}
        )
        assert later["state"] == "prepared"

    def test_a_referenced_message_stays_fenced_until_read_back(self, effect_db, no_plugins):
        ctx = context()
        row = _uncertain(ctx, "create_message", _msg(1, "m-1"))
        _age(effect_db, row["id"])
        # Reworded, so the identical-call fence does not answer for the window.
        reworded = {**_msg(1, "m-1"), "content": "reworded"}
        with pytest.raises(effects.EffectPendingError):
            effects.begin(_later(ctx), "worker", "main", "create_message", reworded)

    @pytest.mark.parametrize("blank", ["  ", "\t\n", " \r\n "])
    def test_a_blank_outside_id_counts_as_none(self, effect_db, no_plugins, blank):
        # The DAL strips the id (Python's strip), so a whitespace-only id writes
        # an unreferenced message that the read-back cannot find: it must lapse
        # like one.
        from robothor.engine.runtime import effect_recovery

        ctx = context()
        args = {"conversationId": 1, "content": "hello", "externalId": blank}
        row = _uncertain(ctx, "create_message", args)
        _age(effect_db, row["id"])
        later = effects.begin(
            _later(ctx), "worker", "main", "create_message", {**args, "content": "x"}
        )
        assert later["state"] == "prepared"
        assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 1

    def test_the_sweep_expires_an_unreferenced_message(self, effect_db, no_plugins):
        from robothor.engine.runtime import effect_recovery

        ctx = context()
        row = _uncertain(ctx, "create_message", {"conversationId": 1, "content": "hello"})
        referenced = _uncertain(_later(ctx, 3), "create_message", _msg(1, "m-1"))
        _age(effect_db, row["id"])
        _age(effect_db, referenced["id"])
        assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 1
        assert effects.read(ctx, row["id"])["state"] == "finished"
        assert effects.read(ctx, referenced["id"])["state"] == "uncertain"

    @pytest.mark.parametrize("external", [None, "\t\n"])
    def test_the_running_sweep_leaves_an_unreadable_row_to_lapse(
        self, effect_db, no_plugins, external
    ):
        # The daemon runs the read-back sweep on a timer. An unreadable row
        # must keep its age through it, so the window and the expiry still fire.
        from robothor.engine.runtime import effect_recovery

        ctx = context()
        args: dict[str, Any] = {"conversationId": 1, "content": "hello"}
        if external is not None:
            args["externalId"] = external
        row = _uncertain(ctx, "create_message", args)
        _age(effect_db, row["id"])
        effect_tools.sweep(ctx.tenant_id)
        later = effects.begin(
            _later(ctx), "worker", "main", "create_message", {**args, "content": "x"}
        )
        assert later["state"] == "prepared"
        assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 1

    def test_a_row_from_before_the_declared_target_lapses(self, effect_db, no_plugins):
        # Written by the previous release: no target key, no outside id. It
        # fences every create_message by its principal, as it did then, and
        # for no longer than it did then.
        from robothor.engine.runtime import effect_recovery

        ctx = context()
        row = _uncertain(ctx, "create_message", {"conversationId": 1, "content": "hello"})
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_runtime_effects SET target_key = NULL, "
                "target = '{\"conversationId\": 1}'::jsonb WHERE id = %s",
                (str(row["id"]),),
            )
        with pytest.raises(effects.EffectPendingError):
            effects.begin(_later(ctx), "worker", "main", "create_message", _msg(2, "m-5"))
        _age(effect_db, row["id"])
        prepared = effects.begin(_later(ctx, 2), "worker", "main", "create_message", _msg(2, "m-5"))
        assert prepared["state"] == "prepared"
        assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 1
