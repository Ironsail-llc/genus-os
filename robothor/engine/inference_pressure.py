"""Accept coarse resource advice only from a verified local inference route."""

from __future__ import annotations

from typing import Any

from robothor.engine.endpoints import (
    EndpointProtocol,
    InferenceProfile,
    Locality,
    inference_profile,
    resolve_endpoint,
)


def served_pressure(model: str, served_model: str | None, headers: Any) -> str | None:
    """Validate response provenance before retaining a coarse pressure category."""
    resolved = resolve_endpoint(model)
    if resolved is None or not isinstance(headers, dict):
        return None
    spec, _ = resolved
    if not (
        spec.protocol is EndpointProtocol.OPENAI
        and spec.locality is Locality.LOCAL
        and spec.base_url
        and spec.api_key_env
        and inference_profile() is InferenceProfile.LOCAL
    ):
        return None
    fields = {str(key).lower(): value for key, value in headers.items()}
    header_model = fields.get("x-inference-served-model")
    category = fields.get("x-inference-pressure")
    if not (
        isinstance(header_model, str)
        and header_model
        and header_model == served_model
        and isinstance(category, str)
        and category in ("unknown", "normal", "elevated", "high")
    ):
        return None
    return category
