"""What tools a run gets, and how plan mode wraps its prompt.

Extracted from `execute`, which is 1,132 lines. Two things happen here that
are easy to get subtly wrong and were covered by no test:

* **The plan-mode sandwich.** Constraints go BEFORE the identity prompt and the
  reminder AFTER, so plan rules are not buried in the middle of SOUL.md's
  directives. Appending both at the end — the obvious simplification — puts the
  rules where a long identity prompt drowns them.
* **Adapter loading is non-fatal.** An external MCP server that is down must
  cost the agent that server's tools, not the whole run. `v2.mcp_servers` was
  dead code until it was wired in here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT
from robothor.engine.sanitize import sanitize_log as _sanitize

if TYPE_CHECKING:
    from collections.abc import Collection

logger = logging.getLogger(__name__)


@dataclass
class PreparedToolset:
    tool_schemas: list[dict[str, Any]]
    tool_names: list[str]
    system_prompt: str
    #: Allowed tools NOT in ``tool_schemas`` — reachable only via ``tool_call``.
    #: Empty when the toolset is not deferred.
    reachable_names: tuple[str, ...] = ()
    #: One sentence for the engine-context turn, or "" when there is nothing
    #: true to say. See :func:`deferred_toolset_note`.
    discovery_note: str = ""
    #: Delegated execution is enabled for this run's owner AND a live standing
    #: grant names this agent. False on every run that has not opted in, which
    #: is nearly all of them. The runner passes it to ``session.start`` so the
    #: prompt paragraph and the browser schema wording turn on together — they
    #: describe one feature, and both used to ship to everyone.
    autonomy_active: bool = False
    #: Opt-in tools the run's capability tier added. Empty when no widening
    #: tier was resolved.
    tier_unlocked: tuple[str, ...] = ()
    #: Mode-specific instructions (plan / deep plan) routed into the
    #: ENGINE_CONTEXT_ROLE turn so ``system_prompt`` stays byte-identical
    #: across mode transitions for prefix caching.
    mode_context: str = ""


def combine_engine_context(
    engine_preamble: str,
    mode_context: str = "",
    *,
    execution_mode: bool = False,
    readonly_mode: bool = False,
) -> str | None:
    """Assemble the ``ENGINE_CONTEXT_ROLE`` turn preserving ``system_prompt`` prefix cache."""
    parts: list[str] = []
    if engine_preamble:
        parts.append(engine_preamble)
    if mode_context:
        parts.append(mode_context)
    if execution_mode and not readonly_mode:
        from robothor.engine.prompts import EXECUTION_MODE_PREAMBLE

        parts.append(EXECUTION_MODE_PREAMBLE.strip())
    return "\n\n".join(parts) if parts else None


def deferred_toolset_note(visible: int, reachable: int) -> str:
    """What the agent is told about its own toolset, or nothing.

    Deferral is invisible from inside the turn: the model is handed a short
    list of schemas and no statement that there is a longer one. Given
    documentation that names ``gws_gmail_reply`` and a toolset that contains
    ``exec``, the cheapest way to obey is ``exec("gog gmail send …")`` — which
    is what production shows it doing.

    Nothing is said on a run that is NOT deferred: a sentence about a
    mechanism that is not running costs tokens to be wrong.
    """
    if reachable <= 0:
        return ""
    return (
        f"{visible} tools are in your toolset; {reachable} more are reachable: "
        "call tool_search(query) then tool_call(name, arguments)"
    )


_WORKSPACE_PRINCIPAL_PREFIXES: tuple[str, ...] = (
    "gws_",
    "gmail_",
    "calendar_",
    "drive_",
    "google_drive",
    "onedrive",
    "m365_",
)


def _has_workspace_principal_tools(tools: Collection[str]) -> bool:
    """Return True when ``tools`` includes mail, calendar, or drive tools."""
    from robothor.engine.tools.constants import WORKSPACE_TOOLS

    return any(t in WORKSPACE_TOOLS or t.startswith(_WORKSPACE_PRINCIPAL_PREFIXES) for t in tools)


def principals_note(tools: Collection[str] | None = None) -> str:
    """One line naming the two principals this run acts between.

    When ``tools`` is supplied and contains no mail, calendar, or drive tools,
    returns ``""`` so non-workspace agents do not pay tokens for account
    disambiguation they cannot act on. When ``tools`` is ``None``, always
    returns the sentence (preserving backward compatibility for callers without
    a tool list).

    The assistant is a SEPARATE Google (or Microsoft 365) account from the
    operator: its own address, its own calendar, its own Drive. Nothing in a run said so, and on
    2026-09-16 the model wrote the operator's itinerary to ``primary`` — its own
    calendar — added the operator as an attendee, and reported it as done. Every
    step was locally reasonable for an agent that believed "my calendar" and
    "the operator's calendar" were one thing.

    Both halves come from configuration, never a literal: the assistant's
    address from the declared ``channels.ai_email`` setting
    (``ROBOTHOR_AI_EMAIL``), the operator from ``~/.robothor/owner.yaml``. Read
    through ``get_settings`` rather than ``os.environ`` so the value has one
    definition and appears in ``genus config``.

    **Always returns a sentence, even with neither configured.** It used to
    return ``""`` there, which was wrong twice over:

    * the fact this line exists to carry — the two accounts are SEPARATE — is
      true whether or not either address is known, and a freshly installed
      instance is exactly where the model is most likely to assume "my
      calendar" and "the operator's calendar" name one thing. Saying nothing
      precisely when the instance is least configured is backwards.
    * and because ``AgentSession.start`` emits the engine-context turn only
      when there is something to put in it, an empty note SILENTLY CHANGED THE
      SHAPE OF THE WIRE: the turn vanished and every message index after the
      history shifted. That is a behaviour difference between one machine and
      another, and it is what made
      ``test_conversation_history_passed`` pass on a configured box and fail on
      CI with ``assert 'user' == 'developer'``.

    The addresses ENRICH the sentence; they were never a precondition for it.
    """
    if tools is not None and not _has_workspace_principal_tools(tools):
        return ""
    assistant = ""
    # Which kind of account the assistant has follows `workspace_provider`.
    # Google's wording is the line every run on a Google instance has always
    # carried, byte for byte; Microsoft 365 names its own kind of account and
    # falls back to the assistant mailbox the Graph tools act as.
    account = "Google account"
    try:
        from robothor.settings import get_settings

        settings = get_settings()
        assistant = (settings.channels.ai_email or "").strip()
        if settings.workspace.workspace_provider == "microsoft365":
            account = "Microsoft 365 account"
            assistant = assistant or (settings.workspace.m365_assistant_mailbox or "").strip()
    except Exception:  # noqa: BLE001 - an unreadable setting is not a failed run
        logger.debug("assistant address unavailable for the principals note", exc_info=True)
    operator_name = ""
    operator_email = ""
    try:
        from robothor.owner_config import load_owner_config

        owner = load_owner_config()
        if owner is not None:
            operator_name = owner.full_name
            operator_email = owner.email or ""
    except Exception:  # noqa: BLE001 - a missing identity is not a failed run
        logger.debug("owner config unavailable for the principals note", exc_info=True)

    parts = []
    if assistant:
        parts.append(f"You are a separate principal with your own {account} ({assistant})")
    else:
        parts.append(f"You are a separate principal with your own {account}")
    who = " ".join(p for p in (operator_name, f"<{operator_email}>" if operator_email else "") if p)
    if who:
        parts.append(
            f"the operator is {who}. When the operator says 'my calendar', 'my email' or "
            "'my files' they mean theirs, not yours — work is only done for them when it "
            "landed in their account"
        )
    else:
        parts.append(
            "the operator's accounts are separate from yours — work is only done for them "
            "when it landed in their account"
        )
    return "; ".join(parts) + "."


def planner_tool_names(prepared: PreparedToolset) -> list[str]:
    """The tool list the PLANNER is shown.

    The planner used to receive every allowed name while the executing turn
    received the deferred subset, so it wrote plans naming tools that turn
    could not see. It gets the same set now, with the reachable ones marked:
    a plan step that needs ``gws_gmail_reply`` has to say how to reach it, or
    it is a plan for a different agent.
    """
    if not prepared.reachable_names:
        return list(prepared.tool_names)
    reachable = set(prepared.reachable_names)
    return [
        f"{name} (via tool_call)" if name in reachable else name for name in prepared.tool_names
    ]


def with_discovery_note(preamble: str, prepared: PreparedToolset) -> str:
    """The engine-context preamble, plus what the run has to be told.

    Two lines, either of which may be empty: who the two principals are, and —
    when the toolset is deferred — how to reach the rest of it.

    Its own turn (#547), never prepended to the operator's words: the run that
    did that had the main agent telling the operator, in every reply, that
    "your message carried a fake --- CURRENT USER --- header".
    """
    parts = [
        p for p in (preamble, principals_note(prepared.tool_names), prepared.discovery_note) if p
    ]
    return "\n\n".join(parts)


def publish_toolset(
    registry: Any,
    agent_config: Any,
    tool_names: list[str],
    advertised: Any = None,
    capability: Any = None,
    *,
    readonly: bool = False,
) -> tuple[Any, ...]:
    """Install this run's tool context vars; returns tokens for withdrawal.

    They have different purposes (plus, on a deferred run
    given ``advertised``, the schema names the model was shown, which
    ``tool_search`` uses to say which hits are already directly callable):

    * the DEFERRED allow-set is what ``tool_call`` checks — it is a security
      boundary. It holds the grant only when the toolset is deferred, and is
      set to ``None`` on a run that is not: a sub-agent runs inline in its
      parent's task, and leaving the parent's set in place would hand the
      child's ``tool_call`` (and its refusals' unlocks) the parent's reach;
    * the agent's TOOLSET, set on every run, lets ``tool_search`` describe the
      executable tools. It does not grant execution;
    * the skill visibility grant uses the full configured tool names, including
      in plan mode. Reading a procedure never adds its tools to the executable
      set;
    * the run's capability tier (``capability``, the run's ``TierDecision``,
      None outside a run), which dispatch copies onto ``ToolContext``.

    The promotion sink follows the allow-set: a fresh set on a deferred run,
    ``None`` on any other, so a child that is not deferred neither reads nor
    fills its parent's.

    A ``readonly`` (plan-mode) run is never published as deferred: it is shown
    its whole read-only set, so a search there answers from that set and
    promotes nothing, rather than from an allow-set full of writes.
    """
    from robothor.engine.capability_tier import set_run_tier
    from robothor.engine.skills import set_agent_skills, set_skill_visibility_tools
    from robothor.engine.tools.dispatch import (
        set_advertised_toolset,
        set_agent_toolset,
        set_deferred_allowed,
        set_promotion_sink,
    )

    tier = capability.tier if capability is not None else ""
    tier_kw = {"tier": tier} if tier else {}
    deferred = not readonly and registry.should_defer(agent_config, **tier_kw)
    skill_grant = frozenset(registry.get_tool_names(agent_config) if readonly else tool_names)
    defer_token = set_deferred_allowed(
        registry.deferred_whitelist(agent_config, **tier_kw) if deferred else None
    )
    advertised_token = (
        set_advertised_toolset(frozenset(advertised))
        if deferred and advertised is not None
        else None
    )
    promoted_token = set_promotion_sink(set() if deferred else None)
    return (
        defer_token,
        set_agent_toolset(frozenset(tool_names)),
        advertised_token,
        set_run_tier(tier),
        promoted_token,
        # The agent's manifest `skills:` list, for the skill tools (None: all).
        set_agent_skills(getattr(agent_config, "skills", None)),
        set_skill_visibility_tools(skill_grant),
    )


def withdraw_toolset(tokens: tuple[Any, ...]) -> None:
    """Undo :func:`publish_toolset`. Safe to call with anything it returned."""
    from robothor.engine.capability_tier import clear_run_tier
    from robothor.engine.skills import clear_agent_skills, clear_skill_visibility_tools
    from robothor.engine.tools.dispatch import (
        clear_advertised_toolset,
        clear_agent_toolset,
        clear_deferred_allowed,
        clear_promotion_sink,
    )

    (
        defer_token,
        toolset_token,
        advertised_token,
        tier_token,
        promoted_token,
        skills_token,
        skill_grant_token,
    ) = tokens
    clear_skill_visibility_tools(skill_grant_token)
    clear_agent_skills(skills_token)
    clear_promotion_sink(promoted_token)
    if advertised_token is not None:
        clear_advertised_toolset(advertised_token)
    if defer_token is not None:
        clear_deferred_allowed(defer_token)
    clear_agent_toolset(toolset_token)
    clear_run_tier(tier_token)


def with_promoted(
    registry: Any,
    agent_config: Any,
    schemas: list[dict[str, Any]],
    promoted: Any,
) -> list[dict[str, Any]]:
    """``schemas`` plus the real schema of every promoted tool it lacks.

    ``tool_search`` marks its top hits; this is where they reach the wire, and
    the allow-set is checked HERE as well as there — the same published set
    both times — so a name marked by anything is advertised only if this run
    may run it. An empty list stays
    empty: it is the loop's signal for a text-only turn.
    """
    from robothor.engine.tools.constants import TOOLSEARCH_TOOLS
    from robothor.engine.tools.registry import wire_schema

    present = {str(s.get("function", {}).get("name", "")) for s in schemas}
    wanted = set(promoted) - present - TOOLSEARCH_TOOLS
    if not schemas or not wanted:
        return schemas
    from robothor.engine.tools.dispatch import get_deferred_allowed

    # The allow-set this run PUBLISHED, the one the search promoted from: it
    # can be wider than the manifest's own (a tier may grant an opt-in tool),
    # and two different sets here is a tool announced and then never shown.
    published = get_deferred_allowed()
    allowed = published if published is not None else registry.deferred_whitelist(agent_config)
    added = []
    for name in sorted(wanted & allowed):
        schema = registry.get_schema(name)
        if schema:
            added.append(wire_schema(schema))
    return [*schemas, *added] if added else schemas


def promote_into(
    registry: Any,
    agent_config: Any,
    schemas: list[dict[str, Any]],
    allowed: frozenset[str],
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """The loop's schemas and admission set, with this run's promoted tools.

    Both move together: a schema the model is shown is a tool admission must
    let it call directly.
    """
    from robothor.engine.tools.dispatch import get_promoted_tools

    grown = with_promoted(registry, agent_config, schemas, get_promoted_tools())
    if grown is schemas:
        return schemas, allowed
    return grown, allowed | {str(s.get("function", {}).get("name", "")) for s in grown}


async def prepare_toolset(
    registry: Any,
    agent_config: Any,
    *,
    agent_id: str,
    system_prompt: str,
    readonly_mode: bool,
    deep_plan: bool,
    tenant_id: str | None = None,
    actor_id: str | None = None,
    trigger_type: Any = None,
    capability: Any = None,
    accessible_tenant_ids: tuple[str, ...] | None = None,
) -> PreparedToolset:
    """Load this agent's adapters, then pick and wrap its toolset.

    ``tenant_id``/``actor_id`` answer exactly one question — is this run under
    a live autonomy grant? — and it is answered HERE, once, instead of at each
    of the two places that spend tokens on the answer. Both used to spend them
    unconditionally, on every instance, enrolled or not.

    ``capability`` is the run's ``TierDecision`` (None outside a run). Its
    tier picks the toolset; a widening tier also reports which opt-in tools
    it added.

    ``accessible_tenant_ids`` is the run's reach. Only a run that reaches a
    tenant other than its own is offered the remote tools (``org_tools``,
    ``org_tool_read``, ``org_tool_write``) up front; any other run pays
    nothing for them and still finds them through tool search. No lookup:
    the reach was resolved when the run was attributed.

    ``trigger_type`` with ``actor_id``: a signed-in person's dashboard turn is
    offered the tools that draw beside the chat up front (``_view_eager``).
    """
    await _load_adapters(registry, agent_config, agent_id)

    if not readonly_mode:
        autonomy = await _autonomy_active(tenant_id, actor_id, agent_id)
        # Passed only when there is one, so a caller with no run makes the
        # same registry calls it always made (any registry, not just ours).
        tier = capability.tier if capability is not None else ""
        tier_kw = {"tier": tier} if tier else {}
        if _defers(registry, agent_config, **tier_kw):
            # Only a deferred run asks, and only it pays the (cached, off-loop)
            # lookup: the tools this agent used lately join its core.
            from robothor.engine import recent_tools

            recent = await recent_tools.recent_tool_names(agent_id, tenant_id or DEFAULT_TENANT)
            # Passed only when non-empty, as `tier` is: a registry without the
            # keyword is called exactly as before.
            eager = _remote_eager(tenant_id, accessible_tenant_ids) | _view_eager(
                trigger_type, actor_id
            )
            eager_kw = {"eager": eager} if eager else {}
            schemas = registry.build_for_agent(
                agent_config, autonomy=autonomy, recent=recent, **tier_kw, **eager_kw
            )
        else:
            schemas = registry.build_for_agent(agent_config, autonomy=autonomy, **tier_kw)
        names = registry.get_tool_names(agent_config, **tier_kw)
        unlocked: tuple[str, ...] = ()
        if capability is not None and capability.widens:
            baseline = set(registry.get_tool_names(agent_config))
            unlocked = tuple(n for n in names if n not in baseline)
        advertised = {str(schema.get("function", {}).get("name", "")) for schema in schemas}
        reachable = tuple(n for n in names if n not in advertised)
        return PreparedToolset(
            tool_schemas=schemas,
            tool_names=names,
            system_prompt=system_prompt,
            reachable_names=reachable,
            discovery_note=deferred_toolset_note(len(schemas), len(reachable)),
            autonomy_active=autonomy,
            tier_unlocked=unlocked,
        )

    from robothor.engine.prompts import (
        DEEP_PLAN_PREAMBLE,
        DEEP_PLAN_SUFFIX,
        PLAN_MODE_PREAMBLE,
        PLAN_MODE_SUFFIX,
    )

    tool_schemas = registry.build_readonly_for_agent(agent_config)
    tool_names = registry.get_readonly_tool_names(agent_config)

    if deep_plan:
        mode_context = f"{DEEP_PLAN_PREAMBLE.strip()}\n\n{DEEP_PLAN_SUFFIX.strip()}"
    else:
        # Name the tools the agent actually has: a plan written against tools
        # it cannot call is a plan that fails at execution time.
        tool_list = ", ".join(f"`{t}`" for t in sorted(tool_names)) if tool_names else "(none)"
        preamble = PLAN_MODE_PREAMBLE.replace("{tool_names_placeholder}", tool_list)
        mode_context = f"{preamble.strip()}\n\n{PLAN_MODE_SUFFIX.strip()}"

    return PreparedToolset(
        tool_schemas=tool_schemas,
        tool_names=tool_names,
        system_prompt=system_prompt,
        mode_context=mode_context,
    )


def _remote_eager(
    tenant_id: str | None, accessible_tenant_ids: tuple[str, ...] | None
) -> frozenset[str]:
    """The remote tools for a run that reaches another tenant, else none."""
    from robothor.engine.tools.constants import ORG_REMOTE_TOOL_NAMES

    own = tenant_id or DEFAULT_TENANT
    if any(t and t != own for t in accessible_tenant_ids or ()):
        return ORG_REMOTE_TOOL_NAMES
    return frozenset()


def _view_eager(trigger_type: Any, actor_id: str | None) -> frozenset[str]:
    """The tools that draw beside the chat, for a turn that has a screen to draw on.

    The dashboard's prompt tells the model to show rather than list, so the
    tools it names must be there to call: behind ``tool_search`` a model spends
    its turn failing to reach them. ``view_save`` is one of them: without it a
    model asked to save renames the view and says it is saved. Only a signed-in person's dashboard turn
    qualifies; a schedule has nobody, and other channels have no canvas.
    """
    from robothor.engine.models import TriggerType
    from robothor.rooms.keys import canonical_uuid

    if trigger_type != TriggerType.WEBCHAT or canonical_uuid(actor_id) is None:
        return frozenset()
    return frozenset({"view_show", "view_update", "view_save"})


def _defers(registry: Any, agent_config: Any, **tier_kw: str) -> bool:
    """Does this registry defer this agent? ``False`` for a registry that cannot say."""
    should_defer = getattr(registry, "should_defer", None)
    return bool(should_defer(agent_config, **tier_kw)) if callable(should_defer) else False


#: How long a run will wait to find out how wordy its own prompt should be.
#:
#: The lookup already bounds itself — one connection, one statement timeout —
#: so reaching this means something the database-side bounds do not cover: a
#: thread-pool with no free worker, a DNS stall, a connect that hangs past
#: ``connect_timeout``. One second is far longer than the answer ever takes
#: and far shorter than anyone would notice.
_AUTONOMY_LOOKUP_TIMEOUT_S = 1.0


async def _autonomy_active(tenant_id: str | None, actor_id: str | None, agent_id: str) -> bool:
    """Off-thread, time-boxed, best-effort, and never a reason a run fails.

    ``except Exception`` catches errors, not latency, and that is the gap this
    closes: the lookup used to make three separate connections, each bounded
    only by ``connect_timeout=5``, so a hanging Postgres could spend fifteen
    seconds of an agent run on a prompt hint and the swallow below would never
    fire. Now the wait is bounded here as well as inside.

    ``asyncio.to_thread`` is not cancellable, so a timeout abandons the thread
    rather than stopping it: the thread finishes into a future nobody reads
    and its connection closes on its own. What matters is that the RUN stops
    waiting. Leaking a worker for the rest of a stalled connect is the cheaper
    of the two failures by a wide margin.

    Plan mode never reaches here: a read-only run cannot submit a form, so
    the autonomy wording would be tokens spent describing an action the run
    is forbidden from taking.
    """
    import asyncio

    try:
        from robothor.autonomy.availability import autonomy_active

        return await asyncio.wait_for(
            asyncio.to_thread(autonomy_active, tenant_id, actor_id, agent_id),
            timeout=_AUTONOMY_LOOKUP_TIMEOUT_S,
        )
    except TimeoutError:
        # Not a warning: `availability` warns for the cases it can see, and a
        # slow database is already this box's loudest problem.
        logger.info(
            "Autonomy availability timed out after %.1fs; this run assumes no grant",
            _AUTONOMY_LOOKUP_TIMEOUT_S,
        )
        return False
    except Exception as e:  # noqa: BLE001 - a prompt hint must not fail a run
        logger.warning("Autonomy availability skipped: %s", _sanitize(e))
        return False


async def _load_adapters(registry: Any, agent_config: Any, agent_id: str) -> None:
    """Best-effort. A dead MCP server costs its own tools and nothing else."""
    try:
        from robothor.engine.adapters import get_adapters_for_agent
        from robothor.engine.mcp_client import configure_mcp_servers, register_adapter

        if agent_config.mcp_servers:
            configure_mcp_servers(agent_config.mcp_servers)

        # Through load_adapters on every run, never the watcher's list: its
        # per-file cache makes this a stat per file, and it still re-checks
        # each file's identity and ${VAR} values.
        adapters = get_adapters_for_agent(agent_id)
        for adapter in adapters:
            register_adapter(adapter)
        if adapters:
            await registry.register_adapter_tools(adapters)
    except Exception as e:  # noqa: BLE001
        logger.warning("Adapter loading failed (non-fatal): %s", _sanitize(e))
