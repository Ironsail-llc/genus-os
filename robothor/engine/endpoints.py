"""Declarative multi-protocol inference endpoint registry and 3-topology spillover.

Models on local servers, self-hosted cloud GPUs, or custom gateways (OpenAI
``/v1``, Anthropic ``/v1/messages``, native Ollama, Gemini, or any LiteLLM
provider such as AWS Bedrock or Google Vertex) are addressed as::

    endpoint/<endpoint_id>/<model_name>

where ``<endpoint_id>`` matches an :class:`EndpointSpec` declared via
``ROBOTHOR_INFERENCE_ENDPOINTS`` (inline JSON or path to a YAML/JSON file).
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import yaml

from robothor.settings.env import process_env_get

if TYPE_CHECKING:
    from collections.abc import Sequence

    from robothor.engine.model_registry import ModelLimits

logger = logging.getLogger(__name__)

ENDPOINT_PREFIX = "endpoint/"


class EndpointCredentialError(RuntimeError):
    """Raised when an ``endpoint/`` requires ``api_key_env`` with no available key."""


class Locality(StrEnum):
    """Where an inference endpoint runs relative to the engine host."""

    LOCAL = "local"
    SELF_HOSTED_CLOUD = "self_hosted_cloud"
    COMMERCIAL = "commercial"


class InferenceProfile(StrEnum):
    """Deployment inference topology."""

    CLOUD = "cloud"
    HYBRID = "hybrid"
    LOCAL = "local"


class EndpointProtocol(StrEnum):
    """Wire protocol spoken by a declared inference endpoint."""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    GEMINI = "gemini"
    LITELLM = "litellm"


class ReasoningDialect(StrEnum):
    """How a serving engine expects thinking/reasoning knobs on the wire."""

    OPENAI = "openai"
    QWEN_TEMPLATE = "qwen_template"
    OLLAMA = "ollama"
    ANTHROPIC = "anthropic"
    NONE = "none"


@dataclass(frozen=True)
class ServiceClassHeader:
    """How one gateway is told whether a person is waiting on a request."""

    header: str
    interactive: str = "interactive"
    background: str = "background"


@dataclass(frozen=True)
class EndpointSpec:
    """Declarative specification for one local, self-hosted, or commercial endpoint."""

    id: str
    base_url: str = ""
    protocol: EndpointProtocol = EndpointProtocol.OPENAI
    api_key_env: str = ""
    locality: Locality = Locality.LOCAL
    models: tuple[str, ...] = ()
    reasoning_dialect: ReasoningDialect = ReasoningDialect.OPENAI
    supports_developer_role: bool = True
    supports_images: bool = False
    max_input_tokens: int = 131_072
    max_output_tokens: int = 16_384
    default_output_tokens: int = 8_192
    ttft_hint_ms: int = 2000
    supports_thinking: bool = False
    input_cost_per_token: float = 0.0
    output_cost_per_token: float = 0.0
    #: Request defaults per upstream model id, per mode (``thinking`` /
    #: ``thinking_off``). See :func:`apply_endpoint_kwargs`.
    model_defaults: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: The header this endpoint reads for a request's service class; None sends
    #: nothing. See ``service_class.py``.
    service_class: ServiceClassHeader | None = None


#: The engine's own sampling temperature, used when neither the agent manifest
#: nor the endpoint's ``model_defaults`` sets one.
DEFAULT_TEMPERATURE = 0.3

#: ``model_defaults`` modes: a normal call, and the engine's reduced
#: (thinking-off) re-ask.
_DEFAULT_MODES = ("thinking", "thinking_off")
_NUMERIC_DEFAULTS = frozenset(
    {
        "temperature",
        "top_p",
        "top_k",
        "min_p",
        "presence_penalty",
        "frequency_penalty",
        "repetition_penalty",
    }
)
#: Not OpenAI parameters: sent in ``extra_body`` so they reach the wire body
#: of an OpenAI-compatible server as top-level fields.
_EXTRA_BODY_DEFAULTS = frozenset({"top_k", "min_p", "repetition_penalty", "chat_template_kwargs"})


_HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
_HEADER_VALUE = re.compile(r"[!-~]+")
#: Headers the request itself depends on, which a service class must not replace.
_RESERVED_HEADERS = frozenset(
    {
        "accept",
        "api-key",
        "authorization",
        "connection",
        "content-length",
        "content-type",
        "cookie",
        "host",
        "transfer-encoding",
        "x-api-key",
    }
)


_CACHE_LOCK = threading.RLock()
_CACHE_KEY: tuple[str, int] | None = None
_CACHE_VALUE: dict[str, EndpointSpec] = {}

_SPILLOVER_LOCK = threading.Lock()
_SPILLOVER_COUNTS: dict[str, int] = {}


def reset_inference_telemetry() -> None:
    """Clear in-process spillover telemetry counters (for tests)."""
    with _SPILLOVER_LOCK:
        _SPILLOVER_COUNTS.clear()


def _record_spillover_event(reason: str, target_locality: Locality) -> None:
    with _SPILLOVER_LOCK:
        _SPILLOVER_COUNTS[reason] = _SPILLOVER_COUNTS.get(reason, 0) + 1
    with contextlib.suppress(Exception):
        from robothor.engine.metrics import record_inference_spillover

        record_inference_spillover(reason, str(target_locality))


def inference_status_snapshot() -> dict[str, Any]:
    """Zero-secret summary of active inference topology, endpoints, and spillover state."""
    profile = inference_profile()
    explicit = _explicit_inference_profile()
    eps = get_endpoints()
    by_locality: dict[str, int] = {
        str(Locality.LOCAL): 0,
        str(Locality.SELF_HOSTED_CLOUD): 0,
        str(Locality.COMMERCIAL): 0,
    }
    by_protocol: dict[str, int] = {}
    for spec in eps.values():
        loc_key = str(spec.locality)
        by_locality[loc_key] = by_locality.get(loc_key, 0) + 1
        proto_key = str(spec.protocol)
        by_protocol[proto_key] = by_protocol.get(proto_key, 0) + 1

    with _SPILLOVER_LOCK:
        spillover_by_reason = dict(_SPILLOVER_COUNTS)

    thermal_latched = False
    critical_latched = False
    with contextlib.suppress(Exception):
        from robothor.llm.local_gate import gate

        local_gate = gate()
        thermal_latched = bool(getattr(local_gate, "_paced", False))
        critical_latched = bool(getattr(local_gate, "_critical_paced", False))

    with contextlib.suppress(Exception):
        from robothor.engine.metrics import set_inference_profile

        set_inference_profile(str(profile))

    return {
        "profile": str(profile),
        "explicit_profile": str(explicit) if explicit is not None else None,
        "spillover_enabled": spillover_enabled(),
        "endpoints_total": len(eps),
        "endpoints_by_locality": by_locality,
        "endpoints_by_protocol": by_protocol,
        "spillover_total": sum(spillover_by_reason.values()),
        "spillover_by_reason": spillover_by_reason,
        "thermal_latched": thermal_latched,
        "critical_latched": critical_latched,
    }


def reset_endpoints_cache() -> None:
    """Clear the parsed endpoint cache (for tests and config reloads)."""
    global _CACHE_KEY, _CACHE_VALUE  # noqa: PLW0603
    with _CACHE_LOCK:
        _CACHE_KEY = None
        _CACHE_VALUE = {}


def _raw_setting(env_name: str, field_name: str) -> str:
    """Read an endpoint/profile setting: process env first, then GenusSettings."""
    env_val = process_env_get(env_name, None)
    if env_val is not None:
        return env_val.strip()
    try:
        from robothor.settings import get_settings

        return str(getattr(get_settings().providers, field_name, "") or "").strip()
    except Exception:  # noqa: BLE001 - endpoints must never crash on settings load
        return ""


def _parse_non_negative_cost(raw: Any, ep_id: str, side: str) -> float:
    """Parse a per-token USD rate, clamping invalid or negative values to 0.0."""
    if raw is None or raw == "":
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Endpoint %s has invalid %s_cost_per_token=%r; using 0.0", ep_id, side, raw)
        return 0.0
    if not (value >= 0.0) or value == float("inf"):
        logger.warning(
            "Endpoint %s has negative/non-finite %s_cost_per_token=%r; using 0.0", ep_id, side, raw
        )
        return 0.0
    return value


def is_local_network_url(url: str) -> bool:
    """True for loopback (localhost/127.0.0.1/::1) and private/link-local LAN hosts."""
    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback or addr.is_private or addr.is_link_local
    except ValueError:
        return False


def local_profile_allows_url(url: str) -> bool:
    """True unless ``ROBOTHOR_INFERENCE_PROFILE=local`` and ``url`` leaves local/LAN network."""
    if inference_profile() is not InferenceProfile.LOCAL:
        return True
    if not url:
        return False
    return is_local_network_url(url)


def _parse_positive_int(raw: Any, default: int, ep_id: str, field: str) -> int:
    """Parse a positive integer field, warning and falling back to ``default`` on bad input."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        logger.warning("Endpoint %s has invalid %s=%r; using %d", ep_id, field, raw, default)
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning("Endpoint %s has invalid %s=%r; using %d", ep_id, field, raw, default)
        return default
    if value < 1:
        logger.warning("Endpoint %s has non-positive %s=%r; using %d", ep_id, field, raw, default)
        return default
    return value


