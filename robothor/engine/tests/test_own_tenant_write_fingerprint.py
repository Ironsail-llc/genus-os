"""A write that names its OWN tenant is the same action as one that does not.

``cross_tenant.admit`` strips ``tenant`` and ``dry_run`` before the handler
sees the arguments. ``create_task`` and ``create_note`` re-check the admission
fingerprint inside the handler, so the effect must be reserved for the
arguments the handler will be given; otherwise the handler refuses its own
dispatch, the effect is left with an unknown outcome and every later write in
the run is fenced.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.models import TriggerType
from robothor.engine.runtime import effects

TENANT = "test-tenant"


@pytest.fixture
def env():
    seen: list[dict[str, Any]] = []

    async def create_task(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        from robothor.engine.runtime.task_recovery import task_options

        seen.append({"args": dict(args), "options": task_options(ctx, args)})
        return {"ok": True}

    async def fake_invoke(name: str, args: dict[str, Any], ctx: Any, dispatch: Any) -> Any:
        """Reserve the effect for the arguments admission was given, as ``invoke`` does."""
        record = {
            "id": "11111111-1111-1111-1111-111111111111",
            "tool_name": name,
            "tenant_id": ctx.tenant_id,
            "run_id": ctx.run_id,
            "fingerprint": effects.fingerprint(name, args),
        }
        token = effects.active_effect.set(record)
        try:
            return await dispatch()
        finally:
            effects.active_effect.reset(token)

    session = SimpleNamespace(
        run=SimpleNamespace(
            parent_run_id=None,
            nesting_depth=0,
            trigger_type=TriggerType.WEBCHAT,
            is_benchmark=False,
        )
    )
    with (
        patch("robothor.engine.permissions.check_tool_permission", return_value=None),
        patch("robothor.engine.tools.dispatch._runtime_denial", AsyncMock(return_value=None)),
        patch(
            "robothor.engine.tools.dispatch._get_handlers",
            return_value={"create_task": create_task},
        ),
        patch("robothor.engine.tools.dispatch._audit_tool_call"),
        patch("robothor.engine.session_registry.lookup", return_value=session),
        patch("robothor.engine.runtime.effect_dispatch.invoke", fake_invoke),
    ):
        yield seen


def _call(args: dict[str, Any]) -> dict[str, Any]:
    from robothor.engine.tools.dispatch import _execute_tool

    return asyncio.run(
        _execute_tool(
            "create_task",
            args,
            agent_id="main",
            run_id="run-1",
            tenant_id=TENANT,
            user_id="alice",
            user_role="owner",
            accessible_tenant_ids=(TENANT,),
        )
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"tenant": TENANT},
        {"dry_run": False},
        {"tenant": TENANT, "dry_run": False},
    ],
)
def test_a_task_naming_its_own_tenant_is_created(env, extra):
    result = _call({"title": "Follow up with Alice", **extra})

    assert result == {"ok": True}, result
    (call,) = env
    assert "tenant" not in call["args"]
    assert call["options"] == {
        "task_id": "11111111-1111-1111-1111-111111111111",
        "effect_id": "11111111-1111-1111-1111-111111111111",
    }


def test_a_task_without_a_tenant_argument_is_unchanged(env):
    assert _call({"title": "Follow up with Alice"}) == {"ok": True}
    (call,) = env
    assert call["options"] == {
        "task_id": "11111111-1111-1111-1111-111111111111",
        "effect_id": "11111111-1111-1111-1111-111111111111",
    }
