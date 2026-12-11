"""The case an ``escalate_case`` call is about, and reading an uncertain one back.

An escalation names its case with ``caseKey`` (the caller's ticket or record
key) or, without one, with its sorted ``tags``. The task it creates carries the
tag ``case:<key>``. That key, with the calling agent, is the call's effect
target, so an escalation whose outcome is unknown fences that case only; the
read-back looks for the agent's escalation task tagged with the case: found is
applied (the task, ``created: false``), absent is not applied.
"""

from __future__ import annotations

from typing import Any

from robothor.engine.runtime import effects

TOOL = "escalate_case"
ESCALATION_TAG = "escalation"


def case_key(arguments: dict[str, Any]) -> str:
    """The caller's ``caseKey``, else ``tags:<sorted tags>``, else ``""``."""
    given = arguments.get("caseKey")
    if isinstance(given, str) and given.strip():
        return given.strip()
    tags = arguments.get("tags")
    if isinstance(tags, list | tuple):
        names = sorted({str(t).strip() for t in tags if str(t).strip()} - {ESCALATION_TAG})
        if names:
            return "tags:" + ",".join(names)
    return ""


def case_tag(key: str) -> str:
    return f"case:{key}"


def target(arguments: dict[str, Any], agent_id: str) -> dict[str, Any]:
    return {"caseKey": case_key(arguments), "agent": agent_id}


def find(tenant_id: str, agent_id: str, key: str, *, open_only: bool) -> dict[str, Any] | None:
    """The agent's escalation task for the case, newest first, or None."""
    from robothor.crm.dal import list_tasks

    rows = list_tasks(
        tags=[ESCALATION_TAG, case_tag(key)],
        created_by_agent=agent_id,
        exclude_resolved=open_only,
        include_snoozed=True,
        limit=1,
        tenant_id=tenant_id,
    )
    return rows[0] if rows else None


def verify(record: dict[str, Any]) -> effects.Verification:
    from robothor.db.connection import tenant_scope

    stored = record.get("target")
    if record.get("tool_name") != TOOL or not isinstance(stored, dict):
        return effects.Verification("unknown")
    key = str(stored.get("caseKey") or "")
    agent = str(stored.get("agent") or "")
    if not key or not agent:
        return effects.Verification("unknown")
    tenant_id = record["tenant_id"]
    with tenant_scope(tenant_id):
        task = find(tenant_id, agent, key, open_only=False)
    reference = f"crm_tasks:{agent}:{case_tag(key)}"
    if task is None:
        return effects.Verification("not_applied", True, reference)
    result = {
        "id": task["id"],
        "assigned_to_agent": task.get("assigned_to_agent"),
        "created": False,
    }
    return effects.Verification("applied", True, reference, result)