def _parse_model_block(block: Any) -> dict[str, dict[str, Any]] | None:
    """One model's ``{thinking: {...}, thinking_off: {...}}``, or None when invalid."""
    if not isinstance(block, dict) or set(block) - set(_DEFAULT_MODES):
        return None
    parsed: dict[str, dict[str, Any]] = {}
    for mode, params in block.items():
        if not isinstance(params, dict):
            return None
        for key, value in params.items():
            if key == "chat_template_kwargs":
                if not isinstance(value, dict):
                    return None
            elif (
                key not in _NUMERIC_DEFAULTS
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
            ):
                return None
        parsed[str(mode)] = dict(params)
    return parsed


def _parse_model_defaults(raw: Any, ep_id: str) -> dict[str, dict[str, dict[str, Any]]]:
    """Parse ``model_defaults``; an invalid model block is warned about and ignored."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            "Endpoint %s has invalid model_defaults %r (expected a mapping of model id "
            "to settings); ignoring it",
            ep_id,
            raw,
        )
        return {}
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for model, block in raw.items():
        parsed = _parse_model_block(block)
        if parsed is None:
            logger.warning(
                "Endpoint %s has invalid model_defaults for model %r (modes: thinking, "
                "thinking_off; settings: %s, chat_template_kwargs); ignoring them",
                ep_id,
                model,
                ", ".join(sorted(_NUMERIC_DEFAULTS)),
            )
            continue
        out[str(model).strip()] = parsed
    return out


def _parse_service_class(raw: Any, ep_id: str) -> ServiceClassHeader | None:
    """Parse ``service_class``; an invalid one is warned about and ignored."""
    if raw is None:
        return None
    if isinstance(raw, dict) and not set(raw) - {"header", "interactive", "background"}:
        header = raw.get("header")
        values = [raw.get(name, name) for name in ("interactive", "background")]
        if (
            isinstance(header, str)
            and _HEADER_NAME.fullmatch(header)
            and header.lower() not in _RESERVED_HEADERS
            and all(isinstance(v, str) and _HEADER_VALUE.fullmatch(v) for v in values)
        ):
            return ServiceClassHeader(header, *values)
    logger.warning(
        "Endpoint %s has an invalid service_class (expected a header name, and "
        "optionally its interactive and background values); ignoring it",
        ep_id,
    )
    return None


def _infer_locality(
    protocol: EndpointProtocol,
    base_url: str,
    input_cost: float,
    output_cost: float,
) -> Locality:
    """Infer endpoint locality safely when omitted so cloud endpoints never become LOCAL."""
    if base_url and is_local_network_url(base_url):
        return Locality.LOCAL
    if not base_url and protocol in (
        EndpointProtocol.ANTHROPIC,
        EndpointProtocol.GEMINI,
        EndpointProtocol.LITELLM,
    ):
        return Locality.COMMERCIAL
    if input_cost > 0.0 or output_cost > 0.0:
        return Locality.COMMERCIAL
    return Locality.SELF_HOSTED_CLOUD


def _parse_spec(raw: dict[str, Any], fallback_id: str = "") -> EndpointSpec | None:
    ep_id = str(raw.get("id") or fallback_id).strip()
    if not ep_id:
        logger.warning("Skipping invalid inference endpoint spec (missing id)")
        return None
    try:
        protocol = EndpointProtocol(
            str(raw.get("protocol") or EndpointProtocol.OPENAI).strip().lower()
        )
    except ValueError:
        logger.warning(
            "Endpoint %s has invalid protocol %r; defaulting to openai", ep_id, raw.get("protocol")
        )
        protocol = EndpointProtocol.OPENAI
    base_url = str(raw.get("base_url") or "").strip().rstrip("/")
    if not base_url and protocol in (EndpointProtocol.OPENAI, EndpointProtocol.OLLAMA):
        logger.warning(
            "Skipping invalid inference endpoint spec %s (missing base_url for protocol=%s)",
            ep_id,
            protocol,
        )
        return None
    input_cost = _parse_non_negative_cost(raw.get("input_cost_per_token"), ep_id, "input")
    output_cost = _parse_non_negative_cost(raw.get("output_cost_per_token"), ep_id, "output")
    raw_locality = raw.get("locality")
    if raw_locality is None or str(raw_locality).strip() == "":
        locality = _infer_locality(protocol, base_url, input_cost, output_cost)
        if base_url and locality is not Locality.LOCAL:
            logger.info(
                "Endpoint %s omitted locality; inferred %s from base_url "
                "(set locality: local explicitly for plain LAN hostnames)",
                ep_id,
                locality,
            )
    else:
        try:
            locality = Locality(str(raw_locality).strip().lower())
        except ValueError:
            locality = _infer_locality(protocol, base_url, input_cost, output_cost)
            logger.warning(
                "Endpoint %s has invalid locality %r; inferred %s",
                ep_id,
                raw_locality,
                locality,
            )
    default_dialect = (
        ReasoningDialect.ANTHROPIC
        if protocol is EndpointProtocol.ANTHROPIC
        else ReasoningDialect.OLLAMA
        if protocol is EndpointProtocol.OLLAMA
        else ReasoningDialect.OPENAI
    )
    try:
        dialect = ReasoningDialect(
            str(raw.get("reasoning_dialect") or default_dialect).strip().lower()
        )
    except ValueError:
        logger.warning(
            "Endpoint %s has invalid reasoning_dialect %r; defaulting to %s",
            ep_id,
            raw.get("reasoning_dialect"),
            default_dialect,
        )
        dialect = default_dialect
    models_raw = raw.get("models") or ()
    models = (
        tuple(str(m).strip() for m in models_raw if str(m).strip())
        if isinstance(models_raw, (list, tuple))
        else ()
    )
    max_in = _parse_positive_int(raw.get("max_input_tokens"), 131_072, ep_id, "max_input_tokens")
    max_out = _parse_positive_int(raw.get("max_output_tokens"), 16_384, ep_id, "max_output_tokens")
    default_out = min(
        max_out,
        _parse_positive_int(
            raw.get("default_output_tokens"), 8_192, ep_id, "default_output_tokens"
        ),
    )
    ttft_hint_ms = _parse_positive_int(raw.get("ttft_hint_ms"), 2000, ep_id, "ttft_hint_ms")
    supports_thinking_raw = raw.get("supports_thinking")
    supports_thinking = (
        bool(supports_thinking_raw)
        if supports_thinking_raw is not None
        else dialect in (ReasoningDialect.QWEN_TEMPLATE, ReasoningDialect.ANTHROPIC)
    )
    default_dev_role = protocol not in (EndpointProtocol.ANTHROPIC, EndpointProtocol.GEMINI)
    supports_dev_role_raw = raw.get("supports_developer_role")
    supports_developer_role = (
        bool(supports_dev_role_raw) if supports_dev_role_raw is not None else default_dev_role
    )
    if locality is Locality.COMMERCIAL and input_cost == 0.0 and output_cost == 0.0:
        logger.warning(
            "Commercial endpoint %s declares no input_cost_per_token/output_cost_per_token; "
            "calls will be recorded at $0 unless token pricing is configured",
            ep_id,
        )
    return EndpointSpec(
        id=ep_id,
        base_url=base_url,
        protocol=protocol,
        api_key_env=str(raw.get("api_key_env") or "").strip(),
        locality=locality,
        models=models,
        reasoning_dialect=dialect,
        supports_developer_role=supports_developer_role,
        supports_images=bool(raw.get("supports_images", False)),
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        default_output_tokens=default_out,
        ttft_hint_ms=ttft_hint_ms,
        supports_thinking=supports_thinking,
        input_cost_per_token=input_cost,
        output_cost_per_token=output_cost,
        model_defaults=_parse_model_defaults(raw.get("model_defaults"), ep_id),
        service_class=_parse_service_class(raw.get("service_class"), ep_id),
    )


def _decode_raw_endpoints(data: Any) -> dict[str, EndpointSpec]:
    specs: dict[str, EndpointSpec] = {}
    if isinstance(data, dict) and "endpoints" in data:
        data = data["endpoints"]
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                spec = _parse_spec(item)
                if spec is not None:
                    specs[spec.id] = spec
    elif isinstance(data, dict):
        for key, item in data.items():
            if isinstance(item, dict):
                spec = _parse_spec(item, fallback_id=str(key))
                if spec is not None:
                    specs[spec.id] = spec
    return specs


def _load_endpoints_uncached(raw: str) -> tuple[dict[str, EndpointSpec], int]:
    if not raw:
        return {}, 0
    if raw[0] in "[{":
        try:
            return _decode_raw_endpoints(json.loads(raw)), 0
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to parse ROBOTHOR_INFERENCE_ENDPOINTS JSON: %s", exc)
            return {}, 0
    path = Path(raw).expanduser()
    try:
        stat = path.stat()
        text = path.read_text(encoding="utf-8")
        data = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
        return _decode_raw_endpoints(data), stat.st_mtime_ns
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load ROBOTHOR_INFERENCE_ENDPOINTS from %s: %s", raw, exc)
        return {}, 0


def get_endpoints() -> dict[str, EndpointSpec]:
    """Return configured inference endpoints keyed by ``EndpointSpec.id``."""
    global _CACHE_KEY, _CACHE_VALUE  # noqa: PLW0603
    raw = _raw_setting("ROBOTHOR_INFERENCE_ENDPOINTS", "inference_endpoints")
    if not raw:
        with _CACHE_LOCK:
            if _CACHE_KEY == ("", 0):
                return dict(_CACHE_VALUE)
            _CACHE_KEY = ("", 0)
            _CACHE_VALUE = {}
            return {}

    mtime_ns = 0
    if raw[0] not in "[{":
        try:
            mtime_ns = Path(raw).expanduser().stat().st_mtime_ns
        except OSError:
            mtime_ns = -1

    with _CACHE_LOCK:
        if (raw, mtime_ns) == _CACHE_KEY:
            return dict(_CACHE_VALUE)
        parsed, loaded_mtime = _load_endpoints_uncached(raw)
        _CACHE_KEY = (raw, loaded_mtime or mtime_ns)
        _CACHE_VALUE = parsed
        return dict(parsed)


def local_endpoints() -> list[EndpointSpec]:
    """All configured endpoints with ``Locality.LOCAL``."""
    return [spec for spec in get_endpoints().values() if spec.locality is Locality.LOCAL]


def is_endpoint_model(model: str) -> bool:
    """True when ``model`` uses the ``endpoint/<id>/<model_name>`` convention."""
    if not model or not model.startswith(ENDPOINT_PREFIX):
        return False
    rest = model[len(ENDPOINT_PREFIX) :]
    ep_id, sep, upstream = rest.partition("/")
    return bool(sep and ep_id and upstream)


def resolve_endpoint(model: str) -> tuple[EndpointSpec, str] | None:
    """Resolve ``endpoint/<id>/<model>`` to ``(EndpointSpec, upstream_model)``."""
    if not is_endpoint_model(model):
        return None
    ep_id, _, upstream = model[len(ENDPOINT_PREFIX) :].partition("/")
    spec = get_endpoints().get(ep_id)
    if spec is None:
        return None
    return spec, upstream


def is_local_endpoint_model(model: str) -> bool:
    """True when ``model`` resolves to a configured ``Locality.LOCAL`` endpoint."""
    resolved = resolve_endpoint(model)
    return resolved is not None and resolved[0].locality is Locality.LOCAL


def _explicit_inference_profile() -> InferenceProfile | None:
    """Explicit ``ROBOTHOR_INFERENCE_PROFILE`` value, or ``None`` when unset/invalid."""
    raw = _raw_setting("ROBOTHOR_INFERENCE_PROFILE", "inference_profile").lower()
    if raw in (InferenceProfile.CLOUD, InferenceProfile.HYBRID, InferenceProfile.LOCAL):
        return InferenceProfile(raw)
    return None


def _fleet_has_ollama() -> bool:
    """True when the fleet's model chain routes through local Ollama."""
    try:
        from robothor.engine.config import fleet_uses_ollama

        return bool(fleet_uses_ollama())
    except Exception:  # noqa: BLE001 - auto profile detection must never crash
        return False


