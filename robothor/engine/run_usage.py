"""Current-run token provenance for client spans and completed-run telemetry.

Run aggregates remain numeric lower bounds for budgeting. Exact GenAI usage
attributes and cache ratios require complete successful-call observations.
Failed retry attempts have their own rows and never enter that denominator.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from robothor.engine.models import StepType

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun, RunStep


def _successful_calls(run: AgentRun) -> list[RunStep]:
    return [
        step for step in run.steps if step.step_type == StepType.LLM_CALL and not step.error_message
    ]


def _observed_count(step: RunStep, field: str) -> int | None:
    count = getattr(step, field)
    if type(count) is not int or count < 0:
        return None
    if field == "input_tokens" and step.input_tokens_estimated is not False:
        return None
    return count


def successful_call_coverage(run: AgentRun, field: str) -> tuple[int, int]:
    """Count observed successful calls, preserving reported zero."""
    calls = _successful_calls(run)
    return sum(_observed_count(step, field) is not None for step in calls), len(calls)


def run_token_telemetry(run: AgentRun) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build matching span attributes and event metrics from live run steps."""
    from robothor.engine.telemetry import cache_hit_ratio, gen_ai_attributes

    calls = _successful_calls(run)
    attrs = gen_ai_attributes(model=run.model_used or "")
    usage: dict[str, Any] = {"cache_creation_tokens": run.cache_creation_tokens}

    # Older aggregate-only callers have no steps to classify. Preserve their
    # existing totals while labeling this compatibility path explicitly. The
    # normal engine path records a step for every successful provider call.
    if not calls and not any(step.step_type == StepType.LLM_CALL for step in run.steps):
        attrs.update(
            gen_ai_attributes(
                model=run.model_used or "",
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cache_read_tokens=run.cache_read_tokens,
                cache_creation_tokens=run.cache_creation_tokens,
            )
        )
        ratio = cache_hit_ratio(run.cache_read_tokens, run.input_tokens)
        attrs["run.usage_source"] = "aggregate_only"
        usage.update(
            input_tokens=run.input_tokens,
            input_tokens_observed=None,
            output_tokens=run.output_tokens,
            output_tokens_observed=None,
            cache_read_tokens=run.cache_read_tokens,
            cache_read_tokens_observed=None,
            cache_hit_ratio=ratio,
            usage_source="aggregate_only",
        )
        for label in ("prompt_usage", "completion_usage", "cache_read"):
            usage[label + "_observed_calls"] = attrs["run." + label + "_observed_calls"] = 0
            usage[label + "_missing_calls"] = attrs["run." + label + "_missing_calls"] = 0
        usage["prompt_usage_estimated_calls"] = attrs["run.prompt_usage_estimated_calls"] = 0
        attrs["gen_ai.usage.cache_hit_ratio"] = ratio
        attrs["gen_ai.usage.cache_read_input_tokens"] = run.cache_read_tokens
        return attrs, usage

    # Supplying creation alone to gen_ai_attributes also computes a hit
    # ratio. Emit the counter independently until coverage is established.
    if run.cache_creation_tokens:
        attrs["gen_ai.usage.cache_creation_input_tokens"] = int(run.cache_creation_tokens)
    usage["usage_source"] = attrs["run.usage_source"] = "successful_steps"
    for field, label, attribute in (
        ("input_tokens", "prompt_usage", "input_tokens"),
        ("output_tokens", "completion_usage", "output_tokens"),
        ("cache_read_tokens", "cache_read", "cache_read_input_tokens"),
    ):
        observed, total = successful_call_coverage(run, field)
        estimated = (
            sum(
                type(step.input_tokens) is int
                and step.input_tokens >= 0
                and step.input_tokens_estimated is True
                for step in calls
            )
            if field == "input_tokens"
            else 0
        )
        missing = total - observed - estimated
        measured = sum(_observed_count(step, field) or 0 for step in calls)
        value = getattr(run, field)
        usage[field] = value  # Includes estimates used for budgeting.
        usage[field + "_observed"] = measured
        usage[label + "_observed_calls"] = attrs["run." + label + "_observed_calls"] = observed
        usage[label + "_missing_calls"] = attrs["run." + label + "_missing_calls"] = missing
        if field == "input_tokens":
            usage[label + "_estimated_calls"] = attrs["run." + label + "_estimated_calls"] = (
                estimated
            )
        if total and observed == total:
            attrs["gen_ai.usage." + attribute] = measured

    if (
        calls
        and usage["input_tokens_observed"] > 0
        and usage["prompt_usage_observed_calls"] == len(calls)
        and usage["cache_read_observed_calls"] == len(calls)
        and usage["prompt_usage_estimated_calls"] == 0
        and all(
            type(step.input_tokens) is int
            and type(step.cache_read_tokens) is int
            and 0 <= step.cache_read_tokens <= step.input_tokens
            for step in calls
        )
    ):
        ratio = cache_hit_ratio(usage["cache_read_tokens_observed"], usage["input_tokens_observed"])
        usage["cache_hit_ratio"] = attrs["gen_ai.usage.cache_hit_ratio"] = ratio
    else:
        usage["cache_hit_ratio"] = None
    return attrs, usage


def client_call_attributes(response: Any, fallback_model: str) -> dict[str, Any]:
    """Client-span fields from one provider response, never inferred zeros."""
    from robothor.engine.llm_attempts import describe_completion
    from robothor.engine.telemetry import cache_hit_ratio, gen_ai_attributes

    measured = describe_completion(response)
    attrs = gen_ai_attributes(
        model=getattr(response, "model", None) or fallback_model,
        finish_reason=measured.finish_reason or "",
    )
    if measured.estimated:
        attrs["llm.prompt_tokens_estimated"] = True
    elif measured.input_tokens is not None:
        attrs["gen_ai.usage.input_tokens"] = measured.input_tokens
    if measured.output_tokens is not None:
        attrs["gen_ai.usage.output_tokens"] = measured.output_tokens
    if measured.cached_tokens is not None:
        attrs["gen_ai.usage.cache_read_input_tokens"] = measured.cached_tokens
        if (
            not measured.estimated
            and measured.input_tokens is not None
            and measured.input_tokens > 0
            and measured.cached_tokens <= measured.input_tokens
        ):
            attrs["gen_ai.usage.cache_hit_ratio"] = cache_hit_ratio(
                measured.cached_tokens, measured.input_tokens
            )
    return attrs
