"""Business Adapters — load external MCP server configs for agent tool discovery.

Adapters let you plug business-specific MCP servers (healthcare, CRM, ERP, etc.)
into the engine without hardcoding handlers. Each adapter is a YAML file in
``~/.config/robothor/adapters/`` that declares an MCP server connection.

On agent startup the engine loads adapters, connects to their MCP servers,
discovers available tools via ``tools/list``, and registers them as first-class
tools in the ToolRegistry. Agents reference tool names in their manifest's
``tools_allowed`` list as usual — no special syntax needed.

Adapter YAML format::

    name: my-adapter
    transport: http            # "http" or "stdio"
    url: "${BASE_URL}/_mcp"    # HTTP transport
    headers:
      Authorization: "Bearer ${API_TOKEN}"
    # OR mint short-lived tokens (http only) — see docs/CONNECTORS.md:
    # auth:
    #   type: oauth_client_credentials
    #   token_url: "${AUTH_BASE_URL}/oauth/token"
    #   client_id: "${CLIENT_ID}"
    #   client_secret: "${CLIENT_SECRET}"
    #   scope: "read write"     # optional
    # OR for stdio:
    # transport: stdio
    # command: ["node", "bridge.mjs"]
    # env: { TOKEN: "${MY_TOKEN}" }
    timeout_seconds: 30
    agents: ["main"]           # or ["*"] for all agents
    # protocol: "2026-07-28"   # optional — opt this server into the stateless
    #                          # MCP core once it has upgraded (default legacy)
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from robothor.engine.oauth_client_credentials import AUTH_TYPE, OAuthClientCredentials

logger = logging.getLogger(__name__)

_ENV_VAR_RE = re.compile(r"\$\{([^}]+)}")

ADAPTER_DIR = Path(
    os.environ.get("ROBOTHOR_ADAPTER_DIR", str(Path.home() / ".config" / "robothor" / "adapters"))
)


@dataclass(frozen=True)
class AdapterConfig:
    """Configuration for one business adapter (external MCP server)."""

    name: str
    transport: str  # "http" or "stdio"
    # HTTP transport
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # Optional OAuth client_credentials grant; the minted token is sent as
    # ``Authorization: Bearer`` on every request (http only).
    auth: OAuthClientCredentials | None = None
    # stdio transport
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    # Common
    timeout_seconds: int = 30
    agents: list[str] = field(default_factory=lambda: ["*"])
    # "legacy" (default) or "2026-07-28" (stateless) — see mcp_client.py.
    protocol: str = "legacy"
    # Metadata (optional, used by extension management API)
    version: str = ""
    author: str = ""
    description: str = ""
    # ── Bundle contract (2026-08-24) ──
    # tools_allowed: the ONLY tools this adapter may expose. Anything else the
    # server offers is DRIFT — not registered, logged loudly. Empty = legacy
    # allow-all (warned once at registration). This is the supply-chain
    # protection the field's plugin marketplaces lack: a compromised or
    # silently-updated server cannot sprout new capabilities into the fleet.
    tools_allowed: list[str] = field(default_factory=list)
    # read_only: which of THIS adapter's tools have no side effects. Optional
    # and additive — an adapter that declares nothing declares nothing, and
    # absent means WRITE. Mirrors the plugin seam's `read_only` in
    # robothor/plugins/loader.py: safety classification used to be core's
    # hardcoded table, so an integration leaving core left a fact about one
    # instance behind in core. Every core deny-set (DESKTOP_TOOLS,
    # BENCHMARK_TOOLS, EXTERNAL_SIDE_EFFECT_TOOLS) is a list of literal core
    # tool names and can say nothing about `acme_delete_patient`, so a
    # benchmark harness must never infer "read-only" from mere membership in
    # tools_allowed. Must be a SUBSET of tools_allowed: classifying a tool
    # this adapter does not serve is privilege escalation, not extension, and
    # refuses the adapter at load.
    read_only: list[str] = field(default_factory=list)
    # command_sha256: pins the stdio executable (command[0]). A binary swap
    # under the same path refuses the adapter outright — fail-closed.
    command_sha256: str = ""


def _resolve_env(value: str) -> str:
    """Replace ``${VAR}`` placeholders with environment variable values."""

    def _repl(m: re.Match[str]) -> str:
        return os.environ.get(m.group(1), "")

    return _ENV_VAR_RE.sub(_repl, value)


def _resolve_dict(d: dict[str, str]) -> dict[str, str]:
    return {k: _resolve_env(v) for k, v in d.items()}


def _resolve_list(lst: list[str]) -> list[str]:
    return [_resolve_env(v) for v in lst]


_AUTH_REQUIRED = ("token_url", "client_id", "client_secret")


#: Marks an ``auth`` key that is not in the YAML at all, as opposed to ``auth:``
#: with no value (``None``), which is a declared block and is refused.
_ABSENT: Any = object()


def _is_safe_oauth_url(url: str) -> bool:
    """``https://``, or ``http://`` to a loopback host only.

    The client secret rides the token request's body and the minted bearer
    every MCP request, so neither may cross a network in plaintext. Loopback
    stays open for a sidecar or a local development server.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme == "https":
        return bool(host)
    if parts.scheme != "http":
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parse_auth(
    name: str, transport: str, raw: Any, url: str = ""
) -> tuple[bool, OAuthClientCredentials | None]:
    """Parse an adapter's ``auth`` block into ``(ok, credentials)``.

    ``(True, None)`` when the ``auth`` key is absent (*raw* is :data:`_ABSENT`), ``(True, creds)`` when it is
    valid, ``(False, None)`` when the adapter must be refused (the reason is
    logged here, never with a credential value). Same fail-closed shape as
    an unknown transport: an auth block the engine cannot honour must not load
    as an unauthenticated adapter.
    """
    if raw is _ABSENT:
        return True, None
    if not isinstance(raw, dict):
        logger.warning("Adapter '%s' has an empty or non-mapping 'auth' block, skipping", name)
        return False, None
    auth_type = raw.get("type")
    if auth_type != AUTH_TYPE:
        logger.warning(
            "Adapter '%s' has unknown auth type '%s' (supported: %s), skipping",
            name,
            auth_type,
            AUTH_TYPE,
        )
        return False, None
    if transport != "http":
        logger.warning(
            "Adapter '%s' declares auth '%s' on a %s transport; it applies to http only, skipping",
            name,
            auth_type,
            transport,
        )
        return False, None
    values = {key: _resolve_env(str(raw.get(key) or "")) for key in (*_AUTH_REQUIRED, "scope")}
    missing = [key for key in _AUTH_REQUIRED if not values[key]]
    if missing:
        logger.warning(
            "Adapter '%s' auth is missing %s (absent, or its ${VAR} is unset), skipping",
            name,
            ", ".join(missing),
        )
        return False, None
    if not _is_safe_oauth_url(values["token_url"]):
        logger.warning(
            "Adapter '%s' auth token_url must be an https URL (http only to loopback), skipping",
            name,
        )
        return False, None
    if not _is_safe_oauth_url(url):
        logger.warning(
            "Adapter '%s' with auth must use an https url (http only to loopback), skipping",
            name,
        )
        return False, None
    return True, OAuthClientCredentials(
        token_url=values["token_url"],
        client_id=values["client_id"],
        client_secret=values["client_secret"],
        scope=values["scope"],
    )