def inference_profile() -> InferenceProfile:
    """Effective deployment inference profile (cloud, hybrid, or local)."""
    raw = _raw_setting("ROBOTHOR_INFERENCE_PROFILE", "inference_profile").lower()
    if raw in (InferenceProfile.CLOUD, InferenceProfile.HYBRID, InferenceProfile.LOCAL):
        return InferenceProfile(raw)
    if raw:
        logger.warning("Unknown ROBOTHOR_INFERENCE_PROFILE=%r; falling back to auto", raw)
    eps = list(get_endpoints().values())
    if eps:
        has_local = any(ep.locality is Locality.LOCAL for ep in eps)
        has_cloud = any(ep.locality is not Locality.LOCAL for ep in eps)
        if has_cloud and not has_local and not _fleet_has_ollama():
            return InferenceProfile.CLOUD
    return InferenceProfile.HYBRID


def spillover_enabled() -> bool:
    """True when hybrid thermal/queue spillover reordering is opted in.

    Spillover is strictly opt-in so unconfigured installs with an Ollama primary
    and commercial fallback keep their wait-on-local-slot behaviour instead of
    unexpectedly billing commercial APIs on queue saturation. Enabled only when:

    - ``ROBOTHOR_INFERENCE_PROFILE`` is explicitly set to ``"hybrid"``, OR
    - the effective profile is ``HYBRID`` (auto mode) and at least one
      ``Locality.SELF_HOSTED_CLOUD`` endpoint is configured.
    """
    profile = inference_profile()
    if profile in (InferenceProfile.CLOUD, InferenceProfile.LOCAL):
        return False
    if _explicit_inference_profile() is InferenceProfile.HYBRID:
        return True
    return any(ep.locality is Locality.SELF_HOSTED_CLOUD for ep in get_endpoints().values())


