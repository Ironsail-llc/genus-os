"""Recover terminal-run admission and read back supported uncertain effects.

This step never retries a business action. Only a trusted provider verifier
can settle a dispatched effect as applied or not applied. An uncertain effect
for a tool with no verifier can never be read back, so once it is older than
``effects.UNCERTAIN_FENCE_WINDOW`` the sweep releases it as ``expired`` (an
audit entry, not evidence, and not an operator decision) instead of letting it
wedge admission indefinitely.
"""

import logging
from types import SimpleNamespace

from robothor.db.connection import tenant_scope
from robothor.engine.runtime import effects

logger = logging.getLogger(__name__)

SWEEP_ACTOR = "system:effect-sweep"
UNVERIFIABLE_GRACE = effects.UNCERTAIN_FENCE_WINDOW


def has_verifier(tool_name: str) -> bool:
    """Whether a readback verifier, the host's or the tool's plugin's, can settle it."""
    from robothor.engine.runtime import effect_tools

    return effect_tools.has_verifier(tool_name)


def _verified_tools() -> list[str]:
    from robothor.engine.runtime import effect_tools

    plugin = {name for name, spec in effect_tools.plugin_specs().items() if spec.verify}
    return sorted(effects.READBACK_TOOLS | plugin)


def reconcile_unverifiable(tenant_id: str) -> int:
    """Expire day-old uncertain effects that no verifier could ever settle.

    Goal-owned effects are left alone (``expire`` refuses them): their family
    fence is reconciled by the goal machinery, not by elapsed time.
    """
    from robothor.engine.runtime import effect_tools

    # A verified tool's row its read-back cannot look up expires like any other.
    unreadable, unreadable_params = effect_tools.unreadable_rows_sql()
    with tenant_scope(tenant_id), effects.get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT id,principal_id,tool_name FROM agent_runtime_effects
               WHERE tenant_id=%s AND state='uncertain' AND goal_id IS NULL
                 AND (NOT (tool_name = ANY(%s)) OR {unreadable})
                 AND updated_at < now() - %s::interval
               ORDER BY updated_at,id LIMIT 100""",  # noqa: S608 - constant SQL fragment
            (tenant_id, _verified_tools(), *unreadable_params, UNVERIFIABLE_GRACE),
        )
        rows = cur.fetchall()
    settled = 0
    for identifier, principal_id, tool_name in rows:
        scope = SimpleNamespace(tenant_id=tenant_id, principal_id=principal_id)
        note = (
            f"{tool_name} outcome unknown for over {UNVERIFIABLE_GRACE}; no readback "
            "verifier exists, released so later calls are not fenced indefinitely"
        )
        if effects.expire(scope, identifier, actor=SWEEP_ACTOR, note=note):
            settled += 1
    if settled:
        logger.info("Expired %d unverifiable uncertain effect(s)", settled)
    return settled


def sweep_terminal(tenant_id: str) -> int:
    """Bounded, repeatable housekeeping; failures leave the existing fence intact."""
    try:
        return _sweep_terminal(tenant_id)
    finally:
        # Plugin read-backs run whatever happened above: a run table this
        # sweep could not read is no reason to leave a verifiable write fenced.
        from robothor.engine.runtime import effect_tools

        effect_tools.sweep(tenant_id)


def _sweep_terminal(tenant_id: str) -> int:
    try:
        with tenant_scope(tenant_id), effects.get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """WITH abandoned AS (
                    SELECT e.id FROM agent_runtime_effects e
                    WHERE e.tenant_id=%s AND e.state IN ('prepared','dispatching')
                      AND (EXISTS (
                        SELECT 1 FROM agent_runs r
                        WHERE r.id::text=e.run_id AND r.tenant_id=e.tenant_id
                          AND r.status IN ('completed','failed','timeout','cancelled')
                      ) OR EXISTS (
                        SELECT 1 FROM workflow_runs w
                        WHERE w.id::text=e.run_id AND w.tenant_id=e.tenant_id
                          AND e.request_id=e.run_id
                          AND e.agent_id='workflow:' || w.workflow_id
                          AND w.status IN ('completed','failed','timeout','cancelled')
                      ))
                    ORDER BY e.created_at,e.id LIMIT 100
                    FOR UPDATE OF e SKIP LOCKED
                ) UPDATE agent_runtime_effects e SET
                    state=CASE WHEN e.state='prepared' THEN 'not_applied' ELSE 'uncertain' END,
                    version=e.version+1,updated_at=now()
                    FROM abandoned a WHERE e.id=a.id""",
                (tenant_id,),
            )
            count = cur.rowcount
        from robothor.engine.runtime import note_recovery, task_recovery

        note_recovery.sweep(tenant_id)
        task_recovery.sweep(tenant_id)
        reconcile_unverifiable(tenant_id)
        return int(count)
    except Exception:
        logger.warning("Terminal effect recovery deferred", exc_info=True)
        return 0