def _parse_adapter(data: dict[str, Any]) -> AdapterConfig | None:
    """Parse a single adapter YAML dict into an AdapterConfig."""
    name = data.get("name", "")
    transport = data.get("transport", "stdio")
    if not name:
        logger.warning("Adapter config missing 'name', skipping")
        return None
    if transport not in ("http", "stdio"):
        logger.warning("Adapter '%s' has unknown transport '%s', skipping", name, transport)
        return None

    auth_ok, auth = _parse_auth(
        name, transport, data.get("auth", _ABSENT), _resolve_env(data.get("url", ""))
    )
    if not auth_ok:
        return None

    tools_allowed = list(data.get("tools_allowed", []) or [])

    # ── read_only: optional, additive, fail-closed ──
    # Validated here rather than at use so a malformed or over-reaching
    # declaration REFUSES the adapter, the same shape as an unknown transport.
    # A classification that is merely ignored is worse than absent: the
    # operator believes a boundary exists that nothing enforces.
    # Only None coalesces to "absent". `or []` would swallow `read_only: false`
    # and every other falsy scalar as "declared nothing" — the same fail-open
    # shape the command_sha256 comment below was written about.
    raw_read_only = data.get("read_only")
    read_only = [] if raw_read_only is None else raw_read_only
    if not isinstance(read_only, list | tuple) or not all(isinstance(x, str) for x in read_only):
        logger.warning(
            "Adapter '%s' has a non-list read_only — refused. It must be a list "
            "of tool names drawn from tools_allowed; use `read_only: []` (or "
            "omit the key) to declare nothing read-only.",
            name,
        )
        return None
    foreign = sorted(set(read_only) - set(tools_allowed))
    if foreign:
        # Empty tools_allowed is legacy allow-all, so it grounds no claim at
        # all — a read_only beside it is refused too, deliberately.
        logger.warning(
            "Adapter '%s' declares read_only %s not present in tools_allowed — refused. "
            "An adapter may only classify tools it actually serves.",
            name,
            foreign,
        )
        return None

    # ── An adapter may not name a CORE or PLUGIN tool, in either list ──
    # The subset check above only proves read_only ⊆ tools_allowed. Both could
    # still name `delete_person` — a tool the adapter does not serve and cannot
    # speak for. Left open, an adapter YAML became a way to reclassify core's
    # own write tools as read-only, which is the whole boundary in one line.
    # The registry is the authority on what core owns; the plugin seam refuses
    # a name it does not provide for exactly this reason.
    #
    # This never bites a real adapter: `rest_mcp_bridge` namespaces every tool
    # it serves with CONNECTOR_TOOL_PREFIX, so an adapter's names cannot
    # collide with core's by accident. A collision is a claim.
    claimed = set(tools_allowed) | set(read_only)
    if claimed:
        try:
            core_names = _core_tool_names()
        except Exception:
            logger.exception(
                "Adapter '%s' refused: could not read the core/plugin tool "
                "registry to check its declared tool names. Refusing rather "
                "than loading unchecked.",
                name,
            )
            return None
        stolen = sorted(claimed & core_names)
        if stolen:
            logger.warning(
                "Adapter '%s' declares tool name(s) %s already owned by core or "
                "an installed plugin — refused. An adapter may only name the "
                "tools its own server serves; namespace them with "
                "CONNECTOR_TOOL_PREFIX.",
                name,
                stolen,
            )
            return None

    return AdapterConfig(
        name=name,
        transport=transport,
        url=_resolve_env(data.get("url", "")),
        headers=_resolve_dict(data.get("headers", {})),
        auth=auth,
        command=_resolve_list(data.get("command", [])),
        env=_resolve_dict(data.get("env", {})),
        timeout_seconds=int(data.get("timeout_seconds", 30)),
        agents=data.get("agents", ["*"]),
        protocol=data.get("protocol", "legacy"),
        version=data.get("version", ""),
        author=data.get("author", ""),
        description=data.get("description", ""),
        tools_allowed=tools_allowed,
        read_only=list(read_only),
        # str() BEFORE the falsiness check: YAML parses an unquoted all-zeros
        # (or all-digits) hash as an INTEGER, and `int(0) or ""` silently
        # became "no pin declared" — a fail-open path for exactly the value an
        # attacker would love. None stays "", every other scalar is stringified.
        command_sha256=("" if data.get("command_sha256") is None else str(data["command_sha256"])),
    )