def endpoint_probe_path(spec: EndpointSpec) -> str | None:
    """Health/model-list probe URL for ``spec``, or ``None`` if protocol has none."""
    if not spec.base_url:
        return None
    base = spec.base_url.rstrip("/")
    if spec.protocol is EndpointProtocol.OPENAI:
        return f"{base}/models"
    if spec.protocol is EndpointProtocol.OLLAMA:
        return f"{base}/api/tags"
    return None


def endpoint_to_model_limits(spec: EndpointSpec) -> ModelLimits:
    """Convert an :class:`EndpointSpec` into registry :class:`ModelLimits`."""
    from robothor.engine.model_registry import ModelLimits

    supports_thinking = spec.supports_thinking or spec.reasoning_dialect in (
        ReasoningDialect.QWEN_TEMPLATE,
        ReasoningDialect.ANTHROPIC,
    )
    return ModelLimits(
        max_input_tokens=spec.max_input_tokens,
        max_output_tokens=spec.max_output_tokens,
        default_output_tokens=spec.default_output_tokens,
        input_cost_per_token=spec.input_cost_per_token,
        output_cost_per_token=spec.output_cost_per_token,
        supports_thinking=supports_thinking,
        ttft_hint_ms=spec.ttft_hint_ms,
        supports_cache_control=spec.protocol is EndpointProtocol.ANTHROPIC,
        accepts_images=spec.supports_images,
    )


