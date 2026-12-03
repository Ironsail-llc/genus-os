"""Recovered effects supplement run status without inventing whole-request success."""

from dataclasses import replace
from uuid import uuid4

import pytest
from psycopg2.extras import Json

from robothor.engine import chat_recovery
from robothor.engine.runtime import ExecutionContext, effects
from robothor.engine.tests.test_chat_recovery import (  # noqa: F401
    identity,
    insert,
    private_database,
    records,
)


def effect(records, monkeypatch, auth, run, *, principal=None, tool="create_note"):  # noqa: F811
    monkeypatch.setattr(effects, "get_connection", records)
    ctx = ExecutionContext(auth.tenant_id, principal or auth.user_id, str(uuid4()))
    row = effects.begin(ctx, run, "main", tool, {"body": "synthetic"})
    effects.mark_dispatched(ctx, row["id"], run)
    effects.finish(ctx, row["id"], run, uncertain=True)
    return ctx, row


def test_polling_changes_from_uncertain_to_verified_without_reexecuting(records, monkeypatch):  # noqa: F811
    auth, client = identity(), str(uuid4())
    run = insert(records, auth, client, status="failed", verified_status=None)
    ctx, row = effect(records, monkeypatch, auth, run)
    pending = chat_recovery.read_outcome(auth, "web:main", client)
    assert pending["reconciliation_pending"] and not pending["verified"]
    assert "outcome is still unresolved" in pending["text"]
    effects.resolve(
        ctx,
        row["id"],
        lambda _: effects.Verification("applied", True, "synthetic-note", {"id": str(row["id"])}),
    )
    for _ in range(2):
        result = chat_recovery.read_outcome(auth, "web:main", client)
        assert result["state"] == "failed" and result["terminal"]
        assert not result["verified"] and not result["reconciliation_pending"]
        assert result["effects"][0]["verified"]
        assert "The CRM note was created" in result["text"]
        assert "without creating another note" in result["text"]
    with records() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM agent_runs WHERE tenant_id=%s", (auth.tenant_id,))
        assert cur.fetchone() == (1,)


@pytest.mark.parametrize("foreign", ["principal", "tenant", "unrelated"])
def test_receipts_cannot_cross_audit_ownership(records, monkeypatch, foreign):  # noqa: F811
    auth, client = identity(), str(uuid4())
    root = insert(records, auth, client)
    owner = replace(auth, tenant_id=str(uuid4())) if foreign == "tenant" else auth
    run = root
    if foreign in {"tenant", "unrelated"}:
        run = insert(
            records, owner, str(uuid4()), parent_run_id=root if foreign == "tenant" else None
        )
    effect(records, monkeypatch, owner, run, principal="other" if foreign == "principal" else None)
    assert chat_recovery.read_outcome(auth, "web:main", client)["effects"] == []


def test_delegated_uncertainty_overrides_parent_success_claim(records, monkeypatch):  # noqa: F811
    auth, client = identity(), str(uuid4())
    root = insert(records, auth, client, output_text="Everything is done.")
    child = insert(records, auth, str(uuid4()), parent_run_id=root, runtime_context=Json({}))
    effect(records, monkeypatch, auth, child)
    result = chat_recovery.read_outcome(auth, "web:main", client)
    assert not result["verified"] and result["reconciliation_pending"]
    assert "Everything is done" not in result["text"]
    assert len(result["effects"]) == 1


@pytest.mark.parametrize("deduplicated", [False, True])
def test_task_receipt_distinguishes_creation_from_existing_task(records, monkeypatch, deduplicated):  # noqa: F811
    auth, client = identity(), str(uuid4())
    run = insert(records, auth, client, status="failed", verified_status=None)
    ctx, row = effect(records, monkeypatch, auth, run, tool="create_task")
    effects.resolve(
        ctx,
        row["id"],
        lambda _: effects.Verification(
            "applied",
            True,
            "synthetic-task",
            {"id": str(uuid4()), "deduplicated": deduplicated},
        ),
    )
    result = chat_recovery.read_outcome(auth, "web:main", client)
    assert result["state"] == "failed" and not result["verified"]
    assert not result["reconciliation_pending"]
    assert result["effects"][0]["verified"]
    assert "without creating another task" in result["text"]
    if deduplicated:
        assert "The existing task was found" in result["text"]
        assert "task was created" not in result["text"]
    else:
        assert "The task was created" in result["text"]
    assert "task is complete" not in result["text"]


def test_sweep_release_is_not_reported_as_an_operator_decision(records, monkeypatch):  # noqa: F811
    auth, client = identity(), str(uuid4())
    run = insert(records, auth, client, status="failed", verified_status=None)
    ctx, row = effect(records, monkeypatch, auth, run, tool="gws_gmail_send")
    assert effects.expire(ctx, row["id"], actor="system:effect-sweep", note="window lapsed")
    result = chat_recovery.read_outcome(auth, "web:main", client)
    (receipt,) = result["effects"]
    assert receipt["expired"] and not receipt["operator_reconciled"]
    assert not receipt["verified"] and not result["reconciliation_pending"]
    assert "released automatically after 24 hours" in result["text"]
    assert "has not been independently verified" in result["text"]
    assert "operator" not in result["text"].lower()


def test_operator_reconciliation_keeps_its_wording(records, monkeypatch):  # noqa: F811
    auth, client = identity(), str(uuid4())
    run = insert(records, auth, client, status="failed", verified_status=None)
    ctx, row = effect(records, monkeypatch, auth, run, tool="gws_gmail_send")
    assert effects.attest(ctx, row["id"], actor="operator", note="Provider history reviewed")
    result = chat_recovery.read_outcome(auth, "web:main", client)
    (receipt,) = result["effects"]
    assert receipt["operator_reconciled"] and not receipt["expired"]
    assert "An operator recorded reconciliation" in result["text"]


async def test_missing_parent_rejection_keeps_its_receipt(records, monkeypatch):  # noqa: F811
    """A create_task refused for a missing parent stays visible to the operator."""
    from types import SimpleNamespace

    from robothor.crm.dal import classify_create_task_error
    from robothor.engine.runtime.current import active_context
    from robothor.engine.tools import dispatch

    class ParentForeignKeyError(Exception):
        pgcode = "23503"
        diag = SimpleNamespace(constraint_name="crm_tasks_parent_task_id_fkey")

    auth, client = identity(), str(uuid4())
    run = insert(records, auth, client, status="failed", verified_status=None)
    monkeypatch.setattr(effects, "get_connection", records)
    parent = "00000000-0000-4000-8000-000000000001"

    async def create_task(args, tool_context):
        return classify_create_task_error(ParentForeignKeyError(), parent)

    monkeypatch.setattr(dispatch, "_get_handlers", lambda: {"create_task": create_task})
    monkeypatch.setattr(
        "robothor.engine.tools.get_registry",
        lambda: SimpleNamespace(get_adapter_route=lambda name: None),
    )
    ctx = ExecutionContext(auth.tenant_id, auth.user_id, str(uuid4()))
    token = active_context.set(ctx)
    try:
        result = await dispatch._execute_tool(
            "create_task",
            {"title": "Child", "parentTaskId": parent},
            agent_id="main",
            run_id=run,
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_role="service",
        )
    finally:
        active_context.reset(token)
    assert result["code"] == "invalid_parent_task"

    outcome = chat_recovery.read_outcome(auth, "web:main", client)
    (receipt,) = outcome["effects"]
    assert receipt["status"] == "not_applied" and not receipt["verified"]
    assert not outcome["reconciliation_pending"]
    assert "The audit confirms that this action was not applied." in outcome["text"]
