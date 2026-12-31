"""Check staff guidance on workflow restart without replaying any step."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import TYPE_CHECKING, Any

from robothor.engine.models import WorkflowStepStatus, WorkflowStepType
from robothor.engine.wrapped_call import inner_call

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from robothor.engine.config import EngineConfig
    from robothor.engine.models import AgentConfig, WorkflowDef, WorkflowRun, WorkflowStepDef
    from robothor.engine.skills import SkillDefinition


_READERS = {"invoke_skill": "skill", "skill_view": "name"}
_MAX_VERSIONS = 64


class _Reads:
    """One task's source versions, shared only with its child tool calls."""

    def __init__(self) -> None:
        self.versions: set[str] = set()
        self.invalid = False
        self.lock = Lock()

    def record(self, version: str | None) -> None:
        with self.lock:
            if not version:
                self.invalid = True
            elif not self.invalid:
                self.versions.add(version)
                if len(self.versions) > _MAX_VERSIONS:
                    self.invalid = True

    def checkpoint(self, *, agent: bool) -> str | list[str] | None:
        with self.lock:
            if self.invalid:
                return None
            if agent:
                return sorted(self.versions)
            return next(iter(self.versions)) if len(self.versions) == 1 else None


_reads: ContextVar[_Reads | None] = ContextVar("workflow_skills", default=None)


@contextmanager
def capture_skill(step: WorkflowStepDef, marker: dict[str, Any] | None) -> Iterator[None]:
    """A retry replaces its own receipt. Parallel branches have distinct collectors."""
    agent = step.type == WorkflowStepType.AGENT
    reads_skill = agent
    if marker and step.type == WorkflowStepType.TOOL:
        name, _ = inner_call(step.tool_name, step.tool_args)
        reads_skill = name in _READERS
    sources = _Reads() if marker and reads_skill else None
    token = _reads.set(sources)
    try:
        yield
        if marker and sources is not None:
            marker.setdefault("skills", {})[step.id] = sources.checkpoint(agent=agent)
    finally:
        _reads.reset(token)


def note_skill(
    tenant: str, agent: str, name: str, catalog: dict[str, SkillDefinition], *, view: bool
) -> None:
    """Record the version used by the handler, never a later snapshot of the file."""
    sources = _reads.get()
    if sources is not None:
        from robothor.engine.skill_version import receipt

        sources.record(receipt(tenant, agent, name, catalog, view=view))


def standing_version(tenant: str, agent: AgentConfig, workspace: Path) -> str | None:
    """Take a local version before the run. An edit during execution needs review too."""
    from robothor.engine.config import _operator_fragment, file_identity

    try:
        source: object
        if agent.knowledge_snapshot is not None:
            # A pinned prompt uses the verified release, never the local fragment.
            source = ("snapshot", agent.fleet_release_id, agent.knowledge_snapshot)
        else:
            path = _operator_fragment(agent, workspace)
            if path is None:
                # Both the editor and prompt builder deliberately skip linked paths.
                source = ("linked",)
            else:
                stamp = file_identity(path)
                if stamp is None:
                    # file_identity also returns None on an unreadable file. Only a
                    # genuinely absent optional fragment can match another absence.
                    try:
                        path.stat()
                    except FileNotFoundError:
                        pass
                    else:
                        return None
                source = ("local", str(path), stamp)
        return hashlib.sha256(json.dumps([tenant, agent.id, source]).encode()).hexdigest()
    except (TypeError, ValueError, OSError, RuntimeError):
        return None


def _standing_current(
    run: WorkflowRun, step: WorkflowStepDef, marker: dict[str, Any], config: EngineConfig | None
) -> bool:
    from robothor.engine.config import load_agent_config_or_reason

    versions = marker.get("standing")
    if config is None or not isinstance(versions, dict) or not versions.get(step.id):
        return False
    agent, _ = load_agent_config_or_reason(
        step.agent_id, config.manifest_dir, "workflow step", trigger_type="workflow"
    )
    return agent is not None and versions[step.id] == standing_version(
        run.tenant_id, agent, config.workspace
    )


def _used_skills_current(
    tenant: str, agent: str, catalog: dict[str, SkillDefinition], used: list[str]
) -> bool:
    """Match only previously observed bodies. Two versions of one skill cannot both match."""
    from robothor.engine.skill_version import lookup_key, receipt

    pending = set(used)
    keys = {s.split(":")[1] for s in used if s.startswith("i:")}
    for name in catalog:
        for view in (False, True):
            if lookup_key(tenant, agent, name, view=view) not in keys:
                continue
            version = receipt(tenant, agent, name, catalog, view=view)
            if not version or version not in pending:
                return False
            pending.remove(version)
            if not pending:
                return True
    return False


def saved_guidance_current(
    run: WorkflowRun, workflow: WorkflowDef, marker: dict[str, Any], config: EngineConfig | None
) -> bool:
    """Validate the bodies the completed steps actually returned, not usage counters."""
    from robothor.engine.skill_version import receipt
    from robothor.engine.skills import load_skills

    catalog = None
    saved = run.context.get("steps", {})
    versions = marker.get("skills", {})
    if not isinstance(versions, dict):
        return False
    for step in workflow.steps:
        for action in (step, *step.parallel_steps):
            entry = saved.get(action.id)
            if not entry or entry.get("status") != WorkflowStepStatus.COMPLETED:
                continue
            if action.type == WorkflowStepType.AGENT:
                if not _standing_current(run, action, marker, config):
                    return False
                used = versions.get(action.id)
                if not isinstance(used, list) or len(used) > _MAX_VERSIONS:
                    return False
                if used:
                    if catalog is None:
                        catalog = load_skills()
                    if not _used_skills_current(run.tenant_id, action.agent_id, catalog, used):
                        return False
                continue
            if action.type != WorkflowStepType.TOOL:
                continue
            reader, _ = inner_call(action.tool_name, action.tool_args)
            field = _READERS.get(reader)
            if not field:
                continue
            output = entry.get("tool_output")
            name = output.get(field) if isinstance(output, dict) else None
            if not isinstance(name, str):
                return False
            if catalog is None:
                catalog = load_skills()
            version = receipt(
                run.tenant_id,
                f"workflow:{run.workflow_id}",
                name,
                catalog,
                view=reader == "skill_view",
            )
            if not version or versions.get(action.id) != version:
                return False
    return True