def endpoint_model_limits() -> dict[str, ModelLimits]:
    """Every ``endpoint/<id>/<model>`` declared in configured endpoint specs."""
    out: dict[str, ModelLimits] = {}
    for spec in get_endpoints().values():
        limits = endpoint_to_model_limits(spec)
        for upstream in spec.models:
            out[f"{ENDPOINT_PREFIX}{spec.id}/{upstream}"] = limits
    return out


def tag_endpoint_response(response: Any, model: str) -> Any:
    """Restore the logical ``endpoint/<id>/<model>`` ID on a provider response.

    ``apply_endpoint_kwargs`` rewrites the wire model to ``openai/<upstream>``,
    so providers return the bare upstream model name on ``response.model``.
    Restoring the dispatched endpoint ID ensures cost accounting and telemetry
    look up the endpoint's declared token pricing instead of falling back to $0.
    """
    if response is None or not is_endpoint_model(model):
        return response
    if isinstance(response, dict):
        response["model"] = model
    else:
        with contextlib.suppress(Exception):
            response.model = model
    return response


def resolve_wire_model(model: str) -> str:
    """Translate ``endpoint/<id>/<upstream>`` to its LiteLLM wire model, or return ``model``."""
    resolved = resolve_endpoint(model)
    if resolved is None:
        return model
    spec, upstream = resolved
    return _wire_model_for_protocol(spec.protocol, upstream)


def endpoint_forbids_developer_role(model: str) -> bool:
    """True when ``model`` is an endpoint whose wire protocol/template rejects ``developer``."""
    resolved = resolve_endpoint(model)
    if resolved is None:
        return False
    spec, upstream = resolved
    if not spec.supports_developer_role:
        return True
    if spec.protocol is EndpointProtocol.LITELLM:
        lowered = upstream.lower()
        return (
            lowered.startswith(("gemini/", "vertex_ai/gemini", "anthropic/", "vertex_ai/claude"))
            or "anthropic" in lowered
            or "claude" in lowered
        )
    return False


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


#: GPT-5.4 and later on litellm's ``openai`` route. Not ``responses/<model>``: that name asks
#: for ``/v1/responses``.
_GPT_5_4_OR_LATER = re.compile(r"(openai/(?!responses/)(.+/)?)?gpt-(5\.([4-9]|\d\d)|[6-9])")

#: OpenAI's own API and Azure OpenAI's: commercial, US government, and by region. Both want
#: tools beside a level on ``/v1/responses``. Not all of ``azure.com``: a gateway on a virtual
#: machine there answers at ``<name>.<region>.cloudapp.azure.com``.
_RESPONSES_HOSTS = (
    "api.openai.com",
    "openai.azure.com",
    "cognitiveservices.azure.com",
    "services.ai.azure.com",
    "openai.azure.us",
    "cognitiveservices.azure.us",
    "services.ai.azure.us",
    "api.cognitive.microsoft.com",
    "api.cognitive.microsoft.us",
)


def _belongs_on_chat_completions(wire_model: str, base_url: str) -> bool:
    """A GPT-5.4-or-later call to an address that is not OpenAI's or Azure's.

    litellm moves such a call to ``/v1/responses`` once it carries function tools and a
    thinking level, whatever the address. OpenAI and Azure want it there; any other endpoint
    is declared as a chat completions server and answers 404.
    """
    host = (urlparse(base_url).hostname or "").lower()
    if not host or any(host == own or host.endswith(f".{own}") for own in _RESPONSES_HOSTS):
        return False
    return _GPT_5_4_OR_LATER.match(wire_model) is not None


def _effort_string(*, reduced: bool = False) -> str:
    if reduced:
        return "low"
    try:
        from robothor.engine.model_registry import current_reasoning_effort

        rung = (current_reasoning_effort() or "medium").strip().lower()
    except Exception:  # noqa: BLE001
        rung = "medium"
    return {"low": "low", "medium": "medium", "high": "high", "max": "high"}.get(rung, "medium")


def endpoint_thinking_kwargs(
    model: str, max_tokens: int, *, reduced: bool = False
) -> dict[str, Any]:
    """Dialect-appropriate thinking kwargs for a configured ``endpoint/`` model."""
    resolved = resolve_endpoint(model)
    if resolved is None:
        return {}
    spec, _upstream = resolved
    dialect = spec.reasoning_dialect
    if dialect is ReasoningDialect.NONE:
        return {}
    if dialect is ReasoningDialect.QWEN_TEMPLATE:
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": not reduced}}}
    if dialect in (ReasoningDialect.OPENAI, ReasoningDialect.OLLAMA):
        if not spec.supports_thinking:
            return {}
        return {"reasoning_effort": _effort_string(reduced=reduced)}
    if dialect is ReasoningDialect.ANTHROPIC:
        if not spec.supports_thinking:
            return {}
        from robothor.engine.llm_client import _thinking_kwargs

        block = _thinking_kwargs(model, max_tokens, reduced=reduced)
        if block.get("thinking") and spec.protocol is EndpointProtocol.ANTHROPIC:
            block["temperature"] = 1.0
        return block
    return {}


