"""The decomposition ratchet caps FILES, so the god-objects moved sideways.

`test_module_size_ratchet.py` has bounded module line counts for a while, and
it worked in the sense it was written for: no module regrew. But a file cap
rewards moving a cohesive cluster into a new module, and it says nothing about
the function that was the actual problem. Four extraction phases later, the two
functions the module ratchet's own docstring blames are still the two largest in
the engine, and `runner.py::execute` had GROWN.

Nothing in the repo bounds a function. `pyproject.toml` selects no complexity
rule — no C901, no PLR0915 — and `tools/schemas.py` is not in the module ratchet
at all, which is how it came to hold a single 3,520-line function: larger than
all of runner.py.

So this is the missing half, in the same shape as its sibling: existing
offenders are pinned at their current size and can only shrink, and anything
NEW over the threshold fails. It ratchets down as the decomposition work lands
rather than merely forbidding regrowth.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ENGINE = Path(__file__).resolve().parents[1]

#: A function longer than this is a decomposition problem, not a style one.
MAX_NEW_FUNCTION_LINES = 200

#: Re-measured against the merged tree on 2026-09-13: four entries carried
#: 1-3 lines of inherited slack and were tightened to actual. The file's rule
#: is "pinned at their current size"; headroom nobody earned is where the
#: next function regrows.
#: Every function already over the line, pinned at its measured size
#: (2026-08-27). These may SHRINK — the test fails if one grows, and fails if
#: an entry is more than 10% larger than reality, so shrinking forces the cap
#: down with it. Delete an entry when its function drops under the threshold.
KNOWN_LARGE: dict[str, int] = {
    # 3520 -> 3454: the four human-in-the-loop schemas (ask_user plus the three
    # workflow-approval tools) left as one cluster, `_HUMAN_IN_THE_LOOP_SCHEMAS`.
    # ask_user's own schema is in that constant, so the new tool cost this
    # function nothing and paid down 66 lines on the way in.
    # 3453 -> 3417: `exec`'s schema left for the module-level `_CODE_SCHEMAS`
    # cluster, taking `execute_code` with it. The new tool cost this function
    # nothing and paid down 36 lines on the way in, the same trade
    # `_ATTACHMENT_SCHEMAS` made.
    # 3417 -> 3248: the six skill schemas left for `_SKILL_SCHEMAS`. Two of
    # them gained a `shadow_bundled` argument (writing a skill over a name the
    # platform ships is now asked for explicitly), and the cluster it travelled
    # out with paid 17 lines back 169 times over.
    # 3251 -> 3220: the two team-scratchpad schemas left for `_TEAM_SCRATCHPAD_SCHEMAS`.
    # 3220 -> 3208: `mcp_list_tools`'s parameters left for
    # `_mcp_list_tools_properties`, which is what paid for its flag-gated
    # `refresh` argument.
    # 3208 -> 3153: the Contact 360 pair (`get_contact_360`, which gained a
    # `companyId` mode, and `list_contact_messages`) left for
    # `_contact_360_schemas`, and the five company-structure tools were added
    # as `_affiliation_schemas`. They cost this function two lines and paid
    # down 57.
    # 3153 -> 3101: retired legacy messaging and team tool schemas removed.
    "tools/schemas.py::get_engine_schemas": 3101,
    # -29: every subsystem router mount extracted to _mount_subsystem_routers,
    # which is what made room for the /api/admin registration rather than
    # raising this number for it.
    # 1448 -> 1431: the engine-wide auth middleware moved out to
    # _install_engine_auth, which is what paid for threading the live scheduler
    # onto the signature (POST /api/admin/scheduler/reconcile has to act on
    # THIS process's job registry) instead of raising this number for it.
    # 1431 -> 1386: the /costs body moved to _cost_breakdown, which is what
    # paid for reporting an unreadable benchmark break-out as null rather than
    # as zero spend — a different claim about the fleet, and one this endpoint
    # was the last place to get wrong.
    # 1386 -> 1350: re-measured after the catch-up fold (flag paths removed).
    # 1350 -> 1316: re-measured after the catch-up fold (flag paths removed).
    "health.py::create_health_app": 1316,
    # 990 -> 989: the post-stall autoDream spawn moved to
    # run_lifecycle.spawn_post_stall_autodream ("recovery helper spawns" is
    # that module's own contract), which is what paid for classifying a
    # workflow-budget kill and letting it propagate.
    # 986 -> 970: spawn inheritance, tier stamping, person linkage and tenant
    # access moved to run_attribution.attribute_run. 970 -> 964: the switch
    # that gated the answer-first exit went, and both exits share its arguments.
    # 964 -> 963: re-measured after the catch-up fold (flag paths removed).
    # -13: session seating moved to run_identity.seat_session
    # 963 -> 957: re-measured with the credential-intake refold.
    # 957 -> 956: observe_request is imported at module scope.
    "runner.py::execute": 956,
    # 775 -> 773 with the step-efficiency work: the guard's note drain, the
    # pace-note call site and the refusal branch cost less than the inlined
    # deadline and check-in blocks returned when they left for run_pacing.py.
    # The cap follows the function down; leaving it at 775 would bank two lines
    # this method did not earn.
    # 773 -> 529: the whole tool-call block (admit, execute, record) left for
    # tool_turn.py. That extraction is what paid for parallel execution and
    # the tool proxy rather than growing the largest loop in the engine by
    # another 120 lines.
    # 529 -> 519: the budget ladder (wrap-up rung, hard stop, bounded model
    # call) went in and three blocks came out — replanning to run_replan.py,
    # the error-feedback injection to error_actions.py beside the recovery
    # that suppresses it, and the checkpoint save to checkpoint.py beside the
    # loader that reads it. The cap follows the function DOWN rather than
    # banking the difference, which is the point of a ratchet.
    # 508 -> 478: re-measured after the catch-up fold (flag paths removed).
    # 478 -> 474: the spawn-context setup left for spawn_context.install_spawn_context.
    "runner.py::_run_loop": 474,
    # 473 -> 346. The Gmail and Calendar branches left for functions of their
    # own (_gmail_search/_gmail_get, _calendar_list/_calendar_create/
    # _calendar_delete) when each of them grew a real body: decoding a MIME
    # tree, and answering "whose calendar is this". What is left here is the
    # dispatch chain plus the chat branches. The do-not-contact call sites
    # went with the branches that make outbound mail; the guard itself was
    # always in _dnc_refusal.
    # 350 -> 285: the inline gws argv for threads.get / messages.send /
    # messages.modify moved behind the workspace provider seam
    # (robothor/workspace/google/adapter.py); the guards stayed here.
    # 285 -> 281: re-measured after the catch-up fold (flag paths removed).
    "tools/handlers/gws.py::_handle_gws_tool": 281,
    # -14: fleet capacity init extracted to _init_fleet_capacity;
    # -26: structlog wiring extracted to _configure_structured_logging, which
    # is what made room for the startup provider-secrets load rather than
    # raising this number for it.
    # 371 -> 365: the Slack start block and the channel-registry warm-up both
    # moved into _start_channels, which is what made room for the warm-up
    # rather than raising this number for it.
    # 364 -> 354: the shutdown announcement left for _announce_shutdown, which
    # is what paid for owning SIGTERM in here (the handler install and the
    # stop-signal task) rather than raising this number for it.
    # 354 -> 348: the concurrent middle of startup (recovery, coding jobs,
    # the manifest scan and the webchat session read) left for
    # _recover_scan_and_restore, which is what paid for the startup clock and
    # the dependency-graph comment rather than raising this number for them.
    # 371 -> 331: the channel-bus main hooks and the startup announcement left for helpers.
    # 331 -> 326: the MCP pre-warm left for `_spawn_mcp_prewarm`.
    # 326 -> 324: the config log lines left for `_announce_config`, which paid
    # for main's lockfile claim.
    # 324 -> 288: retired legacy messaging and team startup init removed.
    "daemon.py::main": 288,
    # 384 -> 338: the post-reply persist-and-map closure left for
    # telegram_delivery.persist_and_map. 338 -> 314: the ten-second tool-status
    # edits went with the only streaming path; telegram_progress.deliver_reply
    # delivers the reply.
    # -13: the sender lookup is telegram_turn.run_sender
    # 314 -> 304: re-measured with the credential-intake refold.
    # 304 -> 302: re-measured with the credential-intake refold.
    "telegram.py::_run_interactive": 302,
    # 343 -> 325: the benchmark break-out moved to _benchmark_spend, which is
    # what paid for un-scoping it from the production tenant (the graded
    # children now run as benchmark-sandbox) rather than raising this number.
    # 325 -> 326: +1 for reporting an unreadable break-out as None rather than
    # as zero spend, which is a different claim about the fleet.
    "analytics.py::get_agent_stats": 326,
    # 286 -> 261: re-measured after the catch-up fold (flag paths removed).
    # 261 -> 246: its SSE body left for chat_sse.py, which paid for the room
    # busy check and turn lock.
    # Both plan execution modes share the same save and retirement path.
    "chat.py::plan_approve": 233,
    # -7: rate-limit wait and the malformed-tool-call verdict extracted;
    # +4: review-requested comments on the malformed-tool-call branch (why the
    # re-roll spends `attempt`, and what skipping `_handle_model_error` costs)
    # 267 -> 242: the per-model admission decision (spent credential, open
    # breaker, retired pool) went to _skip_model_reason and the per-call
    # timeout selection to _per_call_timeout. That is what paid for the
    # workflow-deadline clamp inside the attempt loop rather than raising
    # this number for it.
    # 242 -> 240: _skip_model_reason now returns the pool it looked up, so the
    # call site stopped needing its own _key_pool line — which is also what
    # restored the lazy lookup for models the walk skips.
    # 236 -> 237: the cancelled-attempt branch, paid for by extracting the
    # auth-failure verdict to _advance_without_blaming_the_model.
    # 240 -> 236: four more verdicts left the walk — _rotate_credential,
    # _retry_delay, _blame_model and _warn_if_chain_outgrows_its_budget — which
    # is what paid for the reasoning-only re-ask, the per-attempt telemetry and
    # the shared per-model time allowance (DIAG 2026-09-13 §4.1/§4.4, review I6)
    # rather than raising this number for any of them.
    # 237 -> 232: re-measured after the catch-up fold (flag paths removed).
    "llm_client.py::_call_llm": 232,
    # 268 -> 267 on main, kept: this branch does not touch that function.
    # 267 -> 263: re-measured after the catch-up fold (flag paths removed).
    "config.py::manifest_to_agent_config": 263,
    # scheduler.py::start is gone from this list: 266 -> 116. The three
    # hand-written registration blocks (heartbeat, worker, cron) became one
    # loop over schedule_reconcile.agent_job_specs, which is also what
    # reconcile consumes — the whole point of the extraction being that the
    # engine derives its wanted job set ONCE.
    # 261 -> 247: the per-delta tool_use event emission moved to
    # _emit_tool_call_events, which more than paid for accumulating the
    # streamed reasoning_details litellm's stream_chunk_builder drops and for
    # threading the rejected history into the replay digest.
    # 247 -> 245: its own per-call timeout selection now shares
    # _per_call_timeout with _call_llm, which more than paid for the same
    # workflow-deadline clamp landing on this chain walk too.
    # 230 -> 229: the in-place stream retry's announce, watchdog touch and
    # pause are one helper, _before_stream_retry.
    # 236 -> 230: the credential rotation and the auth-failure verdict are now
    # the same two helpers _call_llm uses, which is what paid for the streaming
    # emptiness guard (one provider call, one row).
    # 245 -> 236: the streaming path's own admission checks (open breaker,
    # retired pool) moved to _streaming_skip_reason, which is what paid for it
    # recording its attempts — so `duration_ms` means the provider attempt on
    # BOTH paths instead of one thing streamed and another not (review I5).
    # 235 -> 229: the in-place stream retry's announce and pause left for a
    # helper. 229 -> 227: that helper is the streaming slice's own module-level one.
    "llm_client.py::_call_llm_streaming": 227,
    "tools/handlers/experiment.py::_experiment_commit": 256,
    "telegram.py::_handle_goal_command": 242,
    "managed_agents/runner.py::run_on_managed_agents": 241,
    # 224 -> 218: re-measured after the catch-up fold (flag paths removed).
    "runner.py::execute_deep": 218,
    # workflow.py::execute is gone from this list: 208 -> 179. The finalization
    # cluster (completion stamp, terminal status, the failed->timeout
    # reclassification) became _finalize_status, which is what paid for the
    # workflow-deadline scope and the orphan-step close-out rather than raising
    # this number for them.
}


def _measure() -> dict[str, int]:
    out: dict[str, int] = {}
    for py in sorted(_ENGINE.rglob("*.py")):
        if "/tests/" in str(py):
            continue
        try:
            tree = ast.parse(py.read_text())
        except (OSError, SyntaxError):
            continue
        rel = py.relative_to(_ENGINE)
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and getattr(
                n, "end_lineno", None
            ):
                out[f"{rel}::{n.name}"] = n.end_lineno - n.lineno
    return out


def test_no_new_oversized_function():
    """A function over the threshold must be decomposed, not merely moved."""
    measured = _measure()
    new = {k: v for k, v in measured.items() if v > MAX_NEW_FUNCTION_LINES and k not in KNOWN_LARGE}
    assert not new, (
        f"new function(s) over {MAX_NEW_FUNCTION_LINES} lines: {new}. Extract a "
        "cohesive step instead — moving it to another module satisfies the file "
        "ratchet and changes nothing about the function."
    )


def test_known_large_functions_do_not_grow():
    """The ones already over the line may only shrink."""
    measured = _measure()
    grew = {k: (cap, measured[k]) for k, cap in KNOWN_LARGE.items() if measured.get(k, 0) > cap}
    assert not grew, f"function(s) grew past their pinned size (cap, actual): {grew}"


def test_the_pins_track_reality():
    """A stale pin is a cap that stopped meaning anything. Shrinking a function
    must drag its cap down, or the ratchet quietly loosens."""
    measured = _measure()
    loose = {
        k: (cap, measured[k])
        for k, cap in KNOWN_LARGE.items()
        if k in measured and cap > measured[k] * 1.10
    }
    assert not loose, f"pin(s) more than 10% above actual — tighten them (cap, actual): {loose}"


def test_resolved_entries_are_removed():
    """An entry whose function is gone, or now under the threshold, is noise."""
    measured = _measure()
    stale = [k for k in KNOWN_LARGE if k not in measured or measured[k] <= MAX_NEW_FUNCTION_LINES]
    assert not stale, f"remove from KNOWN_LARGE — no longer oversized: {stale}"
