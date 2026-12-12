"""Read back a CRM write keyed by an outside reference.

``create_message`` (with an ``externalId``), ``create_conversation`` and the
two ``resolve_*_by_identifier`` tools act on one outside reference each, and
the DAL is idempotent on it: a repeat returns the first row. So an uncertain
call is settled by looking the reference up -- the row exists (applied, the
row as the result, ``created: false``) or it does not (not applied: a retry
cannot make a second row, whatever the first call is still doing). A message
with no ``externalId`` has no reference and stays unknown; it keeps the fence
window and the expiry of any unverifiable write (``effect_tools.READBACK_NEEDS``).

``not_applied`` here means "no row yet", not "no row ever": an original call
still running (a timed-out thread) can still land after it. That is safe only
because the DAL is idempotent on the reference, so the retry the verdict lets
through returns that row instead of making a second one.

The lookup is tenant-wide and does not re-apply a restricted session's data
scope; the writes themselves refuse a restricted session a conversation it
cannot see.
"""

from __future__ import annotations

from typing import Any

from robothor.db.connection import tenant_scope
from robothor.engine.runtime import effects

TOOLS: frozenset[str] = frozenset(
    {
        "create_message",
        "create_conversation",
        "resolve_person_by_identifier",
        "resolve_company_by_identifier",
    }
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _lookup(tool: str, target: dict[str, Any], tenant_id: str) -> tuple[str, Any] | None:
    """``(reference, result-or-None)``; None when the target names no reference."""
    from robothor.crm import dal

    if tool == "create_message":
        external = _text(target.get("externalId"))
        try:
            conversation = int(str(target.get("conversationId")))
        except (TypeError, ValueError):
            return None
        if not external:
            return None
        row = dal.get_message_by_external_id(conversation, external, tenant_id=tenant_id)
        found = {**row, "created": False} if row else None
        return f"crm_messages:{conversation}:{external}", found
    if tool == "create_conversation":
        system, external = _text(target.get("externalSystem")), _text(target.get("externalId"))
        if not system or not external:
            return None
        convo = dal.get_conversation_by_reference(system, external, tenant_id=tenant_id)
        found = {"id": convo["id"], "created": False, "conversation": convo} if convo else None
        return f"crm_conversations:{system}:{external}", found
    system, identifier = _text(target.get("system")), _text(target.get("identifier"))
    if not system or not identifier:
        return None
    if tool == "resolve_person_by_identifier":
        key, row = "person", dal.get_person_by_identifier(system, identifier, tenant_id=tenant_id)
    else:
        key, row = "company", dal.get_company_by_identifier(system, identifier, tenant_id=tenant_id)
    found = {"id": row["id"], "created": False, "deleted": False, key: row} if row else None
    return f"{key}:{system}:{identifier}", found


def verify(record: dict[str, Any]) -> effects.Verification:
    from robothor.crm.models import json_safe

    tool = record.get("tool_name")
    target = record.get("target")
    if tool not in TOOLS or not isinstance(target, dict):
        return effects.Verification("unknown")
    tenant_id = record["tenant_id"]
    with tenant_scope(tenant_id):
        looked = _lookup(str(tool), target, tenant_id)
    if looked is None:
        return effects.Verification("unknown")
    reference, found = looked
    if found is None:
        return effects.Verification("not_applied", True, reference)
    return effects.Verification("applied", True, reference, json_safe(found))