def _endpoint_model_defaults(model: str, *, reduced: bool) -> dict[str, Any]:
    """The endpoint's request defaults for ``model`` in this call's mode, or ``{}``."""
    resolved = resolve_endpoint(model)
    if resolved is None:
        return {}
    spec, upstream = resolved
    block = spec.model_defaults.get(upstream) or {}
    return block.get("thinking_off" if reduced else "thinking") or {}


def request_temperature(model: str, temperature: float | None, *, reduced: bool = False) -> float:
    """The temperature to send: the caller's, else the endpoint's, else the engine's."""
    if temperature is not None:
        return temperature
    value = _endpoint_model_defaults(model, reduced=reduced).get("temperature")
    return float(value) if value is not None else DEFAULT_TEMPERATURE


def _apply_model_defaults(
    defaults: dict[str, Any], kwargs: dict[str, Any], *, reduced: bool
) -> None:
    """Fill what the caller left unset from the endpoint's ``model_defaults``, in place."""
    extra_body = dict(kwargs.get("extra_body") or {})
    for key, value in defaults.items():
        if key == "chat_template_kwargs":
            tpl = {**value, **dict(extra_body.get(key) or {})}
            if reduced:
                tpl["enable_thinking"] = False
            extra_body[key] = tpl
        elif key in _EXTRA_BODY_DEFAULTS:
            extra_body.setdefault(key, value)
        else:
            kwargs.setdefault(key, value)
    if extra_body:
        kwargs["extra_body"] = extra_body


_KEYLESS_LITELLM_PREFIXES = ("bedrock/", "vertex_ai/", "ollama/", "ollama_chat/")


def _wire_model_for_protocol(protocol: EndpointProtocol, upstream: str) -> str:
    if protocol is EndpointProtocol.OPENAI:
        return f"openai/{upstream}"
    if protocol is EndpointProtocol.ANTHROPIC:
        return f"anthropic/{upstream}"
    if protocol is EndpointProtocol.OLLAMA:
        return f"ollama_chat/{upstream}"
    if protocol is EndpointProtocol.GEMINI:
        return f"gemini/{upstream}"
    return upstream


def _service_class_headers(spec: EndpointSpec) -> dict[str, str]:
    """The header telling ``spec`` whether a person is waiting, when it reads one."""
    declared = spec.service_class
    if declared is None:
        return {}
    from robothor.engine.service_class import ServiceClass, current_service_class

    waiting = current_service_class() is ServiceClass.INTERACTIVE
    return {declared.header: declared.interactive if waiting else declared.background}


def service_class_headers_for_url(url: str) -> dict[str, str]:
    """The same header for a caller that dials a base URL itself.

    Memory generation and image description build their own HTTP request, so
    the endpoint is found by its URL; one nobody declared is sent nothing.
    """
    target = url.rstrip("/") + "/"
    for spec in get_endpoints().values():
        if spec.service_class and spec.base_url and target.startswith(spec.base_url + "/"):
            return _service_class_headers(spec)
    return {}


def apply_endpoint_kwargs(
    model: str,
    kwargs: dict[str, Any],
    *,
    max_tokens: int | None = None,
    reduced: bool = False,
) -> dict[str, Any]:
    """Translate ``endpoint/<id>/<model>`` kwargs in-place for its declared wire protocol."""
    resolved = resolve_endpoint(model)
    if resolved is None:
        return kwargs
    spec, upstream = resolved
    wire_model = _wire_model_for_protocol(spec.protocol, upstream)
    kwargs["model"] = wire_model
    if spec.base_url:
        kwargs["api_base"] = spec.base_url
    else:
        kwargs.pop("api_base", None)

    if headers := _service_class_headers(spec):
        kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}), **headers}

    is_ollama_wire = spec.protocol is EndpointProtocol.OLLAMA or (
        spec.protocol is EndpointProtocol.LITELLM
        and upstream.startswith(("ollama_chat/", "ollama/"))
    )
    if is_ollama_wire:
        kwargs.setdefault("num_ctx", spec.max_input_tokens)
    else:
        # Non-Ollama protocols: never emit Ollama-specific residency kwargs.
        kwargs.pop("num_ctx", None)
        kwargs.pop("keep_alive", None)

    if not spec.api_key_env:
        # Pass a sentinel api_key when a custom base_url is configured on keyed
        # protocols (including litellm routes targeting keyed providers like
        # openai/ or openrouter/) so LiteLLM NEVER falls back to host env keys
        # and leaks them to an arbitrary base_url. Omit api_key for native
        # Ollama, IAM/ADC providers (bedrock/, vertex_ai/), and direct URLs
        # without a custom base_url.
        litellm_keyed_custom_base = (
            spec.protocol is EndpointProtocol.LITELLM
            and bool(spec.base_url)
            and not upstream.lower().startswith(_KEYLESS_LITELLM_PREFIXES)
        )
        needs_sentinel = (
            spec.protocol is EndpointProtocol.OPENAI
            or (
                spec.protocol in (EndpointProtocol.ANTHROPIC, EndpointProtocol.GEMINI)
                and bool(spec.base_url)
            )
            or litellm_keyed_custom_base
        )
        if needs_sentinel and not kwargs.get("api_key"):
            kwargs["api_key"] = "not-needed"
    elif not kwargs.get("api_key"):
        from robothor.engine.key_pool import shared_pool

        pool = shared_pool(spec.api_key_env)
        key = pool.current() if pool is not None else None
        if key is None:
            raise EndpointCredentialError(
                f"Endpoint {spec.id!r} requires credential {spec.api_key_env!r}, "
                "which is not configured or has no available keys"
            )
        kwargs["api_key"] = key

    defaults = spec.model_defaults.get(upstream) or {}
    mode_defaults = defaults.get("thinking_off" if reduced else "thinking")
    if mode_defaults:
        _apply_model_defaults(mode_defaults, kwargs, reduced=reduced)

    dialect = spec.reasoning_dialect
    if dialect is ReasoningDialect.NONE:
        kwargs.pop("thinking", None)
        kwargs.pop("reasoning_effort", None)
    elif dialect is ReasoningDialect.QWEN_TEMPLATE:
        kwargs.pop("thinking", None)
        kwargs.pop("reasoning_effort", None)
        extra_body = dict(kwargs.get("extra_body") or {})
        tpl = dict(extra_body.get("chat_template_kwargs") or {})
        if reduced:
            tpl["enable_thinking"] = False
        else:
            tpl.setdefault("enable_thinking", True)
        extra_body["chat_template_kwargs"] = tpl
        kwargs["extra_body"] = extra_body
    elif dialect in (ReasoningDialect.OPENAI, ReasoningDialect.OLLAMA):
        kwargs.pop("thinking", None)
        if spec.supports_thinking:
            if reduced:
                kwargs["reasoning_effort"] = "low"
            else:
                kwargs.setdefault("reasoning_effort", _effort_string(reduced=False))
        else:
            kwargs.pop("reasoning_effort", None)
    elif dialect is ReasoningDialect.ANTHROPIC:
        kwargs.pop("reasoning_effort", None)
        if spec.supports_thinking and "thinking" not in kwargs and max_tokens:
            from robothor.engine.llm_client import _thinking_kwargs

            block = _thinking_kwargs(model, max_tokens, reduced=reduced)
            if block.get("thinking") and spec.protocol is EndpointProtocol.ANTHROPIC:
                block["temperature"] = 1.0
            kwargs.update(block)

    if kwargs.get("reasoning_effort") and _belongs_on_chat_completions(wire_model, spec.base_url):
        # litellm's own switch for a call that must keep its path.
        kwargs["_skip_responses_api_bridge"] = True
        # These models refuse a temperature beside a level, see ``drop_unsupported_sampling``.
        kwargs.pop("temperature", None)
    return kwargs


