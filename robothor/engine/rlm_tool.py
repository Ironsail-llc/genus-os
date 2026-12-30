"""Deep Reason tool — RLM integration for heavy-context reasoning.

Wraps the `rlms` library to give agents programmatic access to Genus OS's
full memory system via a Python REPL.  The RLM session can write code that
calls search_memory, get_entity, read_file, and memory_block_read from
inside the REPL, navigating large context far more effectively than
vanilla LLM prompts.

Called from ``tools.py`` via ``asyncio.to_thread()`` (sync dispatch).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable
    from pathlib import Path


import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


# ─── Configuration ───────────────────────────────────────────────────


@dataclass
class DeepReasonConfig:
    """Runtime configuration for a deep_reason call."""

    root_model: str = field(
        default_factory=lambda: os.environ.get(
            "ROBOTHOR_RLM_ROOT_MODEL", "openrouter/anthropic/claude-sonnet-4.6"
        )
    )
    sub_model: str = field(
        default_factory=lambda: os.environ.get(
            "ROBOTHOR_RLM_SUB_MODEL", "openrouter/anthropic/claude-haiku-4.5"
        )
    )
    max_budget: float = field(
        default_factory=lambda: float(os.environ.get("ROBOTHOR_RLM_MAX_BUDGET", "2.0"))
    )
    max_timeout: int = field(
        default_factory=lambda: int(os.environ.get("ROBOTHOR_RLM_MAX_TIMEOUT", "240"))
    )
    max_iterations: int = field(
        default_factory=lambda: int(os.environ.get("ROBOTHOR_RLM_MAX_ITERATIONS", "30"))
    )
    max_depth: int = field(
        default_factory=lambda: int(os.environ.get("ROBOTHOR_RLM_MAX_DEPTH", "1"))
    )
    workspace: str = ""
    #: The tenant every memory read in the session acts as. Empty is resolved by
    #: :func:`robothor.tenancy.acting.resolve_acting_tenant` -- the default
    #: tenant on a single-tenant deployment, a refusal on any other.
    tenant_id: str = ""
    log_dir: str = field(
        default_factory=lambda: os.environ.get(
            "ROBOTHOR_RLM_LOG_DIR",
            str(
                Path(os.environ.get("ROBOTHOR_WORKSPACE", str(Path.home() / "robothor")))
                / "brain"
                / "memory"
                / "rlm-traces"
            ),
        )
    )


# ─── Sync wrappers for async memory tools ────────────────────────────
# RLM REPL runs sync Python.  These wrappers use asyncio.run() to bridge
# from sync → async since deep_reason itself runs in a separate OS thread
# (via asyncio.to_thread) with no event loop.


_T = TypeVar("_T")


def _as_tenant(tenant_id: str, call: Callable[[], _T]) -> _T:
    """Run one memory call with its connections bound to ``tenant_id``.

    Naming the tenant in the query is not enough under row-level security: the
    connection must be bound to it too, or the rows are invisible. The inner
    model calls these helpers from whatever thread the RLM library uses, so each
    binds its own scope rather than trusting the caller's context.
    """
    from robothor.db.connection import tenant_scope

    with tenant_scope(tenant_id):
        return call()


def _search_memory_rows(
    query: str, limit: int, *, tenant_id: str, source: str | None = None
) -> list[dict[str, Any]]:
    """Search and add current shared guidance inside the host-bound tenant scope."""
    from robothor.engine.tools.handlers.memory import _with_team_guidance, has_memory_source
    from robothor.memory.facts import search_facts

    def read() -> list[dict[str, Any]]:
        rows = (
            asyncio.run(search_facts(query, limit=limit, tenant_id=tenant_id))
            if not has_memory_source(source)
            else []
        )
        args = {"query": query, "limit": limit, "source": source}
        return _with_team_guidance(tenant_id, args, rows, deep=True)

    return _as_tenant(tenant_id, read)


def _make_search_memory_fn(*, tenant_id: str) -> Callable[..., str]:
    """Return a sync wrapper around ``search_facts``, bound to ``tenant_id``."""

    def search_memory(query: str, limit: int = 10, source: str | None = None) -> str:
        """Search remembered facts and built-in shared guidance. Returns JSON results."""
        from robothor.engine.tools.handlers.memory import KnowledgeUnavailableError
        from robothor.memory.recall import row_text

        try:
            results = _search_memory_rows(query, limit, tenant_id=tenant_id, source=source)
        except KnowledgeUnavailableError as exc:
            return json.dumps(exc.response())
        return json.dumps(
            [
                {
                    "fact": row_text(r),
                    "category": r.get("category", "team_knowledge"),
                    "confidence": r.get("confidence"),
                    "similarity": round(r.get("similarity", 0), 4),
                    **(
                        {
                            "source": "team_knowledge",
                            "knowledge_id": r["knowledge_id"],
                            "version": r["version"],
                        }
                        if r.get("source") == "team_knowledge"
                        else {}
                    ),
                }
                for r in results
            ],
            indent=2,
        )

    return search_memory


def _make_get_entity_fn(*, tenant_id: str) -> Callable[..., str]:
    """Return a sync wrapper around ``get_entity``, bound to ``tenant_id``."""

    def get_entity(name: str) -> str:
        """Look up an entity and its relationships in the knowledge graph. Returns JSON."""
        from robothor.memory.entities import get_entity as _get_entity

        result = _as_tenant(tenant_id, lambda: asyncio.run(_get_entity(name, tenant_id=tenant_id)))
        return json.dumps(result or {"name": name, "found": False}, indent=2, default=str)

    return get_entity


_READ_FILE_LIMIT = 200_000


def _make_read_file_fn(workspace: str) -> Callable[..., str]:
    """Return a sync file reader with 200 KB truncation."""

    def read_file(path: str) -> str:
        """Read a file from the workspace. Truncated to 200 KB."""
        p = Path(path)
        if not p.is_absolute() and workspace:
            p = Path(workspace) / p
        try:
            text = p.read_text()
            if len(text) > _READ_FILE_LIMIT:
                text = (
                    text[:_READ_FILE_LIMIT] + f"\n\n... [truncated at {_READ_FILE_LIMIT // 1000}KB,"
                    f" full file is {len(text)} chars]"
                )
            return text
        except Exception as e:
            return f"Error reading {path}: {e}"

    return read_file


def _make_memory_block_read_fn(*, tenant_id: str) -> Callable[..., str]:
    """Return a sync wrapper around ``read_block``, bound to ``tenant_id``."""

    def memory_block_read(block_name: str) -> str:
        """Read a named memory block. Returns JSON."""
        from robothor.engine.tools.handlers.memory import HIDDEN_BLOCK_ERROR, is_hidden_block
        from robothor.memory.blocks import read_block

        if is_hidden_block(block_name):
            return json.dumps({"error": HIDDEN_BLOCK_ERROR})
        result = _as_tenant(tenant_id, lambda: read_block(block_name, tenant_id=tenant_id))
        return json.dumps(result, indent=2)

    return memory_block_read


# ─── Context pre-loading ─────────────────────────────────────────────


def _load_context_source(src: dict[str, Any], workspace: str, *, tenant_id: str) -> str | None:
    """Pre-load a single context source as ``tenant_id``. Returns formatted string or None."""
    src_type = src.get("type", "")

    if src_type == "memory":
        query = src.get("query", "")
        limit = src.get("limit", 10)
        if not query:
            return None
        from robothor.engine.tools.handlers.memory import KnowledgeUnavailableError
        from robothor.memory.recall import row_text

        try:
            results = _search_memory_rows(
                query, limit, tenant_id=tenant_id, source=src.get("source")
            )
        except KnowledgeUnavailableError as exc:
            return str(exc)
        if not results:
            return None
        lines = [f"## Memory search: {query}"]
        lines.extend(
            f"- {row_text(r)}"
            if r.get("source") == "team_knowledge"
            else f"- [{r['category']}, conf={r['confidence']}] {row_text(r)}"
            for r in results
        )
        return "\n".join(lines)

    if src_type == "file":
        path = src.get("path", "")
        if not path:
            return None
        p = Path(path)
        if not p.is_absolute() and workspace:
            p = Path(workspace) / p
        try:
            text = p.read_text()
            if len(text) > _READ_FILE_LIMIT:
                text = (
                    text[:_READ_FILE_LIMIT] + f"\n... [truncated at {_READ_FILE_LIMIT // 1000}KB]"
                )
            return f"## File: {path}\n\n{text}"
        except Exception as e:
            logger.warning("Failed to load file context %s: %s", path, e)
            return None

    if src_type == "block":
        block_name = src.get("block_name", "")
        from robothor.engine.tools.handlers.memory import is_hidden_block

        if not block_name or is_hidden_block(block_name):
            return None
        from robothor.memory.blocks import read_block

        result = _as_tenant(tenant_id, lambda: read_block(block_name, tenant_id=tenant_id))
        if "error" in result:
            return None
        return f"## Memory block: {block_name}\n\n{result.get('content', '')}"

    if src_type == "entity":
        name = src.get("name", "")
        if not name:
            return None
        from robothor.memory.entities import get_entity

        entity: dict[str, Any] | None = _as_tenant(
            tenant_id, lambda: asyncio.run(get_entity(name, tenant_id=tenant_id))
        )
        if not entity:
            return None
        return f"## Entity: {name}\n\n{json.dumps(entity, indent=2, default=str)}"

    logger.warning("Unknown context source type: %s", src_type)
    return None


# ─── Custom tools for the RLM REPL ──────────────────────────────────


def _make_web_search_fn() -> Callable[..., str]:
    """Return a sync wrapper around SearXNG for web search.

    SearXNG runs on localhost:8888 — this is infrastructure code, not
    agent-facing, so localhost is fine (CLAUDE.md rule 7).
    """
    import urllib.error
    import urllib.parse
    import urllib.request

    def web_search(query: str, num_results: int = 5) -> str:
        """Search the web via SearXNG. Returns JSON list of results."""
        params = urllib.parse.urlencode(
            {"q": query, "format": "json", "categories": "general", "pageno": 1}
        )
        url = f"http://127.0.0.1:8888/search?{params}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "robothor-rlm/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
            results = data.get("results", [])[:num_results]
            return json.dumps(
                [
                    {
                        "title": r.get("title", ""),
                        "url": r.get("url", ""),
                        "content": r.get("content", "")[:500],
                    }
                    for r in results
                ],
                indent=2,
            )
        except urllib.error.URLError as e:
            return json.dumps({"error": f"SearXNG unavailable: {e}"})
        except Exception as e:
            return json.dumps({"error": f"Web search failed: {e}"})

    return web_search


def _shell(command: str, *, workspace: str = "", agent_id: str = "", verbose: bool = False) -> str:
    """Run one shell command for the inner reasoning model, scrubbed.

    Named and module-level so the suite can drive it: this used to be a closure
    running ``subprocess.run(shell=True)`` with no ``env=``, which put the
    engine's whole credential set into a command the INNER model composed —
    outside the exec ladder entirely, invisible under ``observe``, and available
    to any agent holding ``deep_reason`` whether or not it held ``exec``.

    No grants are passed. ``deep_reason`` is a reasoning aid, not a way to act
    as the instance; an agent that needs a credential in a shell has ``exec``
    and a manifest grant for the name.
    """
    import subprocess

    from robothor.engine.exec_env import build_exec_env
    from robothor.engine.operator_paths import command_refusal

    if refused := command_refusal(command, cwd=workspace or None):
        return f"ERROR: {refused['error']}"
    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=workspace or None,
            env=build_exec_env(agent_id=agent_id, mode=None).env,
        )
    except subprocess.TimeoutExpired:
        return "ERROR: Command timed out after 30 seconds"
    except Exception as exc:  # noqa: BLE001 - reported to the model, never raised
        return f"ERROR: {exc}"

    stdout = result.stdout[:4000] if result.stdout else ""
    stderr = result.stderr[:1000] if result.stderr else ""
    if len(result.stdout or "") > 4000:
        stdout += "\n... [truncated at 4KB]"
    if not verbose:
        if result.returncode != 0:
            return f"exit {result.returncode}\n{stdout}\n{stderr}".strip()
        return stdout or stderr or "(no output)"
    parts = []
    if stdout:
        parts.append(f"STDOUT:\n{stdout}")
    if stderr:
        parts.append(f"STDERR:\n{stderr}")
    if result.returncode != 0:
        parts.append(f"EXIT CODE: {result.returncode}")
    return "\n".join(parts) if parts else "(no output)"


def _make_exec_fn(workspace: str, agent_id: str = "") -> Callable[..., str]:
    """Return a sync shell executor with 30s timeout and 4K truncation.

    A thin wrapper over :func:`_shell`, which is where the environment is
    built. It used to be the implementation, with its own ``subprocess.run``
    and no ``env=``; two copies of a shell-out is two places to forget the
    scrub, and this one was the forgotten place.
    """

    def exec_shell(command: str) -> str:
        return _shell(command, workspace=workspace, agent_id=agent_id, verbose=True)

    return exec_shell


def _build_custom_tools(workspace: str, *, tenant_id: str) -> dict[str, dict[str, Any]]:
    """Build the custom_tools dict for the RLM instance; memory reads act as ``tenant_id``."""
    tools = {
        "search_memory": {
            "tool": _make_search_memory_fn(tenant_id=tenant_id),
            "description": (
                "Search remembered facts and, when the built-in knowledge service is active, "
                "current shared team guidance matching a query. Built-in staff-only "
                "documents are excluded from general search. "
                "Set source='team_knowledge' to search related staff references alone. "
                "Check that the text answers the question. Returns JSON results with category, "
                "confidence, similarity."
            ),
        },
        "get_entity": {
            "tool": _make_get_entity_fn(tenant_id=tenant_id),
            "description": (
                "Look up an entity (person, org, concept) and its relationships "
                "in the knowledge graph. Returns JSON."
            ),
        },
        "read_file": {
            "tool": _make_read_file_fn(workspace),
            "description": (
                "Read a file from the workspace. Paths relative to workspace root. "
                "Truncated to 200KB. Good for reading source code, configs, docs."
            ),
        },
        "memory_block_read": {
            "tool": _make_memory_block_read_fn(tenant_id=tenant_id),
            "description": (
                "Read a named memory block (persistent structured working memory). "
                "Returns JSON with block_name, content, last_written_at."
            ),
        },
        "web_search": {
            "tool": _make_web_search_fn(),
            "description": (
                "Search the web via SearXNG. Returns JSON list of results with "
                "title, url, content snippet. Good for fact-checking and research."
            ),
        },
        "exec_shell": {
            "tool": _make_exec_fn(workspace),
            "description": (
                "Execute a shell command (grep, find, wc, python, etc.). "
                "30s timeout, 4KB stdout limit. CWD is workspace root. "
                "Good for codebase analysis, running scripts, searching files."
            ),
        },
    }

    from robothor.engine.runtime.deep_tools import bind_tools

    return bind_tools(tools)


# ─── The inner model's namespace ─────────────────────────────────────

#: Top-level modules the inner model's code may not import. The library's
#: ``local`` environment runs that code inside the engine process with
#: ``__import__`` available, so without this it could import the memory or
#: database layer and name any tenant, bypassing the tenant-bound helpers above.
#: ``importlib``, ``sys`` and ``builtins`` are here because each is a one-step
#: way round the guard.
#:
#: This is NOT a sandbox: in-process Python can always reach a module some
#: other way (``print.__self__`` is the real ``builtins``). It removes the
#: direct path; the session-wide ``tenant_scope`` in :func:`execute_deep_reason`
#: is what still binds a database connection taken past it. Containing the
#: code means running it out of process.
_INNER_CODE_BLOCKED_IMPORTS = frozenset(
    {
        "robothor",
        "crm",
        "psycopg2",
        "psycopg",
        "asyncpg",
        "sqlalchemy",
        "redis",
        "importlib",
        "sys",
        "builtins",
    }
)


def _inner_import_guard_code() -> str:
    """The REPL ``setup_code`` that installs the import guard in the session.

    The library runs it once, before the model's first cell, in the same
    namespace; it replaces ``__import__`` in that namespace's own builtins dict,
    never the process's ``builtins`` module.

    It uses only syntax and names the library's restricted builtins carry (no
    ``frozenset``): the library reports a failing setup cell nowhere, so a name
    it lacks would leave the guard silently uninstalled.
    """
    blocked = "{" + ", ".join(repr(name) for name in sorted(_INNER_CODE_BLOCKED_IMPORTS)) + "}"
    return (
        "def _guard_imports(real, blocked):\n"
        "    def guarded(name, globals=None, locals=None, fromlist=(), level=0):\n"
        "        if level == 0 and name.partition('.')[0] in blocked:\n"
        "            raise ImportError(\n"
        "                f'{name} cannot be imported in deep_reason; '\n"
        "                'use search_memory, get_entity or memory_block_read'\n"
        "            )\n"
        "        return real(name, globals, locals, fromlist, level)\n"
        "    return guarded\n"
        "__builtins__['__import__'] = _guard_imports(\n"
        f"    __builtins__['__import__'], {blocked}\n"
        ")\n"
        "del _guard_imports\n"
    )


# ─── Main entry point ────────────────────────────────────────────────


def _notify_progress(
    callback: Callable[..., Any] | None, status: str, elapsed_s: float = 0
) -> None:
    if callback is not None:
        try:
            callback({"event": "deep_progress", "status": status, "elapsed_s": elapsed_s})
        except Exception as error:
            logger.debug("Deep progress delivery failed (%s)", type(error).__name__)


def execute_deep_reason(
    query: str,
    context: str = "",
    context_sources: list[dict[str, Any]] | None = None,
    config: DeepReasonConfig | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run a deep reasoning session using the RLM library.

    This is a sync function — called via ``asyncio.to_thread()`` from the
    tool executor in ``tools.py``.

    Returns a dict with ``response``, ``execution_time_s``, ``cost_usd``,
    ``context_chars``, and ``trajectory_file``, or an ``error`` key on failure.
    """
    if config is None:
        config = DeepReasonConfig()

    workspace = config.workspace

    # 0. The tenant every memory read below acts as. Resolved once, before any
    # read: a session that cannot name its tenant reads nothing.
    from robothor.tenancy.acting import TenantRequiredError, resolve_acting_tenant

    try:
        tenant_id = resolve_acting_tenant(config.tenant_id, surface="deep_reason")
    except TenantRequiredError as refused:
        _notify_progress(on_event, "failed")
        return {"error": str(refused)}

    # 1. Pre-load context from sources
    context_parts: list[str] = []
    if context:
        context_parts.append(context)

    if context_sources:
        for src in context_sources:
            try:
                loaded = _load_context_source(src, workspace, tenant_id=tenant_id)
                if loaded:
                    context_parts.append(loaded)
            except Exception as e:
                logger.warning("Failed to load context source %s: %s", src, e)

    full_context = "\n\n---\n\n".join(context_parts) if context_parts else ""

    # 2. Build custom tools
    custom_tools = _build_custom_tools(workspace, tenant_id=tenant_id)

    # 3. Create log directory
    log_dir = Path(config.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    # 4. Initialize RLM and run
    start_time = time.monotonic()
    try:
        from rlm import RLM
        from rlm.logger import RLMLogger

        rlm_logger = RLMLogger(log_dir=str(log_dir))

        rlm = RLM(
            backend="litellm",
            backend_kwargs={"model_name": config.root_model},
            other_backends=["litellm"],
            other_backend_kwargs=[{"model_name": config.sub_model}],
            environment="local",
            environment_kwargs={"setup_code": _inner_import_guard_code()},
            max_budget=config.max_budget,
            max_timeout=config.max_timeout,
            max_iterations=config.max_iterations,
            max_depth=config.max_depth,
            custom_tools=custom_tools,
            compaction=True,
            logger=rlm_logger,
        )

        _notify_progress(on_event, "running")
        # The inner model's code runs in this thread. Bind the whole session, so
        # a connection anything in it takes from the pool is scoped to the run's
        # tenant for row-level security, not to the process's own tenant.
        result = _as_tenant(
            tenant_id, lambda: rlm.completion({"context": full_context, "query": query})
        )

        elapsed = time.monotonic() - start_time

        # Extract cost from usage summary
        cost = 0.0
        if result.usage_summary and result.usage_summary.total_cost:
            cost = result.usage_summary.total_cost

        # Extract trajectory file path from logger
        trajectory_file = getattr(rlm_logger, "log_file_path", None)

        _notify_progress(on_event, "completed", round(elapsed, 1))
        return {
            "response": result.response,
            "execution_time_s": round(elapsed, 1),
            "cost_usd": round(cost, 4),
            "context_chars": len(full_context),
            "trajectory_file": trajectory_file,
        }

    except ImportError:
        _notify_progress(on_event, "failed")
        return {"error": ("rlms package not installed. Install with: pip install rlms")}
    except Exception as e:
        elapsed = time.monotonic() - start_time
        error_type = type(e).__name__
        _notify_progress(on_event, "failed", round(elapsed, 1))
        # Handle known RLM exceptions by type name (avoids importing them)
        if error_type == "BudgetExceededError":
            return {
                "error": f"RLM budget exceeded (${config.max_budget} limit): {e}",
                "execution_time_s": round(elapsed, 1),
                "partial": True,
            }
        if error_type == "TimeoutExceededError":
            return {
                "error": f"RLM timeout exceeded ({config.max_timeout}s limit): {e}",
                "execution_time_s": round(elapsed, 1),
                "partial": True,
            }
        logger.error("deep_reason failed: %s", e, exc_info=True)
        return {"error": f"deep_reason failed: {error_type}: {e}"}
