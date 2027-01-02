import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

from robothor.engine import repair_recovery
from robothor.engine.models import AgentConfig, DeliveryMode
from robothor.identity import IdentityContext


async def test_verified_repair_resumes_original_request_once(tmp_path, monkeypatch):
    import robothor.engine.config as config_module
    import robothor.engine.task_registry as registry
    import robothor.identity as identity_module

    job_id = str(uuid.uuid4())
    path = tmp_path / "local/repairs" / job_id / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "status": "verified",
                "continuation": {
                    "user_id": "owner",
                    "tenant_id": "test",
                    "identity": {"channel": "telegram", "identifier": "123"},
                    "task_context": {
                        "request": "Finish the original browser task",
                        "mode": "execute",
                    },
                },
            }
        )
    )
    monkeypatch.setattr(repair_recovery, "existing_resume", lambda job: None)
    monkeypatch.setattr(
        identity_module,
        "resolve_identity",
        lambda *a, **k: IdentityContext(
            tenant_id="test", channel="telegram", identifier="123", verified=True, role="owner"
        ),
    )
    monkeypatch.setattr(
        config_module, "load_agent_config", lambda *a, **k: AgentConfig(id="main", name="Main")
    )
    coroutines = []
    monkeypatch.setattr(
        registry,
        "get_task_registry",
        lambda: SimpleNamespace(spawn=lambda coro, **kw: coroutines.append(coro)),
    )
    config = SimpleNamespace(workspace=tmp_path, manifest_dir=tmp_path)
    attended = []

    async def execute(**_kwargs):
        from robothor.engine.lanes import Lane, in_lane
        from robothor.engine.service_class import current_service_class

        with in_lane(Lane.INTERACTIVE):  # what its MANUAL trigger gets from the lanes
            attended.append(current_service_class())
        return SimpleNamespace(id="new-run", output_text="Resumed", error_message=None)

    runner = SimpleNamespace(execute=AsyncMock(side_effect=execute))
    assert (await repair_recovery.resume(job_id, runner, config))["status"] == "scheduled"
    assert (await repair_recovery.resume(job_id, runner, config))["status"] == "scheduled"
    assert len(coroutines) == 1
    await asyncio.create_task(coroutines[0])  # a task of its own, as the registry gives it
    assert attended == ["background"], "nobody waits for a run the repair started"
    kwargs = runner.execute.await_args.kwargs
    assert "Finish the original browser task" in kwargs["message"]
    assert "do not duplicate" in kwargs["message"]
    assert kwargs["agent_config"].delivery_mode == DeliveryMode.NONE
    assert kwargs["correlation_id"] == job_id
    from robothor.engine.run_identity import confined_to_own_tenant

    started = SimpleNamespace(
        trigger_type=kwargs["trigger_type"], trigger_detail=kwargs["trigger_detail"]
    )
    assert confined_to_own_tenant(started), "nobody is present: no other tenant"
    assert json.loads(path.read_text())["resume_run_id"] == "new-run"


async def test_plan_only_or_unverified_repairs_never_resume(tmp_path, monkeypatch):
    job_id = str(uuid.uuid4())
    path = tmp_path / "local/repairs" / job_id / "state.json"
    path.parent.mkdir(parents=True)
    for status, mode in [("tested", "execute"), ("verified", "plan")]:
        path.write_text(
            json.dumps({"status": status, "continuation": {"task_context": {"mode": mode}}})
        )
        runner = SimpleNamespace(execute=AsyncMock())
        result = await repair_recovery.resume(job_id, runner, SimpleNamespace(workspace=tmp_path))
        assert result["status"] == "no_execution_continuation"
        runner.execute.assert_not_called()
