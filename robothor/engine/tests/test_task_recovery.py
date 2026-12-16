"""Task recovery needs positive evidence and preserves validation failures."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from robothor.engine.runtime import effects, task_recovery
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)
from robothor.engine.tools import dispatch


def keyed_write(effect_db, ctx, effect_id):  # noqa: F811
    """What the DAL records before a host-keyed create: its write is locked."""
    from robothor.db import effect_writes

    with effect_db() as conn, conn.cursor() as cur:
        assert effect_writes.mark_keyed(cur, ctx.tenant_id, effect_id)


@pytest.mark.parametrize("case", ["missing", "foreign-tenant", "other-task"])
def test_task_readback_settles_absence_once_no_write_is_open(effect_db, case):  # noqa: F811
    """No row with the reserved id, and no transaction of the original write
    open: it can no longer land (a late one is refused at commit), so the
    attempt is not applied and the next create may go."""
    ctx = context()
    row = effects.begin(ctx, "worker", "main", "create_task", {"title": "Once"})
    effects.mark_dispatched(ctx, row["id"], "worker")
    keyed_write(effect_db, ctx, row["id"])
    effects.finish(ctx, row["id"], "worker", uncertain=True)
    if case != "missing":
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO crm_tasks(id,tenant_id,title) VALUES (%s,%s,'Once')",
                (
                    str(uuid4()) if case == "other-task" else row["id"],
                    str(uuid4()) if case == "foreign-tenant" else ctx.tenant_id,
                ),
            )
    assert task_recovery.recover(ctx, row["id"]) is None
    assert effects.read(ctx, row["id"])["state"] == "not_applied"
    effects.begin(ctx, "replacement", "main", "create_task", {"title": "Once"})


def test_absence_is_not_settled_for_a_write_that_never_took_the_keyed_path(effect_db):  # noqa: F811
    """A cross-tenant or adapter-routed create_task is journalled under the
    same tool but writes elsewhere, with no lock: its absence proves nothing."""
    ctx = context()
    row = effects.begin(ctx, "worker", "main", "create_task", {"title": "Once"})
    effects.mark_dispatched(ctx, row["id"], "worker")
    effects.finish(ctx, row["id"], "worker", uncertain=True)
    assert task_recovery.recover(ctx, row["id"]) is None
    assert effects.read(ctx, row["id"])["state"] == "uncertain"
    with pytest.raises(effects.EffectPendingError):
        effects.begin(ctx, "replacement", "main", "create_task", {"title": "Once"})


def test_a_created_then_deleted_task_settles_as_applied(effect_db):  # noqa: F811
    ctx = context()
    row = effects.begin(ctx, "worker", "main", "create_task", {"title": "Once"})
    effects.mark_dispatched(ctx, row["id"], "worker")
    effects.finish(ctx, row["id"], "worker", uncertain=True)
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tasks(id,tenant_id,title,deleted_at) VALUES (%s,%s,'Once',now())",
            (row["id"], ctx.tenant_id),
        )
    recovered = task_recovery.recover(ctx, row["id"])
    assert recovered["recovered"] and recovered["id"] == str(row["id"])
    assert recovered["deleted"] is True
    assert effects.read(ctx, row["id"])["state"] == "confirmed"


def test_task_identity_cannot_be_substituted_by_arguments(effect_db):  # noqa: F811
    ctx = context()
    args = {"title": "Once", "task_id": "model-supplied-id"}
    row = effects.begin(ctx, "worker", "main", "create_task", args)
    tool_context = SimpleNamespace(tenant_id=ctx.tenant_id, run_id="worker")
    token = effects.active_effect.set(row)
    try:
        assert task_recovery.task_options(tool_context, args) == {
            "task_id": str(row["id"]),
            "effect_id": str(row["id"]),
        }
        with pytest.raises(ValueError):
            task_recovery.task_options(tool_context, {"title": "Different"})
    finally:
        effects.active_effect.reset(token)


async def test_task_validation_error_is_not_returned_as_successful_task_id(monkeypatch):
    from robothor.crm import dal

    monkeypatch.setattr(
        dal, "create_task", lambda **kwargs: {"error": "synthetic validation failure"}
    )
    monkeypatch.setattr(dispatch, "_audit_tool_call", lambda *a, **k: None)
    result = await dispatch._execute_tool("create_task", {"title": "Once"}, user_role="service")
    assert result == {"error": "synthetic validation failure"}


@pytest.mark.parametrize("case", ["valid", "deleted", "foreign"])
def test_existing_task_receipt_is_scoped_immutable_and_read_back(effect_db, case):  # noqa: F811
    from robothor.engine.runtime.task_receipts import remember_existing

    ctx = context()
    existing, replacement = str(uuid4()), str(uuid4())
    with effect_db() as conn, conn.cursor() as cur:
        for identifier in [existing, replacement]:
            cur.execute(
                "INSERT INTO crm_tasks(id,tenant_id,title,body,status) VALUES (%s,%s,'Existing','Stored body','TODO')",
                (identifier, str(uuid4()) if case == "foreign" else ctx.tenant_id),
            )
    row = effects.begin(ctx, "worker", "main", "create_task", {"title": "Existing"})
    effects.mark_dispatched(ctx, row["id"], "worker")
    token = effects.active_effect.set(row)
    try:
        if case == "foreign":
            with pytest.raises(ValueError, match="could not be bound"):
                remember_existing(ctx.tenant_id, existing)
            assert effects.read(ctx, row["id"])["resolution"] is None
            return
        remember_existing(ctx.tenant_id, existing)
        with pytest.raises(ValueError, match="could not be bound"):
            remember_existing(ctx.tenant_id, replacement)
        effects.finish(ctx, row["id"], "worker", uncertain=True)
        with pytest.raises(ValueError, match="could not be bound"):
            remember_existing(ctx.tenant_id, existing)
    finally:
        effects.active_effect.reset(token)
    if case == "deleted":
        # The call returned an existing task that was deleted afterwards: it
        # still did what it did, so it settles as applied, saying so.
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("UPDATE crm_tasks SET deleted_at=now() WHERE id=%s", (existing,))
    result = task_recovery.recover(ctx, row["id"])
    assert result["id"] == existing and result["deduplicated"] and result["recovered"]
    assert result["body"] == "Stored body" and result["status"] == "TODO"
    assert result["verification_scope"] == "stored_task_snapshot"
    assert result.get("deleted", False) is (case == "deleted")
    assert effects.read(ctx, row["id"])["state"] == "confirmed"


def test_an_identity_mismatch_names_itself_as_not_applied():
    """Raised before any write, so the refusal can say nothing was applied."""
    from robothor.engine.runtime import note_recovery

    record = {"tool_name": "create_task", "tenant_id": "test-tenant", "run_id": "worker"}
    record["fingerprint"] = effects.fingerprint("create_task", {"title": "Once"})
    tool_context = SimpleNamespace(tenant_id="test-tenant", run_id="worker")
    token = effects.active_effect.set(record)
    try:
        for options, args in (
            (task_recovery.task_options, {"title": "Different"}),
            (note_recovery.note_options, {"title": "Once"}),
        ):
            with pytest.raises(effects.EffectIdentityError) as raised:
                options(tool_context, args)
            assert raised.value.refusal() == {
                "error": str(raised.value),
                "applied": False,
                "outcome_unknown": False,
                "retryable": False,
            }
    finally:
        effects.active_effect.reset(token)