def _core_tool_names() -> frozenset[str]:
    """Every tool name an adapter may NOT claim: core's registry, plus the
    tools installed plugins contribute.

    Two sources, both read from the authority rather than copied:

    * Core — ``get_tool_definitions()`` plus ``get_engine_schemas()``, the same
      pair ``test_every_registered_tool_is_classified`` reads, so the two can
      never disagree. A second hardcoded list here would rot the day someone
      adds a tool.
    * Plugins — ``load_plugins(...).tools | .schemas``, the same expression
      ``ToolRegistry._register_plugin_schemas`` and
      ``test_tool_registry_parity._plugin_provided`` use. BOTH keys matter: a
      plugin that ships only a handler still gets a synthesized schema and is
      advertised to the model, so leaving ``tools`` out would rebuild the same
      hole one layer down. A plugin's tools are no more an adapter's to
      classify than core's are, and a plugin already declares its own
      ``read_only`` through its own seam.

    Imported lazily: ``robothor.api.mcp``, the engine schemas and the plugin
    loader all sit above this module.

    Fail-closed on purpose, and NOT swallowed here: whatever this cannot read
    it must not silently omit, so an exception propagates to
    ``_parse_adapter``, which refuses the adapter rather than loading it
    unchecked. "Could not check" must never degrade to "allowed" — the same
    rule :func:`verify_adapter_integrity` follows for a pin it cannot verify.

    One residual limit, stated so nobody mistakes it for coverage: the engine
    schema set is flag-gated, so a core tool behind an OFF rip flag is not in
    here. That is also exactly the surface an adapter could collide with in
    this process, and the flag flipping ON is a restart, which re-runs this.
    """
    from robothor.api.mcp import get_tool_definitions
    from robothor.engine.tools.schemas import get_engine_schemas
    from robothor.plugins import load_plugins

    names = {d["name"] for d in get_tool_definitions()} | set(get_engine_schemas())
    plugins = load_plugins(reserved_names=set())
    return frozenset(names | set(plugins.tools) | set(plugins.schemas))