def is_local_candidate(model: str) -> bool:
    """True when ``model`` targets local Ollama or a configured ``Locality.LOCAL`` endpoint."""
    return model.startswith(("ollama_chat/", "ollama/")) or is_local_endpoint_model(model)


def _is_local_candidate(model: str) -> bool:
    return is_local_candidate(model)


def _candidate_locality(model: str) -> Locality:
    resolved = resolve_endpoint(model)
    if resolved is not None:
        return resolved[0].locality
    if model.startswith(("ollama_chat/", "ollama/")):
        return Locality.LOCAL
    return Locality.COMMERCIAL


def select_spillover_candidates(
    model: str,
    fallback_chain: Sequence[str],
    *,
    lane: str = "normal",
    active_turn: bool = False,
    last_model: str | None = None,
) -> list[str]:
    """Order ``[model, *fallback_chain]`` according to profile, thermal load, and lane.

    - ``cloud`` profile: never triggers local thermal/queue spillover.
    - ``local`` profile: never spills to cloud endpoints; keeps local models only.
    - ``hybrid`` profile: when targeting a ``LOCAL`` endpoint and ``local_gate`` is
      hot or busy, reorder to prefer same-model ``SELF_HOSTED_CLOUD``, then other
      ``SELF_HOSTED_CLOUD``, then ``COMMERCIAL``, keeping local as tail fallback.
      Active multi-turn loops stay sticky on local only under queue contention
      (not when thermally paced, because ``_local_slot`` would stall them), and
      once a turn has spilled to a non-local model in the chain, subsequent turns
      stay sticky on that spilled model. Interactive traffic keeps local priority
      unless critical thermal (>= 90C) is reached.
    """
    candidates: list[str] = []
    for item in (model, *fallback_chain):
        if item and item not in candidates:
            candidates.append(item)

    profile = inference_profile()
    if profile is InferenceProfile.LOCAL:
        return [m for m in candidates if is_local_candidate(m)]
    if profile is InferenceProfile.CLOUD or not spillover_enabled():
        return candidates

    # Hybrid spillover: applies only when targeting a LOCAL endpoint/model.
    if not is_local_candidate(model):
        return candidates

    from robothor.engine.reasoning_replay import same_model
    from robothor.llm.local_gate import Lane, gate

    try:
        gate_lane = Lane(str(lane or "normal").strip().lower())
    except ValueError:
        gate_lane = Lane.NORMAL

    local = gate()
    critical = local.is_critical_heat()
    hot_or_busy, reason = (True, "critical_heat") if critical else local.is_hot_or_busy(gate_lane)

    # Already spilled to a non-local model in this conversation: stay sticky
    # while local is STILL hot or busy so multi-turn loops do not ping-pong.
    # Once local recovers (cool & idle) — or for interactive turns below
    # critical heat — return to local instead of locking onto cloud/commercial.
    sticky_allowed = critical if gate_lane is Lane.INTERACTIVE else hot_or_busy
    if sticky_allowed and last_model and not is_local_candidate(last_model):
        spilled_match: str | None = None
        if last_model in candidates:
            spilled_match = last_model
        elif not same_model(last_model, model):
            # Normalized provider IDs (e.g. response.model stripping the
            # ``openrouter/`` routing prefix or adding a date stamp) match
            # non-local candidates via same_model(). Skip when last_model is
            # merely the unprefixed spelling of the local primary.
            for cand in candidates:
                if not is_local_candidate(cand) and same_model(last_model, cand):
                    spilled_match = cand
                    break
        if spilled_match is not None:
            _record_spillover_event("sticky_spillover", _candidate_locality(spilled_match))
            return [spilled_match, *[c for c in candidates if c != spilled_match]]

    if not critical:
        if gate_lane is Lane.INTERACTIVE:
            return candidates
        if not hot_or_busy:
            return candidates
        if active_turn and reason not in ("thermal_pacing", "critical_heat"):
            return candidates

    same_self_hosted: list[str] = []
    other_self_hosted: list[str] = []
    commercial: list[str] = []
    local_tail: list[str] = []

    for candidate in candidates:
        loc = _candidate_locality(candidate)
        if loc is Locality.SELF_HOSTED_CLOUD:
            if same_model(model, candidate):
                same_self_hosted.append(candidate)
            else:
                other_self_hosted.append(candidate)
        elif loc is Locality.LOCAL:
            local_tail.append(candidate)
        else:
            commercial.append(candidate)

    ordered = [*same_self_hosted, *other_self_hosted, *commercial, *local_tail]
    if ordered and ordered[0] != model and not is_local_candidate(ordered[0]):
        _record_spillover_event(reason or "spillover", _candidate_locality(ordered[0]))
    return ordered


