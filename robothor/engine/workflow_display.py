"""Shared display copy for workflow details. Call outside the event loop."""

from __future__ import annotations

from typing import Any


def display_run_detail(run: dict[str, Any], *, related: Any = None) -> dict[str, Any]:
    """Clean all run payloads together. Never return withheld context or alter stored data."""
    from robothor.engine.guardrails import redact_secrets
    from robothor.secrets.redaction import redact_checkpoint_data

    run_fields = ("context", "trigger_detail", "error_message", "result")
    step_fields = ("tool_name", "tool_input", "tool_output", "output_text", "error_message")
    payload = {key: run[key] for key in run_fields if key in run}
    payload["steps"] = [
        {key: step[key] for key in step_fields if key in step} for step in run["steps"]
    ]
    safe = redact_secrets(redact_checkpoint_data(payload, related=related))
    steps = [
        {**original, **clean}
        for original, clean in zip(run["steps"], safe.pop("steps"), strict=True)
    ]
    if "context" in safe:
        from robothor.engine.workflow import _capped_json

        safe["context"] = _capped_json(safe["context"])
    return {**run, **safe, "steps": steps}