def verify_adapter_integrity(adapter: AdapterConfig) -> tuple[bool, str]:
    """Check a stdio adapter's pinned executable hash. ``(ok, reason)``.

    No pin declared -> passes with no claim: integrity is opt-in per adapter,
    and a pass here never asserts more than the config asked for. With a pin,
    the check is fail-closed: an unresolvable or unreadable binary refuses the
    adapter exactly like a mismatch — "could not check" must never degrade to
    "allowed", or the attacker's easiest move is breaking the check.
    """
    if adapter.transport != "stdio" or not adapter.command_sha256:
        return True, "no integrity pin declared"
    if not adapter.command:
        return False, "command_sha256 declared but no command to verify"

    import hashlib
    import shutil

    exe = adapter.command[0]
    resolved = exe if Path(exe).is_absolute() else (shutil.which(exe) or "")
    if not resolved or not Path(resolved).is_file():
        return False, f"pinned executable not found: {exe}"
    from robothor.engine.config import file_identity

    identity = file_identity(Path(resolved))
    cached = _digest_cache.get(resolved)
    if identity is not None and cached is not None and cached[0] == identity:
        digest = cached[1]
    else:
        try:
            digest = hashlib.sha256(Path(resolved).read_bytes()).hexdigest()
        except OSError as e:
            return False, f"pinned executable unreadable: {e}"
        if identity is not None:
            _digest_cache[resolved] = (identity, digest)
    if digest != adapter.command_sha256.lower():
        return False, (
            f"sha256 mismatch for {resolved}: expected {adapter.command_sha256[:12]}…, "
            f"got {digest[:12]}… — the binary changed since it was pinned"
        )
    return True, "sha256 verified"


def load_adapters(adapter_dir: Path | None = None) -> list[AdapterConfig]:
    """Load all adapter configs from the adapters directory.

    Returns an empty list if the directory doesn't exist (no adapters configured).
    """
    d = adapter_dir or ADAPTER_DIR
    if not d.is_dir():
        return []

    import yaml

    from robothor.engine.config import env_snapshot, env_snapshot_holds

    adapters: list[AdapterConfig] = []
    for path in sorted(d.glob("*.yaml")):
        key = _adapter_file_key(path)
        cached = _adapter_file_cache.get(str(path))
        if key is not None and cached is not None:
            cached_key, snapshot, cached_adapter = cached
            if cached_key == key and env_snapshot_holds(snapshot):
                if cached_adapter is not None:
                    adapters.append(cached_adapter)
                continue
        try:
            with path.open() as f:
                text = f.read()
            data = yaml.safe_load(text)
            adapter = _parse_adapter(data) if isinstance(data, dict) else None
            if key is not None:
                _adapter_file_cache[str(path)] = (key, env_snapshot(text, _ENV_VAR_RE), adapter)
            if not isinstance(data, dict):
                logger.warning("Adapter file %s is not a YAML mapping, skipping", path)
            elif adapter:
                adapters.append(adapter)
                logger.info(
                    "Loaded adapter '%s' (%s) from %s", adapter.name, adapter.transport, path
                )
        except Exception:
            logger.exception("Failed to load adapter config from %s", path)

    return adapters


def get_adapters_for_agent(
    agent_id: str,
    adapters: list[AdapterConfig] | None = None,
) -> list[AdapterConfig]:
    """Return adapters that should be available to the given agent."""
    if adapters is None:
        adapters = load_adapters()
    return [a for a in adapters if "*" in a.agents or agent_id in a.agents]


# ── Hot-reload cache ─────────────────────────────────────────────────────────

_loaded_adapters: list[AdapterConfig] = []


def get_loaded_adapters() -> list[AdapterConfig]:
    """Return the most recently loaded adapter configs (from cache)."""
    return _loaded_adapters


def refresh_adapters(adapter_dir: Path | None = None) -> list[AdapterConfig]:
    """Reload all adapters from disk and update the module-level cache.

    A reload means "re-read the disk", so the per-file cache goes first.
    """
    global _loaded_adapters
    _adapter_file_cache.clear()
    _loaded_adapters = load_adapters(adapter_dir)
    return _loaded_adapters


# ── File caches ──────────────────────────────────────────────────────────

#: ``{path: (key, ${VAR} values, parsed adapter or None for a refused file)}``.
_adapter_file_cache: dict[
    str, tuple[tuple[Any, ...], tuple[tuple[str, str | None], ...], AdapterConfig | None]
] = {}

#: ``{resolved binary path: (file identity, sha256 hex)}``.
_digest_cache: dict[str, tuple[tuple[int, int, int, int], str]] = {}


def reset_adapter_cache() -> None:
    """Forget every parsed adapter file and binary digest."""
    _adapter_file_cache.clear()
    _digest_cache.clear()


def _adapter_file_key(path: Path) -> tuple[Any, ...] | None:
    """What a parsed adapter depends on besides its ``${VAR}`` values: its
    file, and the plugin set its tool names are checked against."""
    from robothor.engine.config import file_identity
    from robothor.plugins.loader import generation

    identity = file_identity(path)
    if identity is None:
        return None
    return (identity, generation())