def _vision_model_explicitly_configured() -> bool:
    """True when ``ROBOTHOR_VISION_MODEL`` / ``ollama.vision_model`` was explicitly set."""
    if (process_env_get("ROBOTHOR_VISION_MODEL", "") or "").strip():
        return True
    try:
        from robothor.settings import get_settings

        return "vision_model" in get_settings().ollama.model_fields_set
    except Exception:  # noqa: BLE001
        return False


def _has_explicit_ollama_vision_model() -> bool:
    """True when an explicit non-endpoint Ollama vision model was configured."""
    env_model = (process_env_get("ROBOTHOR_VISION_MODEL", "") or "").strip()
    if env_model:
        return not is_endpoint_model(env_model)
    with contextlib.suppress(Exception):
        from robothor.settings import get_settings

        ollama = get_settings().ollama
        if "vision_model" in ollama.model_fields_set:
            val = str(ollama.vision_model or "").strip()
            return bool(val and not is_endpoint_model(val))
    return False


def vision_endpoint_config(fallback_model: str = "") -> tuple[str, str, str] | None:
    """Return ``(base_url, model, api_key)`` for OpenAI-compatible vision, or None.

    Checks ``ROBOTHOR_VISION_URL`` first, then an explicit ``endpoint/`` ref in
    ``fallback_model``, and finally configured ``supports_images=True`` endpoints.
    A ``Locality.LOCAL`` ``supports_images=True`` endpoint is selected unless
    ``ROBOTHOR_VISION_MODEL`` was explicitly configured to a non-endpoint Ollama
    model. Non-local (``SELF_HOSTED_CLOUD`` / ``COMMERCIAL``) endpoints never
    hijack Ollama outside ``InferenceProfile.CLOUD``. Under
    ``ROBOTHOR_INFERENCE_PROFILE=local``, non-``LOCAL`` endpoints are strictly
    excluded to guarantee zero cloud image egress.
    Credentials always resolve through ``KeyPool`` (or ``"not-needed"`` on loopback).
    """
    from robothor.engine.key_pool import shared_pool

    profile = inference_profile()

    vision_url = _raw_setting("ROBOTHOR_VISION_URL", "vision_url").rstrip("/")
    if vision_url:
        if not local_profile_allows_url(vision_url):
            logger.warning("Refusing non-local ROBOTHOR_VISION_URL in local inference profile")
            return None
        pool = shared_pool("ROBOTHOR_VISION_API_KEY")
        key = str(pool.current()) if pool is not None and pool.current() is not None else ""
        if not key:
            key = (process_env_get("ROBOTHOR_VISION_API_KEY", "") or "").strip()
        model = fallback_model
        resolved = resolve_endpoint(model)
        matched = next(
            (ep for ep in get_endpoints().values() if ep.base_url.rstrip("/") == vision_url),
            None,
        )
        if resolved is not None:
            model = resolved[1]
        elif not _vision_model_explicitly_configured() and matched is not None and matched.models:
            model = matched.models[0]
        if not key and matched is not None and matched.api_key_env:
            ep_pool = shared_pool(matched.api_key_env)
            if ep_pool is not None and ep_pool.current() is not None:
                key = str(ep_pool.current())
        if not key and _is_loopback_url(vision_url):
            key = "not-needed"
        return vision_url, model, key

    # If the configured vision model explicitly names an endpoint/<id>/<model>
    if is_endpoint_model(fallback_model):
        resolved = resolve_endpoint(fallback_model)
        if resolved is None:
            return None
        spec, upstream = resolved
        if spec.protocol is not EndpointProtocol.OPENAI or not spec.base_url:
            logger.debug(
                "Vision endpoint %s uses protocol=%s (OpenAI /v1 required for vision client)",
                spec.id,
                spec.protocol,
            )
            return None
        if profile is InferenceProfile.LOCAL and spec.locality is not Locality.LOCAL:
            logger.warning(
                "Refusing non-local vision endpoint %s in local inference profile", spec.id
            )
            return None
        pool = shared_pool(spec.api_key_env) if spec.api_key_env else None
        key = str(pool.current()) if pool is not None and pool.current() is not None else ""
        if not key and not spec.api_key_env:
            key = "not-needed"
        return spec.base_url, upstream, key

    explicit_cloud = _explicit_inference_profile() is InferenceProfile.CLOUD
    explicit_ollama = _has_explicit_ollama_vision_model()
    image_eps: list[EndpointSpec] = []
    for ep in get_endpoints().values():
        if not ep.supports_images or ep.protocol is not EndpointProtocol.OPENAI or not ep.base_url:
            continue
        if ep.locality is Locality.LOCAL:
            if not explicit_cloud and explicit_ollama:
                continue
            image_eps.append(ep)
        elif explicit_cloud:
            image_eps.append(ep)

    if not image_eps:
        return None
    image_eps.sort(key=lambda ep: 0 if ep.locality is Locality.LOCAL else 1)
    chosen = image_eps[0]
    upstream = chosen.models[0] if chosen.models else fallback_model
    pool = shared_pool(chosen.api_key_env) if chosen.api_key_env else None
    key = str(pool.current()) if pool is not None and pool.current() is not None else ""
    if not key and not chosen.api_key_env:
        key = "not-needed"
    return chosen.base_url, upstream, key
