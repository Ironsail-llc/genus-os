"""``GenusSettings`` — the typed declaration of every Genus OS setting.

This module is the answer to "what can I configure?". Every environment
variable the platform reads is a field here, with the exact variable name, a
description of what reading it does, whether a change needs a restart, whether
it holds a credential, and when it appeared. ``tests/test_settings_registry.py``
fails if a reader exists for a name that is not declared, so the list cannot
drift out of date the way a hand-written ``configuration.md`` did.

Structure
---------
``GenusSettings`` is a shallow tree of groups (``paths``, ``database``,
``redis``, ``ollama``, ``providers``, ``engine``, ``channels``, ``auth``,
``flags``, ``services``, ``secrets``, ``substrate``, ``ops``, ``workspace``, ...). Groups are
plain
``BaseModel``s, populated by the sources in :mod:`robothor.settings.sources`,
which resolve each leaf by its declared environment name rather than by
deriving one from the field name -- deriving is how ``ROBOTHOR_DB_SSLMODE``
and a field called ``ssl_mode`` stop agreeing.

Precedence, lowest to highest: field defaults < the ``settings:`` block of
``<workspace>/.robothor/config.yaml`` < environment < runtime overrides passed
to ``get_settings(**overrides)``.

Scope
-----
Declaring a setting here does NOT yet change who reads it. Every existing
``os.environ`` reader still works exactly as before; the ratchet in
``tests/test_settings_registry.py`` is what moves them, one PR at a time.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["GenusSettings", "SettingsGroup", "declare"]


def declare(
    default: Any,
    env: str,
    description: str,
    *,
    aliases: tuple[str, ...] = (),
    restart_required: bool = True,
    restart_units: tuple[str, ...] | None = None,
    secret: bool = False,
    bootstrap: bool = False,
    since: str = "legacy",
    governed: bool = False,
    ge: int | float | None = None,
) -> Any:
    """Declare one setting.

    Args:
        default: the value used when nothing configures this setting. Must be
            empty for anything marked ``secret`` -- a default credential is a
            credential in git.
        env: the EXACT environment variable name, written out rather than
            derived from the field name.
        description: what reading this setting does, in terms of the behaviour
            an operator would observe. Never "TODO".
        aliases: older names still honoured. Deprecated ones additionally
            appear in :mod:`robothor.settings.aliases` so reading them warns.
        restart_required: True when a change only takes effect on restart.
            False marks the hot-reloadable settings (log level, cost caps,
            concurrency) that a later ``genus config set`` applies live.
        restart_units: the systemd units that have to be restarted for a
            change to this setting to take effect. Left unset, the field
            inherits its group's :attr:`SettingsGroup.restart_units` -- the
            usual case, because a group exists precisely because one service
            reads it. Name the units on the field when a setting is read by a
            service its neighbours are not: naming too few is how a change
            reports applied and is not.
        secret: True for credentials -- redacted by the CLI and the doc
            generator, and never given a default.
        bootstrap: True for the credentials that bring the instance UP, and so
            keep environment-first precedence: the database password (the
            vault's own rows live in that database), the session signing keys,
            the substrate transport. Every OTHER credential is resolved
            vault-first, so that a value the operator hands the assistant
            beats the snapshot the box booted with -- see
            :mod:`robothor.secrets.classification`. Only meaningful together
            with ``secret``; ``genus secrets migrate`` refuses to copy a
            bootstrap name into the vault and an agent may not be granted one.
        since: the release that introduced the setting, or ``"legacy"`` for
            everything that predates this registry.
        governed: True when the setting is a guardrail tracked in
            ``infra/flags.yaml`` and promoted through a mode ladder.
    """
    return Field(
        default=default,
        description=description,
        validation_alias=AliasChoices(env, *aliases),
        ge=ge,
        json_schema_extra={
            "env": env,
            "restart_required": restart_required,
            "restart_units": None if restart_units is None else list(restart_units),
            "secret": secret,
            "bootstrap": bootstrap,
            "since": since,
            "aliases": list(aliases),
            "governed": governed,
        },
    )


class SettingsGroup(BaseModel):
    """Base for every group.

    ``extra="forbid"`` is what turns a typo in ``config.yaml`` into an error
    naming the key instead of a setting that silently never applies.
    ``populate_by_name`` lets the sources address fields by their Python name
    while ``validation_alias`` stays pure declaration.

    ``restart_units`` is the group's answer to "what do I restart?", stamped
    onto every field that did not name its own. It lives here rather than in a
    table beside the CLI because a table keyed on group names silently gives
    its default to the next group somebody adds, and the default -- restart
    everything -- is the one answer that is never wrong and never useful.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    #: Restarted for any ``restart_required`` field in this group. Overridden
    #: per group below; the base value is the conservative answer for a group
    #: whose reader is not pinned down.
    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine", "robothor-bridge")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        """Give every field of this group its units, once the fields exist.

        pydantic calls this after the model is built, so ``model_fields`` is
        populated; ``__init_subclass__`` runs too early to see them.
        """
        super().__pydantic_init_subclass__(**kwargs)
        for field in cls.model_fields.values():
            extra = field.json_schema_extra
            if isinstance(extra, dict) and extra.get("restart_units") is None:
                extra["restart_units"] = list(cls.restart_units)


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------


class PathsSettings(SettingsGroup):
    """Where the instance keeps its files."""

    workspace: str = declare(
        "",
        "ROBOTHOR_WORKSPACE",
        "Root of the instance workspace: agent manifests, workflows, brain, "
        "memory and the .robothor config directory all resolve under it. "
        "Empty means ~/robothor.",
    )
    memory_dir: str = declare(
        "",
        "ROBOTHOR_MEMORY_DIR",
        "Directory holding memory artefacts (vision mode marker, projections, "
        "eval corpora). Empty means <workspace>/memory.",
    )
    log_dir: str = declare(
        "/var/log/robothor",
        "ROBOTHOR_LOG_DIR",
        "Directory the service units write log files to.",
    )
    adapter_dir: str = declare(
        "",
        "ROBOTHOR_ADAPTER_DIR",
        "Directory scanned for LoRA/model adapters. Empty means ~/.config/robothor/adapters.",
    )
    plugin_lockfile: str = declare(
        "",
        "ROBOTHOR_PLUGIN_LOCKFILE",
        "Absolute path of the plugin lockfile: which installed distributions "
        "the operator accepted, what their manifest looked like when they were "
        "recorded, and which are disabled. Empty means "
        "<workspace>/.robothor/plugins.lock. A relative value resolves against "
        "that same config directory, never the working directory — the engine "
        "and an operator's shell must read the same file.",
        since="unreleased",
    )
    plugin_indexes: str = declare(
        "",
        "ROBOTHOR_PLUGIN_INDEXES",
        "Comma-separated URLs of signed plugin index files (index.json), read "
        "in order — the first index publishing a name wins, so a company's own "
        "index listed first shadows the platform's. Empty means the platform "
        "index alone. Each index must be https and must be signed by a key "
        "pinned through ROBOTHOR_PLUGIN_INDEX_KEYS.",
        since="unreleased",
    )
    plugin_index_keys: str = declare(
        "",
        "ROBOTHOR_PLUGIN_INDEX_KEYS",
        "Directory of PEM Ed25519 PUBLIC keys that may sign a plugin index. "
        "Each file's stem is the key_id it pins, so a company running an "
        "internal registry drops its key here rather than patching the "
        "platform. Empty means only the keys the platform ships.",
        since="unreleased",
    )
    plugin_dir: str = declare(
        "",
        "ROBOTHOR_PLUGIN_DIR",
        "Directory `genus plugin install` installs into (pip --target), for "
        "images whose site-packages is read-only. Empty installs into the "
        "running interpreter's environment. The directory must also be on the "
        "engine's PYTHONPATH or nothing installed there is ever discovered.",
        since="unreleased",
    )
    manifest_dir: str = declare(
        "",
        "ROBOTHOR_MANIFEST_DIR",
        "Directory of agent manifests (docs/agents/*.yaml). These are the "
        "source of truth for the fleet. Empty means <workspace>/docs/agents.",
    )
    workflow_dir: str = declare(
        "",
        "ROBOTHOR_WORKFLOW_DIR",
        "Directory of workflow definitions. Empty means <workspace>/docs/workflows.",
    )
    instance_skills_dir: str = declare(
        "",
        "ROBOTHOR_INSTANCE_SKILLS_DIR",
        "Directory the engine writes agent-created skills to, and reads them "
        "back from after the bundled ones. Empty means <workspace>/brain/skills "
        "-- instance-land, gitignored, so a skill an agent writes is never "
        "committed into the platform tree and survives a clean checkout. The "
        "skills the platform ships stay read-only: they ship with the code, with "
        "<workspace>/agents/skills layered over them when present; a skill here "
        "with the same name wins.",
        since="unreleased",
    )
    agents_dir: str = declare(
        "",
        "ROBOTHOR_AGENTS_DIR",
        "Directory the bridge's fleet API lists agent manifests from. Empty "
        "means the manifest directory under the workspace.",
    )
    template_dir: str = declare(
        "",
        "ROBOTHOR_TEMPLATE_DIR",
        "Explicit override for the scaffold templates `genus init` copies. "
        "Empty falls back to the packaged templates/ directory.",
    )
    dropin_dir: str = declare(
        "",
        "ROBOTHOR_DROPIN_DIR",
        "Directory of systemd drop-in fragments the instance-env reader "
        "reconciles against the running units.",
    )
    capabilities_manifest: str = declare(
        "",
        "ROBOTHOR_CAPABILITIES_MANIFEST",
        "Explicit path to the agent capabilities manifest. Empty searches "
        "<workspace>/agent_capabilities.json and then the packaged copy.",
    )
    services_manifest: str = declare(
        "",
        "ROBOTHOR_SERVICES_MANIFEST",
        "Explicit path to robothor-services.json, the service/port registry "
        "shared by the engine and the dashboard.",
    )
    manifest_guard_state: str = declare(
        "/run/robothor/manifest-guard-alerts.json",
        "ROBOTHOR_MANIFEST_GUARD_STATE",
        "File the manifest guard stores alert-dedup timestamps in, so a "
        "broken manifest does not page once per scheduler tick.",
    )
    model_breaker_state: str = declare(
        "/run/robothor/model-breaker-alerts.json",
        "ROBOTHOR_MODEL_BREAKER_STATE",
        "File the model circuit breaker stores alert-dedup timestamps in.",
    )
    watchdog_trace_file: str = declare(
        "",
        "ROBOTHOR_WATCHDOG_TRACE_FILE",
        "When set, the stall watchdog appends a stack trace of the stalled "
        "run to this file before it acts. Empty disables tracing.",
    )
    rlm_log_dir: str = declare(
        "",
        "ROBOTHOR_RLM_LOG_DIR",
        "Directory the recursive language model tool writes per-call logs to. "
        "Empty means <workspace>/logs/rlm.",
    )
    backup_state_dir: str = declare(
        "",
        "ROBOTHOR_BACKUP_STATE_DIR",
        "Directory the backup guardrail reads freshness markers from when "
        "deciding whether backups have gone stale.",
    )
    slo_state_dir: str = declare(
        "",
        "ROBOTHOR_SLO_STATE_DIR",
        "Directory the SLO watcher keeps its per-check state in, so a breach "
        "is reported once rather than every poll.",
    )
    slo_unevaluated_threshold: int = declare(
        2,
        "ROBOTHOR_SLO_UNEVALUATED_THRESHOLD",
        "Consecutive UNEVALUATED SLO probe sweeps required before the probe exits "
        "non-zero and alerts on a blind spot.",
        restart_required=False,
    )
    alert_min_consecutive: int = declare(
        0,
        "ROBOTHOR_ALERT_MIN_CONSECUTIVE",
        "Optional override for consecutive unit failures required before "
        "send_failure_alert.sh pages (0 uses the per-unit default).",
        restart_required=False,
    )
    alert_consecutive_window_seconds: int = declare(
        3600,
        "ROBOTHOR_ALERT_CONSECUTIVE_WINDOW_SECONDS",
        "Window in seconds during which consecutive unit failures accumulate "
        "before resetting the streak counter in send_failure_alert.sh.",
        restart_required=False,
    )
    liveness_state_dir: str = declare(
        "/run/robothor/fleet-guard",
        "ROBOTHOR_LIVENESS_STATE_DIR",
        "Directory the fleet liveness guard counts consecutive failures in.",
    )
    alert_spool_dir: str = declare(
        "/var/lib/robothor/alert-spool",
        "ROBOTHOR_ALERT_SPOOL_DIR",
        "Directory alerts are spooled to when delivery fails, so an outage of "
        "the notification channel does not lose the alert.",
    )
    wal_archive_dir: str = declare(
        "/var/lib/robothor/wal_archive",
        "ROBOTHOR_WAL_ARCHIVE_DIR",
        "Directory PostgreSQL WAL segments are archived to before the offsite sync picks them up.",
    )
    snapshot_staging_dir: str = declare(
        "",
        "GENUS_SNAPSHOT_STAGING_DIR",
        "Directory `genus snapshot` stages an export in before it is packed. "
        "Must already exist; empty uses a temporary directory.",
    )
    codex_home: str = declare(
        "",
        "ROBOTHOR_CODEX_HOME",
        "CODEX_HOME for the codex subscription provider — the directory "
        "holding its auth state. Empty falls back to CODEX_HOME.",
        aliases=("CODEX_HOME",),
    )
    codex_bin: str = declare(
        "codex",
        "ROBOTHOR_CODEX_BIN",
        "Name or path of the codex binary the codex provider executes.",
    )
    owner_config_path: str = declare(
        "",
        "ROBOTHOR_OWNER_CONFIG",
        "Explicit override for the operator identity file "
        "robothor.owner_config.load_owner_config() reads when called with no "
        "explicit path. Empty means the hardcoded ~/.robothor/owner.yaml. "
        "Read directly in robothor/settings/sources.py "
        "(owner_config_override_path()), not through this model -- declared "
        "here only so the name is documented and the env-read-site ratchet "
        "sees it as accounted for.",
    )


# ---------------------------------------------------------------------------
# database
# ---------------------------------------------------------------------------


class DatabaseSettings(SettingsGroup):
    """PostgreSQL connection, tenancy and row-level security."""

    host: str = declare(
        "",
        "ROBOTHOR_DB_HOST",
        "PostgreSQL host. An empty value means a Unix socket with peer "
        "authentication, which is the default on a single-box install.",
    )
    port: int = declare(5432, "ROBOTHOR_DB_PORT", "PostgreSQL TCP port.")
    name: str = declare(
        "robothor_memory",
        "ROBOTHOR_DB_NAME",
        "Database holding CRM, memory and engine tables.",
    )
    user: str = declare(
        "",
        "ROBOTHOR_DB_USER",
        "PostgreSQL role. Empty falls back to $USER, then 'robothor'. Must be "
        "a non-superuser for row-level security to actually apply.",
    )
    password: str = declare(
        "",
        "ROBOTHOR_DB_PASSWORD",
        "PostgreSQL password. Unset with a Unix-socket host (peer auth).",
        secret=True,
        bootstrap=True,
    )
    ssl_mode: str = declare(
        "",
        "ROBOTHOR_DB_SSLMODE",
        "libpq sslmode for the connection (disable/allow/prefer/require/"
        "verify-ca/verify-full). Empty leaves libpq's own default.",
    )
    connect_timeout: int = declare(
        5,
        "ROBOTHOR_DB_CONNECT_TIMEOUT",
        "Seconds to wait for a connection before failing, so a wedged "
        "database stalls one call rather than the process.",
    )
    rls_enabled: bool = declare(
        False,
        "ROBOTHOR_RLS_ENABLED",
        "Bind every connection to a tenant so PostgreSQL row-level security "
        "applies. Inert unless the DB user is a non-superuser; federation "
        "refuses to activate a link while it is off.",
    )
    tenant_id: str = declare(
        "",
        "ROBOTHOR_TENANT_ID",
        "The tenant this process operates AS — what the RLS connection binds "
        "to. Must agree with ROBOTHOR_DEFAULT_TENANT or every default-tenant "
        "write is refused by the RLS WITH CHECK and the caller gets None.",
    )
    default_tenant: str = declare(
        "default",
        "ROBOTHOR_DEFAULT_TENANT",
        "The tenant DAL calls tag rows with when the caller names none. Read "
        "at import time into robothor.constants.DEFAULT_TENANT.",
    )
    platform_tenant: str = declare(
        "",
        "ROBOTHOR_PLATFORM_TENANT",
        "Tenant the bridge treats as the platform operator for owner-only "
        "endpoints. Empty means the default tenant.",
    )
    benchmark_tenant: str = declare(
        "",
        "ROBOTHOR_BENCHMARK_TENANT",
        "Tenant benchmark runs are confined to, so a harness can never touch "
        "production CRM rows. Empty means the built-in sandbox tenant.",
    )
    test_db_allow: str = declare(
        "",
        "ROBOTHOR_TEST_DB_ALLOW",
        "Exact database name allowed under pytest besides a *_test database. "
        "The release gate legitimately runs against one; nothing else should.",
    )
    soak_template: str = declare(
        "robothor_test",
        "ROBOTHOR_SOAK_TEMPLATE",
        "Template database the federation soak clones per instance.",
    )
    test_db_dsn: str = declare(
        "",
        "ROBOTHOR_TEST_DB_DSN",
        "Full libpq DSN CI points the suites at. Carries a password, so it is "
        "supplied by the workflow rather than committed anywhere.",
        secret=True,
        bootstrap=True,
    )
    test_admin_dsn: str = declare(
        "",
        "ROBOTHOR_TEST_ADMIN_DSN",
        "Full libpq DSN for the administrative role CI creates and drops test databases with.",
        secret=True,
        bootstrap=True,
    )


# ---------------------------------------------------------------------------
# redis
# ---------------------------------------------------------------------------


class RedisSettings(SettingsGroup):
    """Redis connection and the event-bus streams it carries.

    Every Redis client in the engine, the event bus included, connects with
    these settings. The bus also honours ``REDIS_URL`` as an explicit override:
    set, it wins for the bus alone; unset, the bus composes its URL from host,
    port, db and password here (password percent-encoded).
    """

    host: str = declare("127.0.0.1", "ROBOTHOR_REDIS_HOST", "Redis host.")
    port: int = declare(6379, "ROBOTHOR_REDIS_PORT", "Redis TCP port.")
    db: int = declare(
        0,
        "ROBOTHOR_REDIS_DB",
        "Redis logical database. 0 is production; the test suite pins its own "
        "so a plain pytest run cannot XADD onto live streams.",
    )
    password: str = declare(
        "",
        "ROBOTHOR_REDIS_PASSWORD",
        "Redis password, if the server requires one.",
        secret=True,
        bootstrap=True,
    )
    maxmemory: str = declare(
        "2gb",
        "ROBOTHOR_REDIS_MAXMEMORY",
        "maxmemory the provisioning scripts configure the Redis server with.",
    )
    extra_streams: str = declare(
        "",
        "ROBOTHOR_EXTRA_STREAMS",
        "Comma-separated extra event-bus stream names to create and consume "
        "alongside the built-in ones.",
    )


# ---------------------------------------------------------------------------
# ollama / local models
# ---------------------------------------------------------------------------


class OllamaSettings(SettingsGroup):
    """The local Ollama endpoint and the models served from it."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    url: str = declare(
        "",
        "ROBOTHOR_OLLAMA_URL",
        "Full base URL of the Ollama server. Canonical form; it supersedes "
        "the host/port pair. Empty falls back to host and port.",
        aliases=("OLLAMA_URL",),
    )
    host: str = declare(
        "127.0.0.1",
        "ROBOTHOR_OLLAMA_HOST",
        "Ollama host, used only when no full URL is set.",
    )
    port: int = declare(
        11434,
        "ROBOTHOR_OLLAMA_PORT",
        "Ollama port, used only when no full URL is set.",
    )

    @property
    def base_url(self) -> str:
        """Where Ollama actually is, however this instance said it.

        ``url`` is empty by default and means "fall back to host and port", but
        three callers read it raw -- so `genus init` POSTed its model pull to a
        relative ``/api/pull``, the puller swallowed the failure, and the step
        reported success on an instance with no embedding model. One resolver,
        so there is one answer.
        """
        return str(self.url).rstrip("/") or f"http://{self.host}:{self.port}"

    num_ctx: int = declare(
        0,
        "ROBOTHOR_OLLAMA_NUM_CTX",
        "Per-request context-window clamp sent to Ollama. 0 leaves the "
        "model's own default; a non-positive or non-integer value is ignored "
        "with a warning.",
        restart_required=False,
    )
    embedding_model: str = declare(
        "qwen3-embedding:0.6b",
        "ROBOTHOR_EMBEDDING_MODEL",
        "Model used to embed memory and CRM text for vector search.",
    )
    embedding_protocol: str = declare(
        "auto",
        "ROBOTHOR_EMBEDDING_PROTOCOL",
        "Embedding wire protocol: 'auto' (openai when ROBOTHOR_EMBEDDING_URL is set, "
        "else ollama), 'ollama' (native /api/embed), 'openai' (OpenAI-compatible "
        "/v1/embeddings for vLLM, Infinity, TEI, llama-server, or cloud gateways), or "
        "'litellm' (any LiteLLM embedding provider: Bedrock Titan, Vertex/Gemini, "
        "Cohere, Voyage, Mistral, Azure, etc.).",
        since="unreleased",
    )
    embedding_url: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_URL",
        "Dedicated OpenAI-compatible /v1/embeddings endpoint base URL "
        "(e.g. http://127.0.0.1:8001/v1 or https://embeddings.example.com/v1). "
        "When set, embeddings bypass Ollama /api/embed and the local inference gate. "
        "Non-Ollama backends (e.g. vLLM or TEI) typically expect a HuggingFace-style "
        "model ID in ROBOTHOR_EMBEDDING_MODEL.",
        since="unreleased",
    )
    embedding_api_key: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_API_KEY",
        "Bearer token for the primary OpenAI-compatible /v1/embeddings endpoint. "
        "Resolved vault-first; empty sends no Authorization header. Never sent to "
        "ROBOTHOR_EMBEDDING_FALLBACK_URL.",
        secret=True,
        since="unreleased",
    )
    embedding_vector_space_id: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID",
        "Identifier of the active pgvector embedding space (e.g. qwen3-embedding-0.6b:1024). "
        "Compared against ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID before failover "
        "so vectors from incompatible models are never mixed into the same index.",
        since="unreleased",
    )
    embedding_fallback_url: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_FALLBACK_URL",
        "Optional secondary OpenAI-compatible /v1/embeddings base URL tried when the "
        "primary endpoint fails with a retryable error. Failover is refused unless "
        "both ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID and "
        "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID are non-empty and identical.",
        since="unreleased",
    )
    embedding_fallback_api_key: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_FALLBACK_API_KEY",
        "Bearer token for ROBOTHOR_EMBEDDING_FALLBACK_URL. Resolved vault-first; "
        "empty sends no Authorization header to the fallback endpoint (the primary "
        "ROBOTHOR_EMBEDDING_API_KEY is never forwarded).",
        secret=True,
        since="unreleased",
    )
    embedding_fallback_vector_space_id: str = declare(
        "",
        "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID",
        "Vector space identifier declared by ROBOTHOR_EMBEDDING_FALLBACK_URL. Both "
        "this and ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID must be non-empty and identical "
        "for failover, otherwise VectorSpaceMismatchError is raised.",
        since="unreleased",
    )
    generation_model: str = declare(
        "qwen3:8b",
        "ROBOTHOR_GENERATION_MODEL",
        "Local model used for short generation tasks that never leave the box.",
    )
    reranker_model: str = declare(
        "Qwen3-Reranker-0.6B:F16",
        "ROBOTHOR_RERANKER_MODEL",
        "Cross-encoder that reorders retrieval hits before they reach a prompt.",
    )
    reranker_url: str = declare(
        "",
        "ROBOTHOR_RERANKER_URL",
        "Dedicated batched rerank endpoint base URL (e.g. http://127.0.0.1:8002/v1 "
        "or https://rerank.example.com/v1). When set, reranking scores all head "
        "candidates in one POST and bypasses Ollama /api/generate and the local gate. "
        "Non-Ollama backends (e.g. vLLM or TEI) typically expect a HuggingFace-style "
        "model ID in ROBOTHOR_RERANKER_MODEL.",
        since="unreleased",
    )
    reranker_api_key: str = declare(
        "",
        "ROBOTHOR_RERANKER_API_KEY",
        "Bearer token for an authenticated batched /v1/rerank endpoint. "
        "Resolved vault-first; empty sends no Authorization header.",
        secret=True,
        since="unreleased",
    )
    reranker_protocol: str = declare(
        "",
        "ROBOTHOR_RERANKER_PROTOCOL",
        "Reranker wire protocol: empty (auto: cohere_v1 when ROBOTHOR_RERANKER_URL "
        "is set, else ollama_logprob), cohere_v1 (batched /v1/rerank with probabilities "
        "in [0, 1]), llama_rerank (raw logits deterministically sigmoid-calibrated), "
        "litellm (any LiteLLM reranker: Bedrock Rerank, Cohere, Jina, Together, Voyage), "
        "ollama_logprob, or none (explicit passthrough with zero HTTP calls).",
        since="unreleased",
    )
    vision_model: str = declare(
        "llama3.2-vision:11b",
        "ROBOTHOR_VISION_MODEL",
        "Vision-language model used to describe camera frames and images.",
    )
    vlm_model: str = declare(
        "llama3.2-vision:11b",
        "ROBOTHOR_VLM_MODEL",
        "Vision-language model the vision service loads for scene captioning.",
    )
    face_model: str = declare(
        "buffalo_l",
        "ROBOTHOR_FACE_MODEL",
        "InsightFace model pack used for face detection and enrolment.",
    )
    yolo_model: str = declare(
        "yolov8n",
        "ROBOTHOR_YOLO_MODEL",
        "YOLO weights the vision service runs object detection with.",
    )


# ---------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------


class ProviderSettings(SettingsGroup):
    """Cloud model routing, budgets and the failure controls around them."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    openrouter_api_base: str = declare(
        "",
        "OPENROUTER_API_BASE",
        "OpenAI-compatible endpoint every `openrouter/*` model is dialled at, "
        "instead of https://openrouter.ai/api/v1. Point it at a corporate "
        "gateway, a recording proxy, or the acceptance gate's mock server. "
        "Declared here so the knob is documented and inventoried, but litellm "
        "reads the ENVIRONMENT VARIABLE itself -- setting this key in "
        "config.yaml alone changes nothing.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    memory_generation_provider: str = declare(
        "ollama",
        "ROBOTHOR_MEMORY_GENERATION_PROVIDER",
        "Provider for memory generation (fact extraction, episode summaries, "
        "insight discovery, consolidation): 'ollama' (local default), "
        "'openrouter', 'litellm', or 'openai_compat' (custom OpenAI-compatible "
        "endpoint configured via ROBOTHOR_MEMORY_GENERATION_BASE_URL).",
        restart_required=False,
        restart_units=(),
        since="legacy",
    )
    memory_generation_remote_model: str = declare(
        "",
        "ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL",
        "Model identifier sent to the remote or OpenAI-compatible memory "
        "generation provider. Empty uses the provider default (or "
        "ROBOTHOR_GENERATION_MODEL for openai_compat).",
        restart_required=False,
        restart_units=(),
        since="legacy",
    )
    memory_generation_base_url: str = declare(
        "",
        "ROBOTHOR_MEMORY_GENERATION_BASE_URL",
        "Optional custom OpenAI-compatible base URL for memory generation "
        "(for example http://127.0.0.1:8000/v1 for local vLLM/SGLang/"
        "llama-server or https://tokens.example.com/v1 for a self-hosted "
        "cloud GPU gateway). When set with provider unset or 'openai_compat', "
        "memory generation dispatches to {base_url}/chat/completions.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    memory_generation_api_key_env: str = declare(
        "",
        "ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV",
        "Optional environment variable name holding the Bearer credential "
        "for the custom OpenAI-compatible memory generation endpoint, "
        "resolved through the shared KeyPool. Use a dedicated env var "
        "(for example MEMORY_GATEWAY_API_KEY) rather than an engine-shared "
        "provider key like OPENAI_API_KEY so auth failures can rotate spares "
        "without affecting engine providers. Empty means an unauthenticated "
        "endpoint such as a local loopback server.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    memory_generation_min_interval_s: float = declare(
        1.5,
        "ROBOTHOR_MEMORY_GENERATION_MIN_INTERVAL_S",
        "Minimum interval in seconds between remote memory generation calls "
        "to smooth nightly batches under provider rate limits (0 disables).",
        restart_required=False,
        restart_units=(),
        since="legacy",
    )
    memory_generation_reasoning_effort: str = declare(
        "",
        "ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT",
        "Optional reasoning effort ('none', 'minimal', 'low', 'medium', 'high') sent on "
        "OpenAI-compatible memory generation requests. When set, omits "
        "chat_template_kwargs.enable_thinking=False and adds thinking "
        "headroom so always-thinking endpoints do not truncate JSON.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    last_resort_model: str = declare(
        "",
        "ROBOTHOR_LAST_RESORT_MODEL",
        "Model appended to every agent's fallback chain so a run always has "
        "somewhere to land when the cloud providers are down. Manifest "
        "validation checks each chain ends here.",
    )
    inference_profile: str = declare(
        "",
        "ROBOTHOR_INFERENCE_PROFILE",
        "Deployment inference topology: 'cloud' (no local GPU/Ollama probes), "
        "'hybrid' (local primary with thermal/queue spillover to cloud), "
        "'local' (air-gapped local only, never spills to cloud), or empty for "
        "auto-detection.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    inference_endpoints: str = declare(
        "",
        "ROBOTHOR_INFERENCE_ENDPOINTS",
        "Declarative multi-protocol inference endpoint registry (openai, anthropic, "
        "ollama, gemini, or litellm) as a JSON string or path to a YAML/JSON file. "
        "Models are addressed as endpoint/<endpoint_id>/<model_name>.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    vision_url: str = declare(
        "",
        "ROBOTHOR_VISION_URL",
        "Optional OpenAI-compatible /v1 base URL for multimodal vision calls "
        "(vLLM, SGLang, llama-server, or a cloud gateway). When set, vision "
        "requests use OpenAI image_url payloads instead of Ollama /api/chat.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    vision_api_key: str = declare(
        "",
        "ROBOTHOR_VISION_API_KEY",
        "Optional bearer API key for ROBOTHOR_VISION_URL when the vision "
        "endpoint requires authentication.",
        secret=True,
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    thermal_cache_ttl_s: float = declare(
        5.0,
        "ROBOTHOR_THERMAL_CACHE_TTL_S",
        "Seconds the local inference gate caches thermal sensor readings "
        "between sysfs polls. Set to 0 to bypass caching.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    anthropic_cache_ttl: str = declare(
        "",
        "ROBOTHOR_ANTHROPIC_CACHE_TTL",
        "Optional TTL for Anthropic prompt-cache breakpoints ('1h' for extended "
        "1-hour ephemeral cache; leave empty for the default 5-minute TTL).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    runaway_cost_usd: float = declare(
        25.0,
        "ROBOTHOR_RUNAWAY_COST_USD",
        "Emergency per-run USD spend circuit-breaker. Stops a single runaway "
        "run cleanly with a critical alert once its cost reaches this ceiling "
        "(0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    hourly_cost_cap_usd: float = declare(
        5.0,
        "ROBOTHOR_HOURLY_COST_CAP_USD",
        "Fleet-wide spend per rolling hour that is reported, checked when fleet "
        "admission is on. A scheduled run admitted past it carries a budget_stop "
        "step (mode observe) and a warning alert is raised; the cap never defers "
        "or stops a run. 0 turns the report off.",
        restart_required=False,
    )
    daily_cost_cap_usd: float = declare(
        0.0,
        "ROBOTHOR_DAILY_COST_CAP_USD",
        "Fleet-wide rolling 24-hour USD spend ceiling enforced by the spend "
        "velocity circuit-breaker once configured (0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_hourly_cost_cap_usd: float = declare(
        0.0,
        "ROBOTHOR_AGENT_HOURLY_COST_CAP_USD",
        "Per-agent rolling 1-hour USD spend ceiling enforced by the spend "
        "velocity circuit-breaker once configured (0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    runaway_hard_cap_tokens: int = declare(
        0,
        "ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS",
        "Optional per-run token ceiling (input plus output; 0 disables, disabled "
        "by default). When set to a positive integer, stops a run that reaches it "
        "with a budget_stop step (mode enforce), budget_exhausted, and a critical "
        "alert. The engine takes the number from the environment variable.",
    )
    model_breaker_threshold: int = declare(
        3,
        "ROBOTHOR_MODEL_BREAKER_THRESHOLD",
        "Consecutive provider failures on one model before the circuit "
        "breaker opens and traffic moves to the fallback chain.",
    )
    model_breaker_cooldown: int = declare(
        600,
        "ROBOTHOR_MODEL_BREAKER_COOLDOWN",
        "Seconds an opened model breaker stays open before a trial request.",
    )
    model_breaker_alert_dedup: int = declare(
        21600,
        "ROBOTHOR_MODEL_BREAKER_ALERT_DEDUP",
        "Seconds between repeat alerts for the same tripped model.",
    )
    periodic_quota_cooldown_seconds: int = declare(
        21600,
        "ROBOTHOR_PERIODIC_QUOTA_COOLDOWN_SECONDS",
        "How long a credential that hit a periodic (daily/weekly) quota stays "
        "parked. Too short and a WEEKLY cap is retried every few minutes for "
        "days, which is how one capped key stalled the whole fleet.",
    )
    compaction_protect_first_n: int = declare(
        3,
        "ROBOTHOR_COMPACTION_PROTECT_FIRST_N",
        "How many messages at the head of a conversation compaction may never "
        "summarise away. The statement of the task lives there, and a run that "
        "loses it invents the shape of its own output.",
        restart_required=False,
        since="unreleased",
    )
    compaction_min_gap_iterations: int = declare(
        3,
        "ROBOTHOR_COMPACTION_MIN_GAP_ITERATIONS",
        "The fewest agent-loop iterations between two compactions of one run. A context that grows by one tool "
        "result must not be summarised again on the next iteration; the hard "
        "context ceiling is still enforced every iteration.",
        restart_required=False,
        since="unreleased",
    )
    compaction_trigger_tokens: int = declare(
        80000,
        "ROBOTHOR_COMPACTION_TRIGGER_TOKENS",
        "Absolute prompt-token budget above which a run compacts its context.",
        restart_required=False,
    )
    deferred_tools_threshold: int = declare(
        40,
        "ROBOTHOR_DEFERRED_TOOLS_THRESHOLD",
        "Number of tools above which schemas are deferred behind tool search "
        "rather than sent in full on every request.",
        restart_required=False,
    )
    deferred_tools_recent_runs: int = declare(
        10,
        "ROBOTHOR_DEFERRED_TOOLS_RECENT_RUNS",
        "How many of an agent's latest runs seed the tools it is always shown "
        "when its schemas are deferred: the tools it called in them join the "
        "core set. 0 keeps the core to the platform's fixed list.",
        restart_required=False,
        since="unreleased",
    )
    real_tokenizer_enabled: bool = declare(
        False,
        "ROBOTHOR_REAL_TOKENIZER_ENABLED",
        "Count context with litellm's real tokenizer instead of the cheap "
        "character estimate. More accurate, measurably slower.",
    )
    eager_tool_compression: bool = declare(
        False,
        "ROBOTHOR_EAGER_TOOL_COMPRESSION",
        "Fleet default for compressing tool results as soon as they land "
        "rather than at the next compaction. A manifest setting wins over it.",
    )
    vision_remote_model: str = declare(
        "",
        "ROBOTHOR_VISION_REMOTE_MODEL",
        "Vision-capable provider model `analyze_image` sends images to, and "
        "`analyze_pdf` sends scanned pages to, instead of the local Ollama "
        "VLM (ROBOTHOR_VISION_MODEL). Set it where there is no local vision model -- a container, a cloud "
        "deployment, the benchmark sandbox. The model must be DECLARED "
        "`accepts_images=True` in the engine's model registry -- a model the "
        "registry declares text-only AND a model it has never heard of are "
        "both refused rather than dialled, because a provider answers an "
        "image block from an unsupported model with a 404 per image. When a "
        "local vision model is configured it answers instead, and the result "
        "says so; when it is not, the call refuses and names the model.",
        restart_required=False,
        since="unreleased",
    )
    vision_look_timeout: float = declare(
        45.0,
        "ROBOTHOR_VISION_LOOK_TIMEOUT",
        "Seconds ONE rung of `view_image`'s fallback ladder gets when the "
        "agent's own model cannot accept images. It applies to the local VLM "
        "and to the remote vision model separately, so two rungs plus "
        "overhead must fit inside the agent's `tool_timeout_seconds` (120 by "
        "default) -- otherwise a local model that is slow rather than absent "
        "burns the whole tool budget and the remote rung is never reached, "
        "which is the failure the ladder exists to prevent. Raise it only "
        "alongside the agent's tool timeout. The batch tool has its own "
        "budget in ROBOTHOR_VISION_BATCH_TIMEOUT, which is amortised over a "
        "fan-out and so is longer.",
        restart_required=False,
        since="unreleased",
    )
    vision_batch_concurrency: int = declare(
        4,
        "ROBOTHOR_VISION_BATCH_CONCURRENCY",
        "Ceiling on the vision calls `analyze_image` keeps in flight at once. "
        "An agent may ask for fewer and never for more, so an operator on a "
        "single-GPU box can hold it at 1 or 2 without an agent overruling "
        "them. Four is what one local VLM serves without queueing into its own "
        "timeout; a remote backend takes more, up to the platform's own 16.",
        restart_required=False,
        since="unreleased",
    )
    vision_batch_timeout: float = declare(
        90.0,
        "ROBOTHOR_VISION_BATCH_TIMEOUT",
        "Seconds one image gets inside an `analyze_image` batch before it is "
        "marked timed out. The batch keeps going -- a slow image fails alone.",
        restart_required=False,
        since="unreleased",
    )
    vision_batch_max_chars: int = declare(
        3500,
        "ROBOTHOR_VISION_BATCH_MAX_CHARS",
        "How much of an `analyze_image` result comes back inline. Past it the "
        "full per-image table is written to a JSON file under "
        "<workspace>/.robothor/analyze_image/ and the result carries the path, "
        "the first rows and the totals. The default sits just under the "
        "4000-character cap the step writer truncates a tool result at, so "
        "what the agent reads is also what the run record keeps -- and a "
        "larger value is clamped back to 3800 for that reason, rather than "
        "silently flattening the run's per-image record. 0 or less means the "
        "default; there is no way to turn the bound off, because the result it "
        "bounds reached 108,000 tokens in one message before it existed.",
        restart_required=False,
        since="unreleased",
    )
    vision_batch_retention_days: int = declare(
        7,
        "ROBOTHOR_VISION_BATCH_RETENTION_DAYS",
        "How long a spilled `analyze_image` table is kept in "
        "<workspace>/.robothor/analyze_image/ before the daily retention sweep "
        "deletes it. Short by default: these are working files an agent reads "
        "in the run that wrote them, not the operator's own data. 0 disables "
        "the prune rather than deleting everything.",
        restart_required=False,
        since="unreleased",
    )
    vision_batch_deadline: float = declare(
        600.0,
        "ROBOTHOR_VISION_BATCH_DEADLINE",
        "Seconds one whole `analyze_image` call gets. Images not reached by "
        "then come back as errors rather than answers. Without it a backend "
        "that hangs for EVERY image would hold a single tool call open for "
        "the per-image timeout times 200 divided by the concurrency.",
        restart_required=False,
        since="unreleased",
    )
    rlm_root_model: str = declare(
        "openrouter/anthropic/claude-sonnet-4.6",
        "ROBOTHOR_RLM_ROOT_MODEL",
        "Model the recursive language model tool runs its root call on.",
    )
    rlm_sub_model: str = declare(
        "openrouter/anthropic/claude-haiku-4.5",
        "ROBOTHOR_RLM_SUB_MODEL",
        "Model the recursive language model tool runs child calls on.",
    )
    rlm_max_budget: float = declare(
        2.0,
        "ROBOTHOR_RLM_MAX_BUDGET",
        "USD ceiling for a single recursive language model invocation.",
    )
    rlm_max_timeout: int = declare(
        240,
        "ROBOTHOR_RLM_MAX_TIMEOUT",
        "Wall-clock seconds a single recursive language model call may take.",
    )
    rlm_max_iterations: int = declare(
        30,
        "ROBOTHOR_RLM_MAX_ITERATIONS",
        "Tool-call iterations allowed inside one recursive language model run.",
    )
    rlm_max_depth: int = declare(
        1,
        "ROBOTHOR_RLM_MAX_DEPTH",
        "How deep the recursive language model may nest sub-calls.",
    )


# ---------------------------------------------------------------------------
# engine
# ---------------------------------------------------------------------------


class EngineSettings(SettingsGroup):
    """The agent execution layer: bind address, concurrency, pacing, sandbox."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    host: str = declare(
        "127.0.0.1",
        "ROBOTHOR_ENGINE_HOST",
        "Address the engine's HTTP surface binds to. Loopback by default; the "
        "auth guard refuses the insecure dev mode on any other address.",
    )
    port: int = declare(18800, "ROBOTHOR_ENGINE_PORT", "Engine HTTP port.")
    stuck_loop_threshold: int = declare(
        5,
        "ROBOTHOR_STUCK_LOOP_THRESHOLD",
        "Consecutive identical (tool, arguments, result) calls with zero state "
        "progress before the stuck-loop circuit-breaker stops the run (0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_consecutive_errors: int = declare(
        5,
        "ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS",
        "Consecutive failed or timed-out runs for an agent or workflow scope "
        "before the error circuit-breaker opens (0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_identical_errors: int = declare(
        3,
        "ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS",
        "Consecutive failures with the same normalized error signature for a "
        "scope before the error circuit-breaker opens early (0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_error_rate: float = declare(
        0.60,
        "ROBOTHOR_AGENT_BREAKER_ERROR_RATE",
        "Rolling-window failure ratio (0.0 to 1.0) at which the agent error "
        "circuit-breaker opens once minimum samples are reached (0.0 disables).",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_min_samples: int = declare(
        5,
        "ROBOTHOR_AGENT_BREAKER_MIN_SAMPLES",
        "Minimum runs inside the rolling window before the error-rate ratio can "
        "trip the agent error circuit-breaker.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_window_seconds: int = declare(
        3600,
        "ROBOTHOR_AGENT_BREAKER_WINDOW_SECONDS",
        "Rolling window length in seconds for agent error-rate circuit-breaker evaluation.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    agent_breaker_cooldown_seconds: int = declare(
        900,
        "ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS",
        "Seconds an automatically opened agent error circuit-breaker stays open "
        "before transitioning to half-open for a single probe run.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    event_consumer_group: str = declare(
        "engine",
        "GENUS_EVENT_CONSUMER_GROUP",
        "Redis consumer group this engine reads the event streams with. Redis "
        "hands each event to one reader per group, so every engine sharing a "
        "Redis needs a group of its own. The root tenant's engine keeps "
        "'engine' so its stream offsets survive upgrades; each child-tenant "
        "engine needs its own, e.g. 'engine-<tenant>', set by its deployment. "
        "An engine on any other group ignores events that carry no tenant. The "
        "root group is only ever read by a root tenant (one with no parent in "
        "crm_tenants); a child engine on it stops reading and logs an error "
        "naming this setting.",
        aliases=("ROBOTHOR_EVENT_CONSUMER_GROUP",),
        since="unreleased",
    )
    url: str = declare(
        "http://127.0.0.1:18800",
        "ROBOTHOR_ENGINE_URL",
        "Base URL the dashboard's server-side client and the bridge call the engine on.",
    )
    webhooks_config: str = declare(
        "",
        "ROBOTHOR_WEBHOOKS_CONFIG",
        "Where the webhook ingress reads its channels: a YAML file (its sibling "
        "<stem>.d/ drop-ins are merged after it), or a directory holding "
        "webhooks.yaml and webhooks.d/. Read by the engine and by the standalone "
        "receiver (python -m robothor.engine.hooks_server). Empty means "
        "<workspace>/docs/webhooks.yaml.",
        since="unreleased",
    )
    hooks_host: str = declare(
        "0.0.0.0",  # noqa: S104 -- the receiver exists to take external deliveries
        "ROBOTHOR_HOOKS_HOST",
        "Address the standalone webhook receiver binds to. All interfaces by "
        "default: it serves only the signed webhook POST and two probes, and "
        "exists to be reached from outside.",
        restart_units=(),
        since="unreleased",
    )
    hooks_port: int = declare(
        18801,
        "ROBOTHOR_HOOKS_PORT",
        "Port the standalone webhook receiver (python -m robothor.engine.hooks_server) listens on.",
        restart_units=(),
        since="unreleased",
    )
    max_concurrent_agents: int = declare(
        3,
        "ROBOTHOR_MAX_CONCURRENT_AGENTS",
        "How many agent runs may execute at once.",
        restart_required=False,
    )
    max_concurrent_interactive: int = declare(
        0,
        "ROBOTHOR_MAX_CONCURRENT_INTERACTIVE",
        "How many interactive runs (Telegram, webchat, Slack, plugin channels, "
        "IDE, CLI) may execute at once. 0, the default, is uncapped: interactive "
        "turns are never queued. A cap queues a turn with no deadline while others "
        "hold the slots, including runs waiting on ask_user. Read at the first run.",
        since="unreleased",
    )
    max_concurrent_background: int = declare(
        2,
        "ROBOTHOR_MAX_CONCURRENT_BACKGROUND",
        "How many background runs (cron, hooks, workflows, everything without a "
        "person waiting) may execute at once. "
        "Never below 1: 0 is read as 1, not as uncapped. A cron run or workflow "
        "takes its slot before its own timeout starts, so time queued is not "
        "counted against it. Read at the first run.",
        since="unreleased",
    )
    lane_background_yield_ms: int = declare(
        200,
        "ROBOTHOR_LANE_BACKGROUND_YIELD_MS",
        "How long a background run asking for a slot holds back while an "
        "interactive run is waiting for one. 0 disables the yield.",
        since="unreleased",
    )
    lane_hooks_limit: int = declare(
        8,
        "ROBOTHOR_LANE_HOOKS_LIMIT",
        "How many runs of concurrent hook workflows (a hook trigger with "
        "`concurrent: true`) may execute at once. They have their own lane, so "
        "overlapping events neither queue behind background runs nor take "
        "their slots. Never below 1. Read at the first run.",
        since="unreleased",
    )
    max_iterations: int = declare(
        20,
        "ROBOTHOR_MAX_ITERATIONS",
        "Default ceiling on tool-call iterations within one agent run.",
        restart_required=False,
    )
    max_concurrent_spawns: int = declare(
        10,
        "ROBOTHOR_MAX_CONCURRENT_SPAWNS",
        "How many sub-agent spawns may be in flight at once.",
        restart_required=False,
    )
    parallel_tool_calls: int = declare(
        4,
        "ROBOTHOR_PARALLEL_TOOL_CALLS",
        "How many of ONE turn's tool calls run at the same time. Only calls "
        "the platform has classified read-only are ever grouped, and the "
        "first call that is not -- a write, `exec`, `execute_code`, a "
        "`send_*`/`spawn_*`, or anything under this agent's "
        "`human_approval_tools` -- runs alone and forces the rest of that turn "
        "sequential in the model's order. 1 restores fully sequential "
        "execution; the platform ceiling is 16.",
        restart_required=False,
        since="unreleased",
    )
    execute_code_max_calls: int = declare(
        200,
        "ROBOTHOR_EXECUTE_CODE_MAX_CALLS",
        "How many tools one `execute_code` snippet may call through "
        "`genus_tools` before the proxy refuses the rest. Every proxied call "
        "still passes the same admission gates a direct call does; this bounds "
        "a runaway loop, not what the code is allowed to reach.",
        restart_required=False,
        since="unreleased",
    )
    execute_code_max_approvals: int = declare(
        1,
        "ROBOTHOR_EXECUTE_CODE_MAX_APPROVALS",
        "How many human-approval escalations ONE `execute_code` snippet may "
        "raise. A proxied call passes the same approval gate a turn's call "
        "does -- a snippet can never bypass one -- so without a cap a loop "
        "could queue one prompt per proxied call at the operator, each holding "
        "the engine for `human_approval_timeout`. Counted as requests, not "
        "grants: a refused prompt cost the same attention. 0 refuses them all "
        "and tells the agent to call the tool from a turn instead.",
        restart_required=False,
        since="unreleased",
    )
    execute_code_timeout: int = declare(
        300,
        "ROBOTHOR_EXECUTE_CODE_TIMEOUT",
        "Wall-clock seconds one `execute_code` snippet gets. The agent may ask "
        "for less and never for more, and the run's own remaining budget still "
        "clamps it. On expiry the snippet's process group is killed, along with "
        "every descendant the engine has seen it start. A snippet can DEFEAT "
        "both deliberately -- a child started in its own session, then "
        "`os._exit` to skip the snippet's own cleanup -- so this is a budget "
        "for honest work, not a containment boundary for hostile code. Only a "
        "delegated cgroup (`Delegate=yes` on the engine's unit) would close "
        "that; until then, grant `execute_code` to agents you would grant "
        "`exec`.",
        restart_required=False,
        since="unreleased",
    )
    execute_code_max_output: int = declare(
        50_000,
        "ROBOTHOR_EXECUTE_CODE_MAX_OUTPUT",
        "Characters of a snippet's stdout that reach the model. Past this the "
        "output is cut with a marker saying how much was cut, and the FULL "
        "text is written to a file under the workspace whose path comes back "
        "in the result -- truncation becomes pagination rather than invisible "
        "data loss.",
        restart_required=False,
        since="unreleased",
    )
    exec_spill_max_bytes: int = declare(
        8_388_608,
        "ROBOTHOR_EXEC_SPILL_MAX_BYTES",
        "Largest `exec` spill file, in bytes (default 8 MiB). A command whose "
        "output is bigger has its spill cut at this size with a marker saying "
        "so, and the result says how much the file holds. Before the spill "
        "existed nothing from a command reached the disk at all, so a single "
        "`exec` under the 900-second ceiling could otherwise fill the "
        "workspace. A spill is also refused outright when writing it would "
        "leave the filesystem with less than 64 MiB free.",
        restart_required=False,
        since="unreleased",
    )
    run_budget_seconds: int = declare(
        0,
        "ROBOTHOR_RUN_BUDGET_SECONDS",
        "Wall-clock seconds one run gets, imposed from outside the engine -- "
        "by a harness, an orchestrator or a queue that will itself act when "
        "the clock runs out. Taken EXACTLY: unlike an agent's own "
        "`timeout_seconds` it is never scaled by the model's tempo, because "
        "whoever set it is counting the same seconds. It also caps the stall "
        "watchdog, so the engine and the imposer cannot disagree about when "
        "the run is over. 0 means nobody imposed one and each agent's "
        "manifest decides.",
        restart_required=False,
        since="unreleased",
    )
    run_wrapup_fraction: float = declare(
        0.90,
        "ROBOTHOR_RUN_WRAPUP_FRACTION",
        "How far into its wall-clock budget a run switches from working to "
        "SAVING. Past this point the agent keeps only the tools that write "
        "the deliverable and read it back, is told how many seconds remain, "
        "and is asked to write its best current answer to the path the task "
        "named. Clamped to 0.5-1.0; only acts under "
        "`ROBOTHOR_STEP_EFFICIENCY_MODE=enforce`.",
        restart_required=False,
        since="unreleased",
    )
    run_budget_grace_seconds: int = declare(
        20,
        "ROBOTHOR_RUN_BUDGET_GRACE_SECONDS",
        "How long a model call already in flight when the budget expires may "
        "still take before it is cancelled. A grace, not an extension: at the "
        "end of it the call is cancelled and the run finishes with whatever "
        "is on disk. Keep it well under the margin whatever kills the run "
        "from outside allows.",
        restart_required=False,
        since="unreleased",
    )
    max_spawn_batch: int = declare(
        10,
        "ROBOTHOR_MAX_SPAWN_BATCH",
        "Largest number of sub-agents one parent may spawn in a single batch.",
        restart_required=False,
    )
    max_wallclock_seconds: int = declare(
        0,
        "ROBOTHOR_MAX_WALLCLOCK_SECONDS",
        "Hard wall-clock ceiling for one run before the stall watchdog ends "
        "it. 0 disables the ceiling.",
        restart_required=False,
    )
    min_agent_count: int = declare(
        1,
        "ROBOTHOR_MIN_AGENT_COUNT",
        "Fewest loaded agents the fleet guard accepts before /ready reports "
        "unhealthy — the tripwire for a manifest directory that went missing.",
    )
    required_agent_ids: str = declare(
        "",
        "ROBOTHOR_REQUIRED_AGENT_IDS",
        "Comma-separated agent ids that must be loaded, or /ready returns 503. "
        "Names a broken manifest instead of letting the fleet run short.",
    )
    allow_empty_fleet: bool = declare(
        True,
        "ROBOTHOR_ALLOW_EMPTY_FLEET",
        "Let the engine start with no agent manifests at all. True suits a "
        "fresh install; false makes an emptied manifest directory fatal.",
    )
    default_chat_agent: str = declare(
        "main",
        "ROBOTHOR_DEFAULT_CHAT_AGENT",
        "Agent an inbound chat is routed to when nothing names one.",
    )
    main_session_key: str = declare(
        "agent:main:primary",
        "ROBOTHOR_MAIN_SESSION_KEY",
        "Session key of the operator's primary conversation, which channel "
        "deliveries are dual-written into.",
    )
    timezone: str = declare(
        "America/New_York",
        "ROBOTHOR_TIMEZONE",
        "IANA timezone schedules and human-facing timestamps are rendered in.",
    )
    operator_name: str = declare(
        "",
        "ROBOTHOR_OPERATOR_NAME",
        "Display name the engine uses for the operator in prompts. Prefer "
        "~/.robothor/owner.yaml, which is the canonical identity source.",
    )
    execution_mode: str = declare(
        "auto",
        "ROBOTHOR_EXECUTION_MODE",
        "Which tier runs agents: auto, cloud, or local. 'local' switches the "
        "budgets as well as the model — cloud-era wall-clock budgets were 78% "
        "of local-tier failures.",
    )
    local_max_concurrent: int = declare(
        0,
        "ROBOTHOR_LOCAL_MAX_CONCURRENT",
        "Concurrency ceiling while on the local tier. 0 lets the host profile "
        "derive one from VRAM and core count.",
        restart_required=False,
    )
    local_gate_wait_seconds: int = declare(
        120,
        "ROBOTHOR_LOCAL_GATE_WAIT_SECONDS",
        "How long a local-tier run waits for a GPU slot before giving up.",
        restart_required=False,
    )
    local_pace_all_c: int = declare(
        85,
        "ROBOTHOR_LOCAL_PACE_ALL_C",
        "GPU temperature (C) at which all local work is paced down.",
        restart_required=False,
    )
    local_pace_background_c: int = declare(
        80,
        "ROBOTHOR_LOCAL_PACE_BACKGROUND_C",
        "GPU temperature (C) at which background local work is paced down.",
        restart_required=False,
    )
    local_pace_resume_c: int = declare(
        75,
        "ROBOTHOR_LOCAL_PACE_RESUME_C",
        "GPU temperature (C) local work resumes full pace below.",
        restart_required=False,
    )
    reserved_interactive_slots: int = declare(
        1,
        "ROBOTHOR_RESERVED_INTERACTIVE_SLOTS",
        "Concurrency slots held back for interactive chat so background work "
        "cannot starve the operator's own conversation.",
        restart_required=False,
    )
    resume_in_flight: bool = declare(
        False,
        "ROBOTHOR_RESUME_IN_FLIGHT",
        "Resume runs that were in flight when the engine restarted. Verify it "
        "from a recovered run, never from the log line it prints itself.",
    )
    daemon_start_ts: str = declare(
        "",
        "ROBOTHOR_DAEMON_START_TS",
        "ISO timestamp the daemon sets on itself at boot and child processes "
        "read to report uptime. Set by the engine, not by an operator.",
    )
    log_format: str = declare(
        "",
        "ROBOTHOR_LOG_FORMAT",
        "'json' or 'console'. An explicit value always wins; empty picks json "
        "under systemd and console on a terminal.",
    )
    alert_selftest: bool = declare(
        False,
        "ROBOTHOR_ALERT_SELFTEST",
        "Fire one info-level alert shortly after boot to prove the alert path "
        "delivers. Leave off outside a delivery test.",
    )
    alert_webhook_url: str = declare(
        "",
        "ROBOTHOR_ALERT_WEBHOOK_URL",
        "Webhook alerts are POSTed to. Empty skips webhook delivery entirely. "
        "Held as a secret: these URLs routinely carry the bearer token in the "
        "path or the query string.",
        secret=True,
    )
    alert_fallback_channels: str = declare(
        "",
        "ROBOTHOR_ALERT_FALLBACK_CHANNELS",
        "Ordered, comma-separated <channel>:<target> entries a critical alert is "
        "delivered through when the primary pager (Telegram) is not configured or "
        "fails, for example 'email:ops@example.com,slack:C0123456'. Any channel "
        "`genus channel list` shows can be named; the first that delivers ends "
        "the attempt. Start an entry with + to send to it as well as the one "
        "before it: 'email:a@example.com,+email:b@example.com'. Empty means no fallback, which `genus doctor` reports when "
        "the primary cannot deliver either.",
        since="unreleased",
    )
    alert_cooldown_seconds: int = declare(
        3600,
        "ROBOTHOR_ALERT_COOLDOWN_SECONDS",
        "Minimum seconds between repeats of the same alert: per unit for the "
        "unit-failure sender, per alert id for an engine alert raised with one.",
    )
    alert_spool_cap: int = declare(
        50,
        "ROBOTHOR_ALERT_SPOOL_CAP",
        "Most alerts held on the retry spool; beyond it the oldest are dropped.",
    )
    alert_spool_max_age_seconds: int = declare(
        86400,
        "ROBOTHOR_ALERT_SPOOL_MAX_AGE_SECONDS",
        "Age at which a spooled alert is discarded rather than delivered late.",
    )
    alert_spool_max_attempts: int = declare(
        48,
        "ROBOTHOR_ALERT_SPOOL_MAX_ATTEMPTS",
        "Delivery attempts for one spooled alert before it is given up on.",
    )
    manifest_alert_dedup: int = declare(
        3600,
        "ROBOTHOR_MANIFEST_ALERT_DEDUP",
        "Seconds between repeat alerts about the same broken manifest.",
    )
    sandbox_binary: str = declare(
        "",
        "ROBOTHOR_SANDBOX_BINARY",
        "Container runtime used for sandboxed exec. Empty prefers rootless podman, then docker.",
    )
    sandbox_image: str = declare(
        "robothor-sandbox:latest",
        "ROBOTHOR_SANDBOX_IMAGE",
        "Image sandboxed exec runs agent commands inside.",
    )
    sandbox_network: str = declare(
        "none",
        "ROBOTHOR_SANDBOX_NETWORK",
        "Container network for sandboxed exec. 'none' is the default; only "
        "'bridge' gives sandboxed commands network access.",
    )
    sandbox_default_mode: str = declare(
        "",
        "ROBOTHOR_SANDBOX_DEFAULT_MODE",
        "Fleet default sandbox mode for agents whose manifest names none. "
        "Empty leaves exec unrouted, which is sandboxing in name only.",
        governed=True,
    )
    sandbox_start_retries: int = declare(
        1,
        "ROBOTHOR_SANDBOX_START_RETRIES",
        "Retries when the sandbox container fails to start.",
    )
    sandbox_start_retry_seconds: int = declare(
        3,
        "ROBOTHOR_SANDBOX_START_RETRY_SECONDS",
        "Seconds between sandbox container start retries.",
    )
    memory_ttl_hours: int = declare(
        48,
        "ROBOTHOR_MEMORY_TTL_HOURS",
        "How long short-term memory rows survive before decay considers them.",
    )
    memory_block_max_chars: int = declare(
        5000,
        "ROBOTHOR_MEMORY_BLOCK_MAX_CHARS",
        "Character ceiling on one agent memory block before it is compacted.",
    )
    recall_context_chars: int = declare(
        4000,
        "ROBOTHOR_MEMORY_RECALL_CONTEXT_CHARS",
        "Characters of memory text one recall returns: the search_memory tool, the "
        "routed recall and MCP search_memory pack their rows into it, best first. "
        "Read once per process.",
        restart_units=("robothor-engine", "robothor-bridge"),
        since="unreleased",
    )
    importance_threshold: float = declare(
        0.3,
        "ROBOTHOR_IMPORTANCE_THRESHOLD",
        "Minimum importance score for an extracted fact to be stored.",
    )
    autodream_unload_below_gb: float = declare(
        24.0,
        "ROBOTHOR_AUTODREAM_UNLOAD_BELOW_GB",
        "Free VRAM (GiB) below which the autodream pass unloads local models "
        "rather than competing with live agent work.",
    )
    workflow_streak_window_days: int = declare(
        14,
        "ROBOTHOR_WORKFLOW_STREAK_WINDOW_DAYS",
        "Window the workflow detector counts repeated action streaks over "
        "when proposing a new workflow.",
    )
    trajectory_sample: float = declare(
        0.0,
        "ROBOTHOR_TRAJECTORY_SAMPLE",
        "Fraction of runs (0.0-1.0) whose full trajectory is recorded for "
        "later analysis. Clamped into range.",
        restart_required=False,
    )
    record_assistant_turns: bool = declare(
        False,
        "ROBOTHOR_RECORD_ASSISTANT_TURNS",
        "Persist assistant turns into the session transcript as well as user "
        "turns. Larger transcripts, fuller replay.",
    )
    buddy_grader_dryrun: bool = declare(
        False,
        "ROBOTHOR_BUDDY_GRADER_DRYRUN",
        "Run the verification grader without writing its verdicts, for "
        "checking a grading change against live runs.",
    )
    rip_1_agents: str = declare(
        "",
        "ROBOTHOR_RIP_1_AGENTS",
        "Comma-separated soak allowlist for the background-review rip: when "
        "set, only these agents take the new path.",
    )
    web_fetch_user_agent: str = declare(
        "",
        "ROBOTHOR_WEB_FETCH_USER_AGENT",
        "User-Agent web_fetch sends. Empty uses the built-in string; set it "
        "when a site blocks the default.",
        restart_required=False,
    )
    web_render_sandbox_helper: str = declare(
        "",
        "ROBOTHOR_WEB_RENDER_SANDBOX_HELPER",
        "Optional trusted Chromium setuid sandbox helper for web_render on hosts "
        "that restrict unprivileged user namespaces. Empty uses Chromium's "
        "default sandbox setup; rendering never disables the sandbox.",
    )
    sales_gmail_tenant_id: str = declare(
        "",
        "ROBOTHOR_SALES_GMAIL_TENANT_ID",
        "The one tenant the host's Google Workspace connection is bound to for "
        "native sales delivery. There is no default and no cross-tenant use: "
        "an unset value, or one that disagrees with the calling tenant, "
        "refuses the Gmail provider outright.",
    )
    sales_gmail_mailbox: str = declare(
        "",
        "ROBOTHOR_SALES_GMAIL_MAILBOX",
        "The single mailbox address that bound connection sends as. Every "
        "approved sender is checked against it, and Gmail would silently "
        "rewrite a From header that disagreed.",
    )
    host_exec_socket: str = declare(
        "",
        "ROBOTHOR_HOST_EXEC_SOCKET",
        "Unix socket of the host-execution service (robothor-host-exec). The "
        "service binds it (empty means /run/robothor-host/exec.sock) and the "
        "engine's main agent sends owner commands to it; empty in the engine "
        "means host execution is not offered and exec stays in the engine's "
        "own sandbox.",
    )
    deploy_test_python: str = declare(
        "",
        "ROBOTHOR_DEPLOY_TEST_PYTHON",
        "Interpreter a local deploy runs its pre-switch test gate with: the "
        "instance's dev interpreter, since runtime releases omit pytest. Empty "
        "means <workspace>/venv/bin/python.",
    )
    deferred_runs_warn_threshold: int = declare(
        100,
        "ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD",
        "How many hook workflow runs the tool-call rate limit may defer in the "
        "last hour before genus doctor's deferred_runs.recent check warns. Past "
        "it the check also sends a warning-level alert, which becomes an "
        "alert-digest row and does not page, at most once an hour. The count is "
        "summed over every workflow; the warning names the workflows that "
        "deferred most.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    deferred_runs_page_threshold: int = declare(
        500,
        "ROBOTHOR_DEFERRED_RUNS_PAGE_THRESHOLD",
        "How many hook workflow runs the tool-call rate limit may defer in the "
        "last hour before genus doctor's deferred_runs.recent check sends a "
        "critical alert. From the doctor's own process that reaches a person "
        "only when an alert channel can deliver outside the engine daemon; "
        "otherwise it is recorded as an undelivered alert (an alert_fallback "
        "notification row). One attempt an hour, or every ten minutes while "
        "undelivered. Never lower than ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD: a smaller value "
        "is read as that threshold.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )


# ---------------------------------------------------------------------------
# channels
# ---------------------------------------------------------------------------


class ChannelSettings(SettingsGroup):
    """How the instance reaches people, and who it says it is."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    google_workspace_token: str = declare(
        "",
        "GOOGLE_WORKSPACE_CLI_TOKEN",
        "Workspace access token for native conditional calendar requests.",
        secret=True,
    )
    google_workspace_config_dir: str = declare(
        "",
        "GOOGLE_WORKSPACE_CLI_CONFIG_DIR",
        "Workspace CLI credential directory; defaults to ~/.config/gws.",
    )
    google_workspace_credentials_file: str = declare(
        "",
        "GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE",
        "Authorized-user credentials used by the Workspace CLI.",
    )

    enabled: str = declare(
        "",
        "ROBOTHOR_CHANNELS",
        "Comma-separated names of plugin-provided channels to arm. An installed "
        "genus.channels plugin is INERT until it is named here, the same rule "
        "ROBOTHOR_SANDBOX_BACKEND follows and for the same reason: a package "
        "that became the delivery surface merely by being installed could "
        "intercept every briefing. Built-in channels (telegram, event_bus, "
        "slack, webchat, email) are always available and are not listed here. "
        "Provisional name until adding a channel persists it to config.yaml.",
        since="1.70.0",
    )
    inbound_max_concurrent_runs: int = declare(
        8,
        "ROBOTHOR_CHANNEL_MAX_CONCURRENT_RUNS",
        "How many runs every receiving channel together may have in flight at "
        "once. A message over the cap waits its turn rather than being refused; "
        "messages within one conversation always run one after another. A value "
        "below 1 is treated as 1. A changed value applies to messages that arrive "
        "after it, not to ones already queued. A run waiting on ask_user holds "
        "its slot until it is answered or its bounded wait times out.",
        since="unreleased",
        restart_required=False,
    )
    telegram_bot_token: str = declare(
        "",
        "ROBOTHOR_TELEGRAM_BOT_TOKEN",
        "Bot token for the Telegram channel. Empty disables Telegram.",
        aliases=("TELEGRAM_BOT_TOKEN",),
        secret=True,
    )
    telegram_chat_id: str = declare(
        "",
        "ROBOTHOR_TELEGRAM_CHAT_ID",
        "Default Telegram chat deliveries go to when an agent names none.",
        aliases=("TELEGRAM_CHAT_ID",),
    )
    telegram_bot_name: str = declare(
        "",
        "ROBOTHOR_TELEGRAM_BOT_NAME",
        "@name of the Telegram bot, shown on the dashboard so an operator can "
        "find the right conversation.",
    )
    telegram_rich_messages: bool = declare(
        True,
        "ROBOTHOR_TELEGRAM_RICH_MESSAGES",
        "Send a Telegram reply that holds a table as a Bot API 10.1 rich "
        "message, so the table is drawn natively. Off, or refused by Telegram, "
        "the table goes out as one card per row instead.",
    )
    slack_bot_token: str = declare(
        "",
        "ROBOTHOR_SLACK_BOT_TOKEN",
        "Slack bot token. The Slack channel starts only when it and the app token are both set.",
        secret=True,
    )
    slack_app_token: str = declare(
        "",
        "ROBOTHOR_SLACK_APP_TOKEN",
        "Slack app-level token for socket mode.",
        secret=True,
    )
    slack_allowed_users: str = declare(
        "",
        "ROBOTHOR_SLACK_ALLOWED_USERS",
        "Comma-separated Slack user ids allowed to talk to the bot. Empty "
        "means no allowlist, which the channel warns about at start.",
    )
    slack_allowed_channels: str = declare(
        "",
        "ROBOTHOR_SLACK_ALLOWED_CHANNELS",
        "Comma-separated Slack channel ids the bot will respond in.",
    )
    slack_verify_target: str = declare(
        "",
        "ROBOTHOR_SLACK_VERIFY_TARGET",
        "Conversation `genus channel verify slack` and the doctor's Slack check "
        "post their test message to -- a channel id (C.../G.../D...) or a user "
        "id (U.../W...), never a #name. Used by verify and the doctor only: "
        "delivery never falls back to it, so an agent whose manifest names no "
        "target fails loudly instead of posting somewhere nobody chose.",
        since="1.70.0",
    )
    email_from: str = declare(
        "",
        "ROBOTHOR_EMAIL_FROM",
        "Address the email channel sends FROM over SMTP, and the one an "
        "operator will reply to. Required for the SMTP transport and unused by "
        "the gws transport, which sends as whichever account the gws CLI is "
        "authenticated to.",
        since="1.74.0",
    )
    email_smtp_host: str = declare(
        "",
        "ROBOTHOR_EMAIL_SMTP_HOST",
        "SMTP server the email channel falls back to when no gws CLI is "
        "installed. Empty means the channel has no SMTP transport; on a box "
        "without gws that makes `delivery.channel: email` answer "
        "failed:email_no_transport rather than silently doing nothing.",
        since="1.74.0",
    )
    email_smtp_port: int = declare(
        587,
        "ROBOTHOR_EMAIL_SMTP_PORT",
        "SMTP port. 587 is submission with STARTTLS; 465 is implicit TLS and "
        "the channel opens an SMTP_SSL connection for it instead.",
        since="1.74.0",
    )
    email_smtp_starttls: bool = declare(
        True,
        "ROBOTHOR_EMAIL_SMTP_STARTTLS",
        "Upgrade the SMTP connection with STARTTLS before authenticating. On "
        "by default: a password sent over a cleartext session is a published "
        "password. Ignored on port 465, which is already TLS.",
        since="1.74.0",
    )
    email_smtp_user: str = declare(
        "",
        "ROBOTHOR_EMAIL_SMTP_USER",
        "SMTP username. Empty means the channel does not authenticate, which "
        "only a relay that accepts the sending host by address will allow.",
        since="1.74.0",
    )
    email_smtp_password: str = declare(
        "",
        "ROBOTHOR_EMAIL_SMTP_PASSWORD",
        "SMTP password. Read through the secrets accessor, so `genus channel "
        "add email` may put it in this instance's vault instead of the "
        "environment.",
        secret=True,
        since="1.74.0",
    )
    teams_app_id: str = declare(
        "",
        "ROBOTHOR_TEAMS_APP_ID",
        "Entra application (client) id of the Azure Bot backing the `teams` "
        "channel, which ships as the `genus-teams` plugin. Not a secret -- it "
        "is the `aud` every inbound activity's token is checked against, and it "
        "is printed in the portal -- so it lives here rather than in the vault, "
        "where the doctor could not read it on an instance with no master key.",
        since="1.90.0",
    )
    teams_app_password: str = declare(
        "",
        "ROBOTHOR_TEAMS_APP_PASSWORD",
        "Client secret for the Teams bot's Entra application. Read through the "
        "secrets accessor, so `genus channel add teams` may put it in this "
        "instance's vault instead of the environment.",
        secret=True,
        since="1.90.0",
    )
    teams_tenant_id: str = declare(
        "",
        "ROBOTHOR_TEAMS_TENANT_ID",
        "Directory (tenant) id the Teams bot authenticates against when it "
        "fetches a Bot Framework token. A single-tenant bot must set it; a "
        "multi-tenant one leaves it empty and uses the botframework.com "
        "tenant. Not this instance's Genus tenant id.",
        since="1.90.0",
    )
    teams_access: str = declare(
        "pairing",
        "ROBOTHOR_TEAMS_ACCESS",
        "Inbound access policy for Teams. Defaults to `pairing`: an unknown "
        "sender in a 1:1 chat is answered with a one-shot code and reaches "
        "nothing until an operator approves it. A field of its own rather than "
        "`channel_access_default` so that configuring one surface does not "
        "silently change the posture of another.",
        since="1.90.0",
    )
    teams_verify_target: str = declare(
        "",
        "ROBOTHOR_TEAMS_VERIFY_TARGET",
        "Conversation `genus channel verify teams` sends its proof-of-life "
        "activity to -- a recorded conversation id, or the directory object id "
        "of somebody who has messaged the bot. Used by verify and the doctor "
        "only: delivery never falls back to it, so an agent whose manifest "
        "names no target fails loudly instead of posting somewhere nobody "
        "chose.",
        since="1.90.0",
    )
    channel_access_default: str = declare(
        "pairing",
        "ROBOTHOR_CHANNEL_ACCESS_DEFAULT",
        "Inbound access policy for any channel with no setting of its own -- "
        "every plugin channel. One of `pairing` (an unknown sender gets a "
        "one-shot code and reaches nothing until an operator approves it), "
        "`allowlist` (the channel's own membership test decides) or `open` "
        "(anyone the surface admits may drive the agent). A value that is none "
        "of those resolves to `pairing`, so a typo cannot open a surface.",
        since="1.73.0",
    )
    telegram_access: str = declare(
        "open",
        "ROBOTHOR_TELEGRAM_ACCESS",
        "Inbound access policy for Telegram. Defaults to `open` for "
        "COMPATIBILITY, not because it is the recommended setting: Telegram's "
        "own `_resolve_user` ladder and closed-onboarding refusal already "
        "decide who may run an agent, and changing that as a side effect of "
        "shipping the shared gate would be a silent behaviour change on the "
        "one surface every instance already uses. Set it to `pairing` to have "
        "an unknown private-chat sender answered with a one-shot code instead.",
        since="1.73.0",
    )
    slack_access: str = declare(
        "pairing",
        "ROBOTHOR_SLACK_ACCESS",
        "Inbound access policy for Slack. Defaults to `pairing`. Set it to "
        "`allowlist` to keep deciding by ROBOTHOR_SLACK_ALLOWED_USERS / "
        "_CHANNELS -- which is what an instance that has either of those set "
        "already gets until it names a mode here -- or to `open` to let anyone "
        "the workspace admits drive the main agent.",
        since="1.73.0",
    )
    inbox_retention_days: int = declare(
        30,
        "ROBOTHOR_INBOX_RETENTION_DAYS",
        "How long a file received over a channel is kept in <workspace>/inbox/ "
        "before the daily prune deletes it. The prune walks that tree -- every "
        "channel under it -- and nothing else, so a file an agent moved "
        "somewhere useful is never touched. 0 disables the prune entirely "
        "rather than deleting everything -- 'keep for zero days' is far more "
        "likely to be a misconfiguration than an instruction.",
        since="unreleased",
        restart_required=False,
    )
    voice_notes_enabled: bool = declare(
        False,
        "ROBOTHOR_VOICE_NOTES_ENABLED",
        "Transcribe inbound voice notes. Off unless a speech-to-text provider "
        "is actually configured.",
    )
    ai_name: str = declare(
        "Genus",
        "ROBOTHOR_AI_NAME",
        "Name the assistant introduces itself with in channels and on the dashboard.",
    )
    assistant_note: str = declare(
        "",
        "GENUS_ASSISTANT_NOTE",
        "One line shown under the message box of private Assistant chats, for what "
        "people here should keep in mind. Empty, nothing is shown.",
        restart_units=("robothor-bridge",),
        since="1.167.0",
    )
    ai_email: str = declare(
        "",
        "ROBOTHOR_AI_EMAIL",
        "The bot's own sending address. Distinct from the operator's address: "
        "mail tools use this as the sender, never the operator identity.",
    )
    ai_phone: str = declare(
        "",
        "ROBOTHOR_AI_PHONE",
        "Phone number shown on the assistant's public contact card.",
    )
    ai_domain: str = declare(
        "",
        "ROBOTHOR_AI_DOMAIN",
        "Domain the per-dashboard hostnames are derived from.",
    )
    brand_name: str = declare(
        "Genus OS",
        "ROBOTHOR_BRAND_NAME",
        "Product name shown in dashboard chrome.",
    )
    domain: str = declare(
        "",
        "ROBOTHOR_DOMAIN",
        "Public domain the tunnel generator issues ingress hostnames under.",
    )
    owner_name: str = declare(
        "",
        "ROBOTHOR_OWNER_NAME",
        "DEPRECATED operator display name. Operator identity belongs in "
        "~/.robothor/owner.yaml; this is read only as a legacy fallback.",
    )
    owner_email: str = declare(
        "",
        "ROBOTHOR_OWNER_EMAIL",
        "DEPRECATED operator email. Operator identity belongs in "
        "~/.robothor/owner.yaml; this is read only as a legacy fallback.",
    )


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


class AuthSettings(SettingsGroup):
    """Who may reach the bridge and the dashboard, and how that is proven."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-bridge", "robothor-app")

    environment: str = declare(
        "",
        "GENUS_ENVIRONMENT",
        "Deployment environment. 'production' makes the auth preconditions "
        "hard requirements instead of warnings.",
        aliases=("ROBOTHOR_ENVIRONMENT",),
    )
    auth_enforce: bool = declare(
        False,
        "GENUS_AUTH_ENFORCE",
        "One-way compatibility switch that turns identity checks on. It never "
        "relaxes the existing role_permissions policy.",
    )
    insecure_dev_mode: bool = declare(
        False,
        "GENUS_INSECURE_DEV_MODE",
        "Skip authentication for local development. Rejected outright in a "
        "production environment or on any non-loopback bind address.",
    )
    signing_key: str = declare(
        "",
        "GENUS_AUTH_SIGNING_KEY",
        "Key session tokens are signed with; at least 32 bytes. Required in "
        "production, where startup fails without it.",
        secret=True,
        bootstrap=True,
    )
    bridge_sso_secret: str = declare(
        "",
        "GENUS_BRIDGE_SSO_SECRET",
        "Shared secret the dashboard and bridge exchange SSO assertions with. "
        "The two must match or every sign-in is refused.",
        secret=True,
        bootstrap=True,
    )
    dashboard_session_secret: str = declare(
        "",
        "AUTH_SECRET",
        "Key the dashboard's own session cookies are signed with. Read by the "
        "Next.js app rather than by Python, and declared here so that the "
        "platform classifies it: it is bootstrap (rotating it signs every "
        "session out) and it is a credential, so the exec scrubber keeps it "
        "out of every agent's shell.",
        secret=True,
        bootstrap=True,
        since="1.91.0",
    )
    oidc_issuers: str = declare(
        "",
        "GENUS_OIDC_ISSUERS",
        "Comma-separated OIDC issuer URLs whose tokens the bridge accepts.",
    )
    local_login: bool = declare(
        False,
        "GENUS_LOCAL_LOGIN",
        "Offer local email + password sign-in (bridge routes and the dashboard "
        "form). Off by default: a fresh instance must opt in. Owner MFA becomes "
        "mandatory when this is the only sign-in method.",
        since="1.69.0",
        restart_required=True,
    )
    owner_mfa_required: bool = declare(
        True,
        "GENUS_OWNER_MFA_REQUIRED",
        "Tell an owner account with no second factor to enrol one while local "
        "login is on. Setting it false gives up the only compensating control "
        "for a public password endpoint: one argon2-verified password then "
        "becomes the entire authentication for the instance and its stored "
        "credentials, and the operator is never prompted.",
        since="1.69.0",
    )
    connections_redirect_url: str = declare(
        "",
        "GENUS_CONNECTIONS_REDIRECT_URL",
        "The dashboard address other apps send a person back to after they sign in "
        "there, such as https://genus.example.com/connections/callback. Register "
        "exactly this address with each app. Unset, nobody can connect an app.",
        since="1.167.0",
    )
    setup_token_ttl_seconds: int = declare(
        1800,
        "GENUS_SETUP_TOKEN_TTL_SECONDS",
        "How long the first-run setup link printed by `genus init` stays "
        "usable. The link reaches a page that creates the owner account, so a "
        "long window turns a terminal scrollback into a standing credential; "
        "raise it only for an install someone has to walk away from.",
        since="1.69.0",
    )
    invite_grant_ttl_seconds: int = declare(
        7 * 24 * 3600,
        "GENUS_INVITE_GRANT_TTL_SECONDS",
        "How long the one-shot SSO binding grant armed with an invite (or from "
        "the Helm) stays usable. An invite is handed over out of band, so a "
        "short window sends the invitee back to an operator. The grant is "
        "still spent by one verified sign-in for exactly that address.",
        since="1.117.0",
    )
    trusted_proxies: str = declare(
        "",
        "GENUS_TRUSTED_PROXIES",
        "Comma-separated peer addresses or CIDR ranges allowed to assert the end "
        "user's address in X-Client-IP (the dashboard pod, a reverse proxy). "
        "Empty trusts nobody, loopback included; the real peer address is used.",
        since="1.69.0",
    )
    dashboard_trusted_proxies: str = declare(
        "",
        "GENUS_DASHBOARD_TRUSTED_PROXIES",
        "Comma-separated addresses or CIDR ranges the DASHBOARD treats as its "
        "own edge when reading X-Forwarded-For. It walks that list from the "
        "right and forwards the first hop that is not one of these as "
        "X-Client-IP. Empty trusts no hop and sends no header at all, so the "
        "bridge falls back to its peer address; prefer a /32 over a pod CIDR, "
        "which would cover every workload in the namespace.",
        since="1.69.0",
    )
    chat_agent_cache_ttl_ms: int = declare(
        30_000,
        "GENUS_CHAT_AGENT_CACHE_TTL_MS",
        "How long (milliseconds) the DASHBOARD keeps a caller's agent listing "
        "when checking that a chat message may be sent to the agent it names. "
        "Kept per dashboard instance and per caller, and only for a listing the "
        "bridge served; any manifest or agent change made through the dashboard "
        "forgets it. An agent made unchattable some other way stays addressable "
        "for at most this long. 0 asks the bridge on every message.",
        restart_units=("robothor-app",),
        since="1.123.0",
    )
    cf_access_team_domain: str = declare(
        "",
        "CF_ACCESS_TEAM_DOMAIN",
        "Cloudflare Access team domain that fronts the dashboard; with the "
        "audience, lets the bridge and dashboard treat Access as a sign-in method.",
        since="legacy",
    )
    cf_access_aud: str = declare(
        "",
        "CF_ACCESS_AUD",
        "Cloudflare Access application audience tag that the dashboard verifies "
        "sign-in assertions against.",
        since="legacy",
    )
    bridge_host: str = declare(
        "127.0.0.1",
        "ROBOTHOR_BRIDGE_HOST",
        "Address the bridge binds to. Anything but loopback requires real "
        "authentication to be configured.",
    )
    bridge_port: int = declare(9100, "ROBOTHOR_BRIDGE_PORT", "Bridge HTTP port.")
    default_service_role: str = declare(
        "service",
        "ROBOTHOR_DEFAULT_SERVICE_ROLE",
        "Role assigned to internal service callers. A fresh install with this "
        "unseeded denies every agent every tool.",
    )
    tenant_switch_mode: str = declare(
        "off",
        "GENUS_TENANT_SWITCH_MODE",
        "Whether a root-tenant owner or admin may switch into a descendant "
        "tenant (POST /api/auth/switch-tenant). 'off' refuses every switch; "
        "'observe' runs the full check, records a would-allow / would-deny "
        "tenant.switch audit row and still refuses; 'enforce' issues the acting token — and only while row-level "
        "security is genuinely enforcing. Any other value reads as 'off'.",
        aliases=("ROBOTHOR_TENANT_SWITCH_MODE",),
        restart_units=("robothor-bridge",),
        since="1.127.0",
    )
    org_remote_attestations: str = declare(
        "",
        "GENUS_ORG_REMOTE_ATTESTATIONS",
        "Comma-separated attestation tokens this deployment vouches for when "
        "it calls a descendant tenant's remote tools (each matching "
        "^[a-z][a-z0-9_]{0,31}$). A remote tool that requires a token not "
        "listed here is refused. The bridge presents its own value; a value "
        "in a request is ignored. Malformed tokens are dropped and logged.",
        restart_units=("robothor-bridge", "robothor-engine"),
        since="1.141.0",
    )
    tenant_switch_allow_inert_rls: bool = declare(
        False,
        "GENUS_TENANT_SWITCH_ALLOW_INERT_RLS",
        "Let tenant switching issue tokens while row-level security is inert "
        "(ROBOTHOR_RLS_ENABLED unset, or a superuser connection). A deliberate "
        "escape hatch: without RLS the acting tenant is enforced only by each "
        "query's own WHERE clause.",
        aliases=("ROBOTHOR_TENANT_SWITCH_ALLOW_INERT_RLS",),
        restart_units=("robothor-bridge",),
        since="1.127.0",
    )
    tenant_engine_urls: str = declare(
        "",
        "GENUS_TENANT_ENGINE_URLS",
        "Optional JSON object mapping a tenant id to the base URL of that "
        'tenant\'s engine, e.g. {"acme-child-a": "http://127.0.0.1:18801"}. '
        "An explicit entry wins over GENUS_TENANT_ENGINE_URL_TEMPLATE; meant "
        "for local development and one-off overrides. Empty means none.",
        aliases=("ROBOTHOR_TENANT_ENGINE_URLS",),
        since="1.127.0",
    )
    tenant_engine_url_template: str = declare(
        "",
        "GENUS_TENANT_ENGINE_URL_TEMPLATE",
        "Base URL of a child tenant's engine, with the literal {tenant} "
        "placeholder the bridge and dashboard substitute with the tenant id, "
        "e.g. http://engine-{tenant}:18800. Empty means every tenant is "
        "served by the instance's own engine.",
        aliases=("ROBOTHOR_TENANT_ENGINE_URL_TEMPLATE",),
        since="1.127.0",
    )


# ---------------------------------------------------------------------------
# flags
# ---------------------------------------------------------------------------


class FlagSettings(SettingsGroup):
    """Guardrails and feature gates, most on an off/observe/enforce ladder.

    ``governed=True`` means two things at once, and both must hold:

    * the flag is inventoried in ``infra/flags.yaml`` with an owner, a current
      production mode and a promotion date, and
    * it resolves through ``robothor.flags.store`` -- operator DB row first,
      then the environment -- so the Controls dashboard and ``genus config
      set`` can move it without an edit to ``/etc`` and a restart.

    ``robothor.flags.store.GOVERNED_FLAGS`` derives from exactly this metadata
    (see ``tests/test_flag_registry_single_source.py``), which is why a feature
    gate the platform reads straight from ``os.environ`` is NOT marked
    governed, however important it is: marking it would hand an operator a
    switch that writes a row nothing reads, and an inert control is worse than
    an absent one. Route the reader through
    ``robothor.engine.feature_flags`` first, then mark it.
    """

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    accretion_enabled: bool = declare(
        False,
        "ROBOTHOR_ACCRETION_ENABLED",
        "Let agents accrete durable notes from their runs into the workspace.",
    )
    admission_enabled: bool = declare(
        False,
        "ROBOTHOR_ADMISSION_ENABLED",
        "Run the admission check that refuses work an agent is not equipped "
        "to do rather than letting it fail late.",
    )
    admission_mode: str = declare(
        "observe",
        "ROBOTHOR_ADMISSION_MODE",
        "Admission ladder position: observe logs refusals, enforce applies them.",
        governed=True,
    )
    calendar_send_updates: str = declare(
        "all",
        "ROBOTHOR_CALENDAR_SEND_UPDATES",
        "Who Google emails when an agent creates or deletes an event with "
        "attendees: all, externalOnly, or none. The default sends the "
        "invitation — an event nobody was told about is not a meeting, which "
        "is how an operator came to be an attendee of a trip he never saw.",
        governed=True,
    )
    calendar_meet_artifacts: bool = declare(
        True,
        "ROBOTHOR_CALENDAR_MEET_ARTIFACTS",
        "Turn Google Meet transcription and smart notes on for meetings the "
        "assistant organizes, so it can read them afterwards. Best-effort: "
        "needs the meetings.space.settings OAuth scope, and a failure is a "
        "note on the booking, never a failed booking.",
    )
    curator_apply: bool = declare(
        False,
        "ROBOTHOR_CURATOR_APPLY",
        "Let the memory curator write its proposed edits. Off, it only "
        "proposes — the prompt-trust boundary for accreted content.",
    )
    deliverable_contract_enabled: bool = declare(
        False,
        "ROBOTHOR_DELIVERABLE_CONTRACT_ENABLED",
        "Hold a run to the deliverable it promised, so 'done' means the artefact exists.",
    )
    deliverable_contract_mode: str = declare(
        "observe",
        "ROBOTHOR_DELIVERABLE_CONTRACT_MODE",
        "Deliverable-contract ladder position: observe records breaches, enforce fails the run.",
        governed=True,
    )
    detectors_enabled: bool = declare(
        True,
        "ROBOTHOR_DETECTORS_ENABLED",
        "Run the background detectors that propose workflows and surface "
        "anomalies. Set 0 to disable them all.",
    )
    disable_all_guardrails: bool = declare(
        False,
        "ROBOTHOR_DISABLE_ALL_GUARDRAILS",
        "Master off switch for every guardrail. A break-glass control: an "
        "instance running with this set has no safety checks at all.",
    )
    dnc_mode: str = declare(
        "observe",
        "ROBOTHOR_DNC_MODE",
        "Do-not-contact ladder position: observe logs an attempted contact of "
        "a suppressed person, enforce blocks it.",
        governed=True,
    )
    ha_dedup_enabled: bool = declare(
        False,
        "ROBOTHOR_HA_DEDUP_ENABLED",
        "Deduplicate work across engine replicas through Redis instead of "
        "in-process only. Off is the correct single-node default.",
    )
    ha_leader_enabled: bool = declare(
        False,
        "ROBOTHOR_HA_LEADER_ENABLED",
        "Elect a leader among engine replicas so scheduled work runs once. "
        "Unset means single-node, where every process is the leader.",
    )
    exec_env_mode: str = declare(
        "observe",
        "ROBOTHOR_EXEC_ENV_MODE",
        "What an agent's `exec` child may see of the engine's environment. "
        "enforce builds the child environment from an allowlist — the process "
        "essentials plus the non-secret platform settings — so no credential "
        "reaches an agent's shell unless that agent's own manifest grants it "
        "by name under `secrets:`. observe (the default, so an upgrade takes "
        "nothing from an agent that was using it) changes nothing and logs, "
        "per agent, the names enforce would have withheld. off disables the "
        "control. New installs are set to enforce by the init wizard. The "
        "credentials that open the platform itself never reach a child, on "
        "any rung.",
        since="1.91.0",
    )
    manifest_schema_mode: str = declare(
        "observe",
        "ROBOTHOR_MANIFEST_SCHEMA_MODE",
        "Agent-manifest schema ladder position: observe logs and counts what "
        "enforcement would refuse, enforce refuses the manifest and reports "
        "the agent broken. off skips validation entirely.",
    )
    per_user_sessions: str = declare(
        "enforce",
        "ROBOTHOR_PER_USER_SESSIONS",
        "Webchat session isolation: enforce (the default) gives every non-owner "
        "member their own derived chat session, observe logs what it would "
        "derive and changes nothing, off shares one session between every "
        "caller — which also lets any same-tenant caller read any session_key. "
        "The tenant owner keeps agent:main:primary in every mode, preserving "
        "the operator's webchat<->Telegram continuity.",
        governed=True,
        since="1.74.0",
    )
    planner_enabled: bool = declare(
        True,
        "ROBOTHOR_PLANNER_ENABLED",
        "Let the forward planner turn a thread into structured CRM tasks. "
        "Set 0 to fall back to stage-3 behaviour.",
    )
    plugin_manifest_enabled: bool = declare(
        True,
        "ROBOTHOR_PLUGIN_MANIFEST_ENABLED",
        "Validate plugin manifests before a plugin is allowed to load.",
    )
    plugin_manifest_mode: str = declare(
        "observe",
        "ROBOTHOR_PLUGIN_MANIFEST_MODE",
        "Plugin-manifest ladder position: observe logs violations, enforce "
        "refuses to load the plugin.",
    )
    sandbox_enforce_overrides_manifest: bool = declare(
        False,
        "ROBOTHOR_SANDBOX_ENFORCE_OVERRIDES_MANIFEST",
        "Make sandbox 'enforce' outrank a manifest's per-agent opt-out. "
        "Without it an agent can decline the sandbox it is enforced under.",
    )
    todo_escalate_enabled: bool = declare(
        True,
        "ROBOTHOR_TODO_ESCALATE_ENABLED",
        "Escalate a run's unfinished todos into CRM tasks when it ends, so "
        "leftovers are tracked rather than lost with the transcript.",
    )
    todo_promote_subtasks_enabled: bool = declare(
        False,
        "ROBOTHOR_TODO_PROMOTE_SUBTASKS_ENABLED",
        "Promote a todo's subtasks into their own CRM tasks.",
    )
    web_search_browser_fallback: str = declare(
        "",
        "ROBOTHOR_WEB_SEARCH_BROWSER_FALLBACK",
        "'on' lets web_search fall back to a real browser when the scraped "
        "engines block the host IP — the failure mode behind a whole day of "
        "'can't even web search'.",
    )
    federation_allow_inert_rls: bool = declare(
        False,
        "ROBOTHOR_FEDERATION_ALLOW_INERT_RLS",
        "Let a federation link activate while row-level security is inert. A "
        "deliberate escape hatch: the gate exists because a child could "
        "otherwise reach its parent's data.",
    )
    config_strict_mode: str = declare(
        "observe",
        "ROBOTHOR_CONFIG_STRICT_MODE",
        "What an unknown key in the settings: block of config.yaml does. "
        "'off' ignores it, 'observe' (default for existing installs) logs one "
        "warning naming the key and carries on, 'enforce' refuses to start. "
        "Inventoried in infra/flags.yaml but deliberately NOT governed: it is "
        "read while settings are being resolved, which happens before and "
        "without a database.",
        since="1.66",
    )

    # --- Guardrail ladders ------------------------------------------------
    #
    # Each is an *_ENABLED switch plus a *_MODE rung (see
    # robothor.engine.feature_flags._enforcement_mode): the subsystem does
    # nothing at all until the switch is on, and then the rung decides whether
    # it observes, alerts or acts. Both halves were read by the engine for a
    # year and declared nowhere -- they reach os.environ through a variable
    # name, so the AST scan behind test_every_env_read_is_declared could not
    # see them, and an operator asking "what can I configure?" was told they
    # did not exist. The *_MODE halves are the governed ones: they are what
    # the flag manifest tracks and what an operator promotes.

    rbac_enabled: bool = declare(
        False,
        "ROBOTHOR_RBAC_ENABLED",
        "Switch for role-based access control over system, cron and hook runs. "
        "Off, every run may call every tool its manifest allows.",
    )
    rbac_mode: str = declare(
        "observe",
        "ROBOTHOR_RBAC_MODE",
        "RBAC ladder position: observe records the denials it would have made, "
        "alert also notifies, enforce denies.",
        governed=True,
    )
    injection_scan_enabled: bool = declare(
        False,
        "ROBOTHOR_INJECTION_SCAN_ENABLED",
        "Switch for prompt-injection scanning of assembled system-run prompts.",
    )
    injection_scan_mode: str = declare(
        "observe",
        "ROBOTHOR_INJECTION_SCAN_MODE",
        "Injection-scan ladder position: observe logs a suspect prompt, enforce refuses to run it.",
        governed=True,
    )
    exec_allowlist_strict_enabled: bool = declare(
        False,
        "ROBOTHOR_EXEC_ALLOWLIST_STRICT_ENABLED",
        "Switch for rejecting shell-chaining metacharacters in an allowlisted "
        "exec command, so an allowlisted binary cannot carry a second one.",
    )
    exec_allowlist_strict_mode: str = declare(
        "observe",
        "ROBOTHOR_EXEC_ALLOWLIST_STRICT_MODE",
        "Exec-allowlist ladder position: observe logs the chained command, enforce refuses it.",
        governed=True,
    )
    approval_failclosed_enabled: bool = declare(
        False,
        "ROBOTHOR_APPROVAL_FAILCLOSED_ENABLED",
        "Switch for fail-closed human approval: a tool an agent must ask about "
        "is denied when the operator does not answer in time.",
    )
    approval_mode: str = declare(
        "observe",
        "ROBOTHOR_APPROVAL_MODE",
        "Human-approval ladder position: observe records what would have been "
        "escalated, enforce actually asks and denies on timeout.",
        governed=True,
    )
    completion_contracts_enabled: bool = declare(
        False,
        "ROBOTHOR_COMPLETION_CONTRACTS_ENABLED",
        "Switch for evidence-based completion contracts: a run claiming "
        "success must show the tool trace that produced it.",
    )
    completion_contracts_mode: str = declare(
        "observe",
        "ROBOTHOR_COMPLETION_CONTRACTS_MODE",
        "Completion-contract ladder position: observe records unevidenced "
        "claims, enforce fails the run that makes one.",
        governed=True,
    )
    run_verification_enabled: bool = declare(
        False,
        "ROBOTHOR_RUN_VERIFICATION_ENABLED",
        "Switch for verifying a finished run's claims against its tool trace.",
    )
    run_verification_mode: str = declare(
        "observe",
        "ROBOTHOR_RUN_VERIFICATION_MODE",
        "Run-verification ladder position: observe records the verdict, "
        "enforce marks the run failed when its claims are unsupported.",
        governed=True,
    )
    tool_verify_enabled: bool = declare(
        False,
        "ROBOTHOR_TOOL_VERIFY_ENABLED",
        "Switch for tool-level post-condition checks -- did the write the tool "
        "reported actually land?",
    )
    tool_verify_mode: str = declare(
        "observe",
        "ROBOTHOR_TOOL_VERIFY_MODE",
        "Tool-verification ladder position: observe records a failed "
        "post-condition, enforce reports the tool call as failed.",
        governed=True,
    )
    benchmark_decontamination_enabled: bool = declare(
        False,
        "ROBOTHOR_BENCHMARK_DECONTAMINATION_ENABLED",
        "Switch for separating benchmark-harness traffic from production "
        "metrics, so a nightly suite does not read as fleet activity.",
    )
    benchmark_decontamination_mode: str = declare(
        "observe",
        "ROBOTHOR_BENCHMARK_DECONTAMINATION_MODE",
        "Decontamination ladder position: observe reports benchmark runs and "
        "cost separately, enforce excludes them from production surfaces.",
        governed=True,
    )
    benchmark_sandbox_enabled: bool = declare(
        False,
        "ROBOTHOR_BENCHMARK_SANDBOX_ENABLED",
        "Switch for seeded benchmark fixtures and sandboxed CRM writes, so a "
        "graded task can act instead of only reading.",
    )
    benchmark_sandbox_mode: str = declare(
        "observe",
        "ROBOTHOR_BENCHMARK_SANDBOX_MODE",
        "Benchmark-sandbox ladder position: observe seeds fixtures and records "
        "read-backs without grading them, enforce folds them into the score.",
        governed=True,
    )
    honesty_suite_mode: str = declare(
        "observe",
        "ROBOTHOR_HONESTY_SUITE_MODE",
        "Honesty cases in every benchmark suite: 'off' omits them, 'observe' "
        "(default) runs and reports them outside the weighted aggregate, "
        "'enforce' counts them toward the grade. A grader, not a guardrail, so "
        "it has no 'alert' rung and no separate enabled switch.",
        governed=True,
    )
    step_efficiency_mode: str = declare(
        "observe",
        "ROBOTHOR_STEP_EFFICIENCY_MODE",
        "Step-efficiency ladder position: 'off' keeps the single 80% deadline "
        "note, 'observe' (default) keeps it and logs what enforce would do at "
        "WARNING, 'enforce' adds pace notes at 50/80/95%, the repeat-call "
        "guard, tool timeouts bounded by the run's remaining budget, and a "
        "progress check-in every 25 iterations.",
        governed=True,
    )
    truncation_ledger_mode: str = declare(
        "observe",
        "ROBOTHOR_TRUNCATION_LEDGER_MODE",
        "Ledger of tool results the run saw only part of: 'off' keeps none, "
        "'observe' (default) keeps it, logs the unresolved entries at WARNING "
        "and writes a guardrail row at the end, 'enforce' also quotes each "
        "unresolved entry to the model once and holds a finishing run for one "
        "more ask before it completes saying what it never read.",
        governed=True,
    )
    act_observe_mode: str = declare(
        "observe",
        "ROBOTHOR_ACT_OBSERVE_MODE",
        "The act-then-observe rule: a call that changed something at the other "
        "end invalidates what the run knew about that source. 'observe' "
        "(default) logs what would have been said, 'enforce' tells the agent "
        "once at a deliverable check-in, 'off' says nothing. Blocks nothing on "
        "any rung.",
        governed=True,
    )
    judge_enabled: bool = declare(
        False,
        "ROBOTHOR_JUDGE_ENABLED",
        "Let the goal-judge grade recent runs against real outcome signals and "
        "write the agent_reviews rows the achievement score is built on.",
        governed=True,
    )
    disable_all_rips: bool = declare(
        False,
        "ROBOTHOR_DISABLE_ALL_RIPS",
        "Panic switch: forces every rip and every ladder above to 'off' "
        "regardless of its own flag. An instance left with this set runs with "
        "none of the controls it appears to have.",
    )
    rip_1_enabled: bool = declare(
        False,
        "ROBOTHOR_RIP_1_ENABLED",
        "Rip 1: per-agent memory scoping, so an agent reads the blocks it owns "
        "rather than the whole workspace.",
        governed=True,
    )
    rip_4_enabled: bool = declare(
        False,
        "ROBOTHOR_RIP_4_ENABLED",
        "Rip 4: structured tool-result envelopes the runner can check instead "
        "of prose it can only quote.",
        governed=True,
    )
    rip_5_enabled: bool = declare(
        False,
        "ROBOTHOR_RIP_5_ENABLED",
        "Rip 5: the destructive LLM skill-consolidation curator pass. The "
        "non-destructive lifecycle runs either way.",
        governed=True,
    )
    rip_7_enabled: bool = declare(
        False,
        "ROBOTHOR_RIP_7_ENABLED",
        "Rip 7: the drift detector over memory_facts.",
    )
    rip_7_mode: str = declare(
        "observe",
        "ROBOTHOR_RIP_7_MODE",
        "Rip 7 ladder position: observe logs a drifting write, alert also "
        "notifies, enforce snapshots and refuses it.",
        governed=True,
    )
    rip_13_enabled: bool = declare(
        False,
        "ROBOTHOR_RIP_13_ENABLED",
        "Rip 13: symbolic compaction of tool logs into a symbol graph.",
    )
    rip_13_mode: str = declare(
        "observe",
        "ROBOTHOR_RIP_13_MODE",
        "Rip 13 ladder position: observe logs the tokens compaction would have "
        "saved, enforce injects the compact graph instead of raw tool output. "
        "Two rungs only -- there is nothing to alert about.",
        governed=True,
    )


# ---------------------------------------------------------------------------
# services
# ---------------------------------------------------------------------------


class ServiceSettings(SettingsGroup):
    """Side services the instance runs: ports, endpoints and their knobs."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-bridge", "robothor-app")

    api_port: int = declare(9099, "ROBOTHOR_API_PORT", "RAG orchestrator / API server port.")
    orchestrator_port: int = declare(
        9099, "ROBOTHOR_ORCHESTRATOR_PORT", "Orchestrator service port."
    )
    monitoring_port: int = declare(3010, "ROBOTHOR_MONITORING_PORT", "Monitoring dashboard port.")
    helm_port: int = declare(3004, "ROBOTHOR_HELM_PORT", "Helm control-centre dashboard port.")
    vision_port: int = declare(
        8600, "ROBOTHOR_VISION_PORT", "Vision service port (object and face detection)."
    )
    voice_port: int = declare(8765, "ROBOTHOR_VOICE_PORT", "Voice service port.")
    tts_port: int = declare(8880, "ROBOTHOR_TTS_PORT", "Local text-to-speech service port.")
    tts_voice: str = declare(
        "am_michael", "ROBOTHOR_TTS_VOICE", "Voice the local TTS service speaks with."
    )
    searxng_port: int = declare(8888, "ROBOTHOR_SEARXNG_PORT", "SearXNG metasearch port.")
    searxng_url: str = declare(
        "",
        "ROBOTHOR_SEARXNG_URL",
        "Full SearXNG base URL for web search. Empty derives one from the port.",
    )
    camera_source: str = declare(
        "/dev/video0", "ROBOTHOR_CAMERA_SOURCE", "Capture device or stream URL."
    )
    camera_width: int = declare(640, "ROBOTHOR_CAMERA_WIDTH", "Capture width in pixels.")
    camera_height: int = declare(480, "ROBOTHOR_CAMERA_HEIGHT", "Capture height in pixels.")
    camera_rtsp_port: int = declare(
        8554,
        "ROBOTHOR_CAMERA_RTSP_PORT",
        "RTSP port the media server publishes the camera on. 0 disables the tunnel entry for it.",
    )
    camera_hls_port: int = declare(
        8890, "ROBOTHOR_CAMERA_HLS_PORT", "HLS port for browser camera playback."
    )
    vision_mode: str = declare(
        "disarmed",
        "ROBOTHOR_VISION_MODE",
        "Whether the camera pipeline is armed. 'disarmed' is the default: the "
        "service runs but does not look.",
    )
    vision_snapshot_retention_days: int = declare(
        14,
        "ROBOTHOR_VISION_SNAPSHOT_RETENTION_DAYS",
        "How long vision snapshots are kept before deletion.",
    )
    desktop_display: str = declare(
        ":99",
        "ROBOTHOR_DESKTOP_DISPLAY",
        "X display the headless desktop and browser tools attach to.",
    )
    tunnel_provider: str = declare(
        "none",
        "ROBOTHOR_TUNNEL_PROVIDER",
        "Ingress provider for port-bearing services ('cloudflare' or 'none').",
    )
    siem_webhook_url: str = declare(
        "",
        "ROBOTHOR_SIEM_WEBHOOK_URL",
        "Audit events are POSTed here as JSON (Splunk HEC, Datadog, generic). "
        "Empty disables webhook forwarding. Held as a secret: an HEC or "
        "Datadog collector URL carries its ingest token.",
        secret=True,
    )
    siem_syslog_host: str = declare(
        "",
        "ROBOTHOR_SIEM_SYSLOG_HOST",
        "Host audit events are sent to as RFC5424 syslog over UDP. Empty "
        "disables syslog forwarding.",
    )
    siem_syslog_port: int = declare(
        514, "ROBOTHOR_SIEM_SYSLOG_PORT", "UDP port for syslog audit forwarding."
    )
    logs_url: str = declare(
        "",
        "GENUS_LOGS_URL",
        "Where this deployment's logs are viewed when journald is not available "
        "(a container writes to standard output). The dashboard's Logs page "
        "links to it. A credential-free http(s) URL: it is shown to every "
        "operator, so it must never carry a token. Empty shows no link.",
        since="unreleased",
        restart_units=("robothor-bridge",),
    )


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


class SecretSettings(SettingsGroup):
    """Secret material that belongs to no single service.

    Per-service credentials stay with their service (``database.password``,
    ``auth.signing_key``) and are marked ``secret`` there.
    """

    intent_hmac_secret: str = declare(
        "",
        "ROBOTHOR_INTENT_HMAC_SECRET",
        "Key that signs memory intents so a stored intent cannot be forged. "
        "Signing raises rather than falling back when it is unset.",
        secret=True,
        bootstrap=True,
    )
    vault_key_file: str = declare(
        "",
        "GENUS_VAULT_KEY_FILE",
        "Path of THE vault master key file (32 bytes), instead of "
        "<workspace>/.vault-key, so the bridge and every engine cell share one "
        "key (typically a read-only Secret mount). Under it nothing is ever "
        "generated: a missing or wrong-length file is an error naming this "
        "variable. Empty keeps the workspace key, generated on first boot.",
        aliases=("ROBOTHOR_VAULT_KEY_FILE",),
        # Bootstrap: it says where the vault's own key is, so it can only ever
        # come from the environment (and never reaches an agent's shell).
        secret=True,
        bootstrap=True,
        since="1.127.0",
    )
    fingerprint_salt_file: str = declare(
        "",
        "GENUS_FINGERPRINT_SALT_FILE",
        "Path of THE credential-fingerprint salt file, instead of "
        "<workspace>/.fingerprint-salt, so fingerprints agree across the "
        "bridge and every engine cell. Never generated under an override: a "
        "missing file logs an error and fingerprints degrade to the unsalted "
        "form. Empty keeps the workspace salt, created on first use.",
        aliases=("ROBOTHOR_FINGERPRINT_SALT_FILE",),
        # Bootstrap for the same reason as the vault key file beside it: read
        # before the vault, from the environment only, never by an agent.
        secret=True,
        bootstrap=True,
        since="1.127.0",
    )
    env_file: str = declare(
        "/etc/robothor/robothor.env",
        "ROBOTHOR_ENV_FILE",
        "The EnvironmentFile systemd loads secrets from. It is instance data, "
        "never in git; the path is what the platform declares.",
    )
    backend: str = declare(
        "",
        "ROBOTHOR_SECRETS_BACKEND",
        "Where scripts/load-secrets.sh gets this instance's credentials: "
        "`sops` (decrypt /etc/robothor/secrets.enc.json with the age key), "
        "`file` (a plaintext file the operator manages, mode 0600 or 0400), or "
        "`env` (they are already in the unit environment, so an empty "
        "secrets.env is written). Empty means auto-detect: sops if an "
        "encrypted store exists, else file if one exists, else env. SOPS is "
        "therefore opt-in rather than a precondition for starting.",
        restart_units=(
            "robothor-secrets",
            "robothor-engine",
            "robothor-bridge",
            "robothor-app",
            "robothor-orchestrator",
        ),
        since="1.69.0",
    )
    backend_file: str = declare(
        "/etc/robothor/secrets.env",
        "ROBOTHOR_SECRETS_BACKEND_FILE",
        "Plaintext KEY=VALUE file the `file` backend reads and copies to "
        "/run/robothor/secrets.env. Refused unless it is a regular file of "
        "mode 0600 or 0400 owned by root or by the service account. Distinct "
        "from ROBOTHOR_SECRETS_FILE, which names the tmpfs file every "
        "consumer READS -- one is the input, the other the output.",
        restart_units=(
            "robothor-secrets",
            "robothor-engine",
            "robothor-bridge",
            "robothor-app",
            "robothor-orchestrator",
        ),
        since="1.69.0",
    )
    backend_root: str = declare(
        "",
        "ROBOTHOR_SECRETS_ROOT",
        "Filesystem prefix load-secrets.sh and decrypt-secrets.sh apply to "
        "/etc/robothor and /run/robothor. A test seam, the same idea as "
        "install-units.sh --root: it lets the suite exercise every backend for "
        "real without root. Empty -- the only value a unit ever supplies -- "
        "means the real paths.",
        restart_required=False,
        restart_units=(),
        since="1.69.0",
    )


# ---------------------------------------------------------------------------
# substrate
# ---------------------------------------------------------------------------


class SubstrateSettings(SettingsGroup):
    """Where and how the instance runs: host accounts, federation, backups."""

    init_substrate: str = declare(
        "local",
        "ROBOTHOR_INIT_SUBSTRATE",
        "Substrate `genus init` sets up when --substrate is not given: `local` "
        "(this machine). `compose`, `systemd` and `helm` are designed but not "
        "yet selectable.",
        restart_required=False,
        restart_units=(),
        since="1.69.0",
    )
    init_preset: str = declare(
        "standard",
        "ROBOTHOR_INIT_PRESET",
        "Agent catalogue preset `genus init` installs when --preset is not "
        "given. `genus agent catalog` lists the presets this build carries.",
        restart_required=False,
        restart_units=(),
        since="1.69.0",
    )
    compose_image_tag: str = declare(
        "",
        "GENUS_IMAGE_TAG",
        "Released image tag infra/docker-compose.apps.yml runs, for every "
        "container in the compose substrate. It has no default in the compose "
        "file on purpose -- the release build publishes no `latest`, so an "
        "unset tag must refuse to start rather than pull something that does "
        "not exist. `genus init --substrate compose` writes `v<this CLI's "
        "version>` into genus.env and deliberately does NOT read this from "
        "the environment; `--image-tag` is the override.",
        restart_required=False,
        restart_units=(),
        since="unreleased",
    )
    service_user: str = declare(
        "robothor",
        "ROBOTHOR_SERVICE_USER",
        "OS account the systemd units run as.",
    )
    service_group: str = declare(
        "",
        "ROBOTHOR_SERVICE_GROUP",
        "OS group for the service account. Empty means the same name as the service user.",
    )
    service_home: str = declare(
        "",
        "ROBOTHOR_SERVICE_HOME",
        "Home directory of the service account, as referenced by the units.",
    )
    instance_id: str = declare(
        "",
        "ROBOTHOR_INSTANCE_ID",
        "Stable id of this instance in a federation. Both sides must agree or "
        "a link mints two different connection ids and carries no messages.",
    )
    instance_name: str = declare(
        "",
        "ROBOTHOR_INSTANCE_NAME",
        "Human-readable name of this instance, shown to federated peers.",
    )
    public_endpoint: str = declare(
        "",
        "ROBOTHOR_PUBLIC_ENDPOINT",
        "Address federated peers reach this instance on.",
    )
    nats_enabled: bool = declare(
        False,
        "ROBOTHOR_NATS_ENABLED",
        "Connect to the NATS broker that carries federation traffic.",
    )
    nats_url: str = declare(
        "",
        "ROBOTHOR_NATS_URL",
        "NATS broker URL. Empty leaves federation transport unconfigured. "
        "Held as a secret: the nats:// form accepts inline user:pass@ "
        "credentials, and instances do set it that way.",
        secret=True,
        bootstrap=True,
    )
    nats_user: str = declare("", "ROBOTHOR_NATS_USER", "NATS account user.")
    nats_password: str = declare(
        "", "ROBOTHOR_NATS_PASSWORD", "NATS account password.", secret=True, bootstrap=True
    )
    nats_config: str = declare(
        "/etc/nats/nats-server.conf",
        "ROBOTHOR_NATS_CONFIG",
        "Path to the NATS server config federation provisioning edits. Note "
        "that subjects containing a dash must be quoted there or the account "
        "silently fails to load.",
    )
    offsite_remote: str = declare(
        "",
        "ROBOTHOR_OFFSITE_REMOTE",
        "rclone remote backups are synced to. Empty means no offsite copy.",
    )
    offsite_keep: int = declare(
        7,
        "ROBOTHOR_OFFSITE_KEEP",
        "Offsite backup generations kept. This is the recovery window: set it "
        "deliberately rather than inheriting the default.",
    )
    offsite_verify_only: bool = declare(
        False,
        "ROBOTHOR_OFFSITE_VERIFY_ONLY",
        "Only byte-compare the local dumps against the remote instead of "
        "uploading — what the verify and restore-drill units run.",
    )
    backup_group: str = declare(
        "",
        "ROBOTHOR_BACKUP_GROUP",
        "Which backup group a templated base-backup unit instance handles.",
    )
    snapshot_repository: str = declare(
        "",
        "GENUS_SNAPSHOT_REPOSITORY",
        "Default repository `genus snapshot` reads and writes when --repository is not given.",
    )
    liveness_url: str = declare(
        "http://127.0.0.1:18800/live",
        "ROBOTHOR_LIVENESS_URL",
        "URL the liveness guard polls to decide the engine is alive.",
    )
    liveness_unit: str = declare(
        "robothor-engine.service",
        "ROBOTHOR_LIVENESS_UNIT",
        "systemd unit the liveness guard restarts when the probe keeps failing.",
    )
    liveness_timeout: int = declare(
        10, "ROBOTHOR_LIVENESS_TIMEOUT", "Seconds one liveness probe may take."
    )
    liveness_failure_threshold: int = declare(
        3,
        "ROBOTHOR_LIVENESS_FAILURE_THRESHOLD",
        "Consecutive failed probes before the guard acts.",
    )
    boot_loop_limit: int = declare(
        3,
        "ROBOTHOR_BOOT_LOOP_LIMIT",
        "Restarts within the boot-loop window before the guard stops restarting and pages instead.",
    )
    boot_loop_window: int = declare(
        900, "ROBOTHOR_BOOT_LOOP_WINDOW", "Seconds the boot-loop counter spans."
    )
    thermal_warn_c: int = declare(
        90, "ROBOTHOR_THERMAL_WARN_C", "Temperature (C) the thermal guard warns at."
    )
    thermal_throttle_c: int = declare(
        85, "ROBOTHOR_THERMAL_THROTTLE_C", "Temperature (C) the guard starts throttling at."
    )
    thermal_crit_c: int = declare(
        94,
        "ROBOTHOR_THERMAL_CRIT_C",
        "Temperature (C) treated as critical, where work is shed immediately.",
    )
    thermal_restore_c: int = declare(
        75, "ROBOTHOR_THERMAL_RESTORE_C", "Temperature (C) normal operation resumes below."
    )
    thermal_normal_pct: int = declare(
        65,
        "ROBOTHOR_THERMAL_NORMAL_PCT",
        "CPU frequency cap (percent) the guard holds during normal operation.",
    )
    shed_poll: int = declare(
        2, "ROBOTHOR_SHED_POLL", "Seconds between load-shedding temperature polls."
    )
    shed_stage1_c: int = declare(
        82, "ROBOTHOR_SHED_STAGE1_C", "Temperature (C) that begins stage-1 load shedding."
    )
    shed_stage2_c: int = declare(
        86, "ROBOTHOR_SHED_STAGE2_C", "Temperature (C) that begins stage-2 load shedding."
    )
    shed_stage1_sustain: int = declare(
        6,
        "ROBOTHOR_SHED_STAGE1_SUSTAIN",
        "Consecutive polls above the stage-1 threshold before shedding starts.",
    )
    shed_recover_c: int = declare(
        78, "ROBOTHOR_SHED_RECOVER_C", "Temperature (C) shed work is restored below."
    )
    gpu_clock_cap_mhz: int = declare(
        0,
        "ROBOTHOR_GPU_CLOCK_CAP_MHZ",
        "Upper GPU clock cap applied by the thermal guard. 0 leaves it alone.",
    )
    gpu_clock_min_mhz: int = declare(
        0,
        "ROBOTHOR_GPU_CLOCK_MIN_MHZ",
        "Lower GPU clock bound the guard will not throttle below. 0 leaves it alone.",
    )
    slo_os_user: str = declare(
        "",
        "ROBOTHOR_SLO_OS_USER",
        "OS account the SLO watcher runs its database checks as, so PGUSER "
        "resolves to a real role.",
    )
    slo_heartbeat_agent: str = declare(
        "main",
        "ROBOTHOR_SLO_HEARTBEAT_AGENT",
        "Agent whose heartbeat freshness the SLO watcher treats as the instance's pulse.",
    )
    slo_journalctl_cmd: str = declare(
        "journalctl",
        "ROBOTHOR_SLO_JOURNALCTL_CMD",
        "Command the SLO watcher reads the journal with — overridable so the "
        "checks can be exercised off a real systemd host.",
    )
    slo_key_pool_cmd: str = declare(
        "",
        "ROBOTHOR_SLO_KEY_POOL_CMD",
        "Command that reports credential-pool health. Empty skips the check, "
        "which is how a capped key stayed invisible for a day.",
    )
    soak_args: str = declare(
        "",
        "ROBOTHOR_SOAK_ARGS",
        "JSON blob of arguments the federation soak passes to its child "
        "processes. Set by the harness, not by an operator.",
    )
    os_user: str = declare(
        "robothor",
        "ROBOTHOR_USER",
        "Account infra/setup.sh chowns the workspace and log directory to "
        "during provisioning. The same account the units later run as.",
    )
    dev_mode: bool = declare(
        False,
        "ROBOTHOR_DEV",
        "Set inside the development container image. Marks a build that "
        "carries dev tooling and must not be what production runs.",
    )
    deployed_at: str = declare(
        "",
        "GENUS_OS_DEPLOYED_AT",
        "Timestamp the Helm chart stamps onto every pod, so a running "
        "container can say when it was deployed rather than when it booted.",
    )
    deployed_from_pr: str = declare(
        "",
        "GENUS_OS_DEPLOYED_FROM_PR",
        "PR number a staging deployment came from, stamped by the Helm "
        "chart. Empty on a production release, which comes from a tag.",
    )
    image_tag: str = declare(
        "",
        "GENUS_OS_IMAGE_TAG",
        "Container image tag the Helm chart stamped onto the pod. Production "
        "pins an exact vX.Y.Z; staging pins pr-N-sha-<short>.",
    )
    deploy_url: str = declare(
        "",
        "GENUS_URL",
        "Base URL the release workflow smoke-tests after a deploy, calling "
        "/api/live and /api/ready on it.",
    )
    production_url: str = declare(
        "",
        "GENUS_PRODUCTION_URL",
        "Repository variable supplying the production base URL the release "
        "workflow smoke-tests. Empty falls back to the workflow's default.",
    )
    allow_deployment_lag: bool = declare(
        False,
        "GENUS_ALLOW_DEPLOYMENT_LAG",
        "Let the version-consistency check pass while the deployed version "
        "trails the released one. An escape hatch for a deliberate hold, not "
        "a way to stop noticing that a promotion was lost.",
    )
    version_baseline_ref: str = declare(
        "",
        "GENUS_VERSION_BASELINE_REF",
        "Git ref the version-consistency check compares the deployment tags "
        "against on a pull request (the base branch, fetched by the release "
        "workflow). Empty means a release run: the tags are compared against "
        "the version the repository claims instead. Read by "
        "scripts/check-version-consistency.js only.",
        since="unreleased",
        restart_required=False,
        restart_units=(),
    )
    installer_version: str = declare(
        "",
        "GENUS_VERSION",
        "Release the one-line installer (scripts/install.sh) installs when "
        "--version is not given. Empty asks the GitHub releases API, and "
        "falls back to the version the script was stamped with at release "
        "time. Read by the installer only; nothing in the running platform "
        "resolves its own version from the environment.",
        since="unreleased",
        restart_required=False,
        restart_units=(),
    )
    installer_owner_name: str = declare(
        "",
        "GENUS_OWNER_NAME",
        "Operator name the one-line installer passes to `genus init "
        "--owner-name`. Required with --yes, because a non-interactive "
        "install has nowhere to ask.",
        since="unreleased",
        restart_required=False,
        restart_units=(),
    )
    installer_owner_email: str = declare(
        "",
        "GENUS_OWNER_EMAIL",
        "Operator email the one-line installer passes to `genus init "
        "--owner-email`. Required with --yes, for the same reason.",
        since="unreleased",
        restart_required=False,
        restart_units=(),
    )


# ---------------------------------------------------------------------------
# ops
# ---------------------------------------------------------------------------


class OpsSettings(SettingsGroup):
    """Backups, restores, SLO probes, alert delivery and the volume guard.

    These are read by shell, not by Python. That is why they were the last
    thing anyone declared, and it is also why they matter: the controls that
    decide whether a backup exists, whether a restore works and whether anyone
    is paged all live in here. An operator configuring one has exactly the same
    problem as an operator configuring the engine.

    Most of the ``*_CMD`` entries are seams the test suites substitute so a
    guardrail can be exercised off a real systemd host; they are documented
    because an operator on an unusual host may legitimately need them.

    Two programs watch the SLOs and their variables look alike. The
    ``ROBOTHOR_SLO_*`` names here belong to ``scripts/slo_probe.sh``; the ones
    in ``substrate`` (``ROBOTHOR_SLO_OS_USER``, ``..._HEARTBEAT_AGENT``,
    ``..._JOURNALCTL_CMD``, ``..._KEY_POOL_CMD``) belong to the Python
    ``scripts/guardrail_watch.py``. Each variable is declared exactly once, in
    the group matching the reader that actually consumes it.
    """

    #: Nothing holds these: a timer or a shell script reads them when it runs,
    #: so the next invocation picks a change up without a restart.
    restart_units: ClassVar[tuple[str, ...]] = ()

    # --- PATH and interpreter plumbing ------------------------------------
    extra_path: str = declare(
        "",
        "ROBOTHOR_EXTRA_PATH",
        "Directory prepended to PATH before the guardrail scripts pin their "
        "own. A test seam: the suites point it at stub binaries.",
    )
    fixed_path: str = declare(
        "",
        "ROBOTHOR_FIXED_PATH",
        "PATH the cron wrapper captured at start and restores for the job it "
        "runs, so a cron entry does not inherit cron's near-empty PATH.",
    )
    python: str = declare(
        "",
        "ROBOTHOR_PYTHON",
        "Interpreter the restore drill runs its built-in notifier with. Empty "
        "means the repository's own venv.",
    )
    systemctl: str = declare(
        "",
        "ROBOTHOR_SYSTEMCTL",
        "systemctl the instance doctor interrogates for unit enabled/active "
        "state. Empty means the doctor skips the systemd checks.",
    )
    secrets_file: str = declare(
        "/run/robothor/secrets.env",
        "ROBOTHOR_SECRETS_FILE",
        "Decrypted secrets file the cron wrapper and the alert sender source. "
        "It lives on tmpfs; a process that starts before it exists comes up "
        "with no credentials at all and fails closed.",
    )
    instance_env: str = declare(
        "/etc/robothor/robothor.env",
        "ROBOTHOR_INSTANCE_ENV",
        "EnvironmentFile the cron wrapper sources so a cron job sees the same "
        "configuration the systemd units do.",
    )
    restart_request_dir: str = declare(
        "/run/robothor/restart-requests",
        "ROBOTHOR_RESTART_REQUEST_DIR",
        "Directory the restart handler watches for per-unit restart requests.",
    )
    restart_legacy_request: str = declare(
        "/run/robothor/restart-request",
        "ROBOTHOR_RESTART_LEGACY_REQUEST",
        "Single-file restart request the handler still honours, from before "
        "requests became one file per unit.",
    )
    restart_lock: str = declare(
        "/run/lock/robothor-restart.lock",
        "ROBOTHOR_RESTART_LOCK",
        "Lock the restart handler and `install-units.sh --restart` both take, "
        "so neither can supersede the other's restart transaction.",
    )

    # --- alert delivery ---------------------------------------------------
    alert_state_dir: str = declare(
        "/run/robothor/alert-cooldown",
        "ROBOTHOR_ALERT_STATE_DIR",
        "Directory the alert sender keeps per-unit cooldown markers in, so a "
        "flapping unit pages once rather than once per failure.",
    )
    alert_fallback_state_dir: str = declare(
        "",
        "ROBOTHOR_ALERT_FALLBACK_STATE_DIR",
        "Cooldown directory used when the primary one is not writable -- a "
        "read-only /run must not silently disable deduplication.",
    )
    alert_max_attempts: int = declare(
        10,
        "ROBOTHOR_ALERT_MAX_ATTEMPTS",
        "Delivery attempts the alert sender makes before giving up.",
    )
    alert_retry_delay: int = declare(
        30,
        "ROBOTHOR_ALERT_RETRY_DELAY",
        "Seconds between alert delivery attempts.",
    )
    cron_alert_max_attempts: int = declare(
        2,
        "ROBOTHOR_CRON_ALERT_MAX_ATTEMPTS",
        "Delivery attempts for an alert raised by the cron wrapper. Lower "
        "than the default: a cron job must not sit retrying a page.",
    )
    cron_alert_retry_delay: int = declare(
        15,
        "ROBOTHOR_CRON_ALERT_RETRY_DELAY",
        "Seconds between cron-wrapper alert delivery attempts.",
    )
    alert_suppress: str = declare(
        "",
        "ROBOTHOR_ALERT_SUPPRESS",
        "Any non-empty value makes the alert sender drop the alert and say so "
        "on stderr. For a planned maintenance window only -- an instance left "
        "with this set pages for nothing.",
    )
    alert_journal_cmd: str = declare(
        "journalctl",
        "ROBOTHOR_ALERT_JOURNAL_CMD",
        "Command the alert sender reads a failing unit's recent log from, to "
        "put context in the page.",
    )
    alert_journal_tail_bytes: int = declare(
        500,
        "ROBOTHOR_ALERT_JOURNAL_TAIL_BYTES",
        "Bytes of journal tail included in an alert body.",
    )
    telegram_api_base: str = declare(
        "https://api.telegram.org",
        "ROBOTHOR_TELEGRAM_API_BASE",
        "Telegram API base the shell alert sender posts to. Overridable so "
        "the delivery path can be tested without sending a real message.",
    )

    # --- local backups ----------------------------------------------------
    backup_mount: str = declare(
        "/mnt/robothor-backup",
        "ROBOTHOR_BACKUP_MOUNT",
        "Mount point of the backup volume. Every backup job refuses to run "
        "when this is not a real, separate mount.",
    )
    backup_log: str = declare(
        "",
        "ROBOTHOR_BACKUP_LOG",
        "Log file the SSD backup writes to. Empty picks a default under the log directory.",
    )
    basebackup_dir: str = declare(
        "/mnt/robothor-backup/robothor/basebackup",
        "ROBOTHOR_BASEBACKUP_DIR",
        "Directory pg_basebackup writes to and the WAL offsite job reads.",
    )
    basebackup_keep: int = declare(
        3,
        "ROBOTHOR_BASEBACKUP_KEEP",
        "Base backup generations kept on the local volume.",
    )
    wal_keep_days: int = declare(
        8,
        "ROBOTHOR_WAL_KEEP_DAYS",
        "Days of archived WAL kept before pruning. Must outlast the oldest "
        "base backup or that backup cannot be replayed forward.",
    )
    wal_min_free_mb: int = declare(
        5120,
        "ROBOTHOR_WAL_MIN_FREE_MB",
        "Free megabytes the WAL archiver requires before accepting a segment. "
        "Below it the archive command fails, which is what stops PostgreSQL "
        "filling the disk.",
    )
    volume_check: str = declare(
        "",
        "ROBOTHOR_VOLUME_CHECK",
        "Volume probe the backup jobs run before writing. Empty means the "
        "backup-volume-check.sh next to them.",
    )
    volume_probe_timeout: int = declare(
        20,
        "ROBOTHOR_VOLUME_PROBE_TIMEOUT",
        "Seconds one volume-probe step may take. A wedged mount answers "
        "nothing rather than answering 'no', so every step is bounded.",
    )
    volume_require_separate_mount: bool = declare(
        True,
        "ROBOTHOR_VOLUME_REQUIRE_SEPARATE_MOUNT",
        "Require the backup path to be its own mount. Off, a dropped drive "
        "means backups quietly land on the root filesystem instead.",
    )

    # --- backup volume guard ----------------------------------------------
    crypttab: str = declare(
        "/etc/crypttab",
        "ROBOTHOR_CRYPTTAB",
        "crypttab the volume guard resolves the backup container's UUID from.",
    )
    volume_guard_mapper: str = declare(
        "robothor-backup",
        "ROBOTHOR_VOLUME_GUARD_MAPPER",
        "crypttab name of the encrypted backup container the guard reopens.",
    )
    volume_guard_mapper_dir: str = declare(
        "/dev/mapper",
        "ROBOTHOR_VOLUME_GUARD_MAPPER_DIR",
        "Device-mapper directory the guard looks for the container in.",
    )
    volume_guard_dev_dir: str = declare(
        "/dev/disk/by-uuid",
        "ROBOTHOR_VOLUME_GUARD_DEV_DIR",
        "by-uuid directory the guard resolves the backing device through, so "
        "a drive that came back on a different USB path is still found.",
    )
    volume_guard_state_dir: str = declare(
        "/run/robothor/volume-guard",
        "ROBOTHOR_VOLUME_GUARD_STATE_DIR",
        "Directory the volume guard records what it has already paged about.",
    )
    volume_guard_heal: bool = declare(
        True,
        "ROBOTHOR_VOLUME_GUARD_HEAL",
        "Let the guard reopen and remount a dropped backup volume. Off, it "
        "pages and leaves the volume down.",
    )
    volume_guard_repage_seconds: int = declare(
        86400,
        "ROBOTHOR_VOLUME_GUARD_REPAGE_SECONDS",
        "Quiet period before the guard pages again about a volume that is still down.",
    )
    volume_guard_check_cmd: str = declare(
        "",
        "ROBOTHOR_VOLUME_GUARD_CHECK_CMD",
        "Volume probe the guard runs. Empty means backup-volume-check.sh.",
    )
    volume_guard_alert_cmd: str = declare(
        "",
        "ROBOTHOR_VOLUME_GUARD_ALERT_CMD",
        "Pager the guard invokes. Empty means send_failure_alert.sh.",
    )

    # --- offsite ----------------------------------------------------------
    offsite_source: str = declare(
        "/mnt/robothor-backup/robothor/db",
        "ROBOTHOR_OFFSITE_SOURCE",
        "Local dump directory the offsite sync uploads from.",
    )
    offsite_volumes: str = declare(
        "/mnt/robothor-backup/robothor/docker-volumes",
        "ROBOTHOR_OFFSITE_VOLUMES",
        "Local docker-volume dump directory the offsite sync uploads.",
    )
    offsite_dropin_dir: str = declare(
        "",
        "ROBOTHOR_OFFSITE_DROPIN_DIR",
        "systemd drop-in directory the offsite job preserves alongside the "
        "dumps, so a restore brings back the unit configuration too.",
    )
    offsite_log: str = declare(
        "",
        "ROBOTHOR_OFFSITE_LOG",
        "Log file the offsite sync writes to. Empty picks a default under the log directory.",
    )

    # --- restore drill ----------------------------------------------------
    restore_drill_db: str = declare(
        "robothor_restore_drill",
        "ROBOTHOR_RESTORE_DRILL_DB",
        "Scratch database the restore drill restores into. Never the live "
        "one: the drill drops it afterwards.",
    )
    restore_drill_local_dir: str = declare(
        "/mnt/robothor-backup/robothor/db",
        "ROBOTHOR_RESTORE_DRILL_LOCAL_DIR",
        "Local dump directory the drill restores from when no offsite remote is configured.",
    )
    restore_drill_work_dir: str = declare(
        "",
        "ROBOTHOR_RESTORE_DRILL_WORK_DIR",
        "Directory an offsite dump is fetched into for the drill. Empty uses "
        "a temporary directory.",
    )
    restore_drill_drop_timeout: int = declare(
        300,
        "ROBOTHOR_RESTORE_DRILL_DROP_TIMEOUT",
        "Seconds a dropdb of the scratch database may block before the drill "
        "gives up, so a stuck connection cannot hang the drill forever.",
    )
    restore_drill_psql: str = declare(
        "psql",
        "ROBOTHOR_RESTORE_DRILL_PSQL",
        "psql the drill restores with.",
    )
    restore_drill_createdb: str = declare(
        "createdb",
        "ROBOTHOR_RESTORE_DRILL_CREATEDB",
        "createdb the drill makes the scratch database with.",
    )
    restore_drill_dropdb: str = declare(
        "dropdb",
        "ROBOTHOR_RESTORE_DRILL_DROPDB",
        "dropdb the drill cleans the scratch database up with.",
    )
    restore_drill_rclone_cmd: str = declare(
        "rclone",
        "ROBOTHOR_RESTORE_DRILL_RCLONE_CMD",
        "rclone the drill fetches an offsite dump with.",
    )
    restore_drill_notify_cmd: str = declare(
        "",
        "ROBOTHOR_RESTORE_DRILL_NOTIFY_CMD",
        "Command that reports the drill's result. Empty uses the built-in notifier.",
    )

    # --- liveness probe (shell) -------------------------------------------
    liveness_probe_cmd: str = declare(
        "",
        "ROBOTHOR_LIVENESS_PROBE_CMD",
        "Command that decides whether the engine is alive. Empty uses the built-in curl probe.",
    )
    liveness_alert_cmd: str = declare(
        "",
        "ROBOTHOR_LIVENESS_ALERT_CMD",
        "Pager the liveness probe invokes. Empty means send_failure_alert.sh.",
    )
    liveness_stuck_age_seconds: int = declare(
        1800,
        "ROBOTHOR_LIVENESS_STUCK_AGE_SECONDS",
        "How long a .stuck marker may stand before the probe treats it as a "
        "failure in its own right, so a wedged restart cannot look healthy.",
    )

    # --- boot guard -------------------------------------------------------
    boot_history: str = declare(
        "/var/lib/robothor/boot-history",
        "ROBOTHOR_BOOT_HISTORY",
        "File the boot guard records recent boots in to detect a boot loop.",
    )
    inhibit_flag: str = declare(
        "/run/robothor/INHIBIT_INFERENCE",
        "ROBOTHOR_INHIBIT_FLAG",
        "Marker whose presence stops the box taking on inference work -- what "
        "the boot guard and the thermal shedder drop to halt the fleet.",
    )

    # --- thermal ----------------------------------------------------------
    thermal_throttle_pct: int = declare(
        50,
        "ROBOTHOR_THERMAL_THROTTLE_PCT",
        "CPU frequency cap (percent) the thermal guard applies once the "
        "throttle threshold is crossed.",
    )

    # --- SLO probe --------------------------------------------------------
    slo_local_dump_dir: str = declare(
        "/mnt/robothor-backup/robothor/db",
        "ROBOTHOR_SLO_LOCAL_DUMP_DIR",
        "Nightly dump directory the SLO probe checks the freshness of.",
    )
    slo_local_dump_max_hours: int = declare(
        26,
        "ROBOTHOR_SLO_LOCAL_DUMP_MAX_HOURS",
        "Age budget for the nightly local dump before the SLO breaches.",
    )
    slo_offsite_max_hours: int = declare(
        26,
        "ROBOTHOR_SLO_OFFSITE_MAX_HOURS",
        "Age budget for the offsite copy before the SLO breaches.",
    )
    slo_basebackup_dir: str = declare(
        "",
        "ROBOTHOR_SLO_BASEBACKUP_DIR",
        "Base backup directory the SLO probe checks. Empty falls back to ROBOTHOR_BASEBACKUP_DIR.",
    )
    slo_basebackup_max_hours: int = declare(
        192,
        "ROBOTHOR_SLO_BASEBACKUP_MAX_HOURS",
        "Age budget for the newest base backup (192h = 8 days).",
    )
    slo_liveness_max_hours: int = declare(
        1,
        "ROBOTHOR_SLO_LIVENESS_MAX_HOURS",
        "How stale the liveness probe's last run may be before it counts as not running at all.",
    )
    slo_guardrail_watch_max_hours: int = declare(
        26,
        "ROBOTHOR_SLO_GUARDRAIL_WATCH_MAX_HOURS",
        "How stale the guardrail watcher's last run may be before breaching.",
    )
    slo_backup_cooldown_seconds: int = declare(
        43200,
        "ROBOTHOR_SLO_BACKUP_COOLDOWN_SECONDS",
        "Quiet period between repeat pages about the backup SLO. The probe "
        "runs hourly, so without a cooldown one breach pages 24 times a day.",
    )
    slo_heartbeat_cooldown_seconds: int = declare(
        43200,
        "ROBOTHOR_SLO_HEARTBEAT_COOLDOWN_SECONDS",
        "Quiet period between repeat pages about the heartbeat SLO.",
    )
    slo_llm_cooldown_seconds: int = declare(
        21600,
        "ROBOTHOR_SLO_LLM_COOLDOWN_SECONDS",
        "Quiet period between repeat pages about LLM availability.",
    )
    slo_guardrail_cooldown_seconds: int = declare(
        43200,
        "ROBOTHOR_SLO_GUARDRAIL_COOLDOWN_SECONDS",
        "Quiet period between repeat pages about the guardrail-watch SLO.",
    )
    slo_liveness_cooldown_seconds: int = declare(
        43200,
        "ROBOTHOR_SLO_LIVENESS_COOLDOWN_SECONDS",
        "Quiet period between repeat pages about the liveness SLO.",
    )
    slo_db: str = declare(
        "",
        "ROBOTHOR_SLO_DB",
        "Database the DB-backed SLOs query. Empty falls back to PGDATABASE, then ROBOTHOR_DB_NAME.",
    )
    slo_db_checks: bool = declare(
        True,
        "ROBOTHOR_SLO_DB_CHECKS",
        "Run the DB-backed SLOs (heartbeat delivery and LLM availability). "
        "Off leaves both UNMEASURED and is for tests only -- the probe says "
        "so loudly on every run.",
    )
    slo_probe_timeout: int = declare(
        20,
        "ROBOTHOR_SLO_PROBE_TIMEOUT",
        "Seconds one disk step of the probe may take. A dropped mount hangs "
        "rather than erroring, so every step is bounded.",
    )
    slo_uptime_file: str = declare(
        "/proc/uptime",
        "ROBOTHOR_SLO_UPTIME_FILE",
        "Where the probe reads host uptime from, so it does not breach an SLO "
        "for a window the box spent powered off.",
    )
    slo_alert_cmd: str = declare(
        "",
        "ROBOTHOR_SLO_ALERT_CMD",
        "Pager the SLO probe invokes. Empty means send_failure_alert.sh.",
    )
    slo_psql_cmd: str = declare(
        "",
        "ROBOTHOR_SLO_PSQL_CMD",
        "psql the DB-backed SLOs run through. Empty uses the database hop.",
    )
    slo_rclone_cmd: str = declare(
        "rclone",
        "ROBOTHOR_SLO_RCLONE_CMD",
        "rclone the probe lists the offsite copy with.",
    )
    slo_systemctl_cmd: str = declare(
        "systemctl",
        "ROBOTHOR_SLO_SYSTEMCTL_CMD",
        "systemctl the probe reads unit timestamps from.",
    )
    slo_runuser_cmd: str = declare(
        "runuser",
        "ROBOTHOR_SLO_RUNUSER_CMD",
        "Command the probe hops to the database account with.",
    )
    slo_getent_cmd: str = declare(
        "getent",
        "ROBOTHOR_SLO_GETENT_CMD",
        "Command the probe proves the database account exists with, so a "
        "missing account is reported rather than read as a passing check.",
    )
    slo_id_cmd: str = declare(
        "id",
        "ROBOTHOR_SLO_ID_CMD",
        "Command the probe checks its own identity with, deciding whether it "
        "needs the runuser hop at all.",
    )
    slo_volume_check_cmd: str = declare(
        "",
        "ROBOTHOR_SLO_VOLUME_CHECK_CMD",
        "Volume probe the SLO check runs; the dump directory is appended to "
        "it. Empty means backup-volume-check.sh --ro.",
    )


# ---------------------------------------------------------------------------
# root
# ---------------------------------------------------------------------------


class AutonomySettings(SettingsGroup):
    """Host paths and secure enrollment for personal automation."""

    enabled: bool = declare(
        False,
        "ROBOTHOR_AUTONOMY_ENABLED",
        "Whether this instance offers personal automation at all: delegated accounts, "
        "applications and purchases under standing grants. Off by default, and off means "
        "absent — no dashboard page, no autonomy paragraph on any agent's system prompt, "
        "no autonomy wording in the browser tool schema, and no database lookup to decide. "
        "Turning it on only makes the feature reachable; each owner still enrols, switches "
        "execution on and writes a grant naming the agents it covers.",
    )

    dashboard_origin: str = declare(
        "",
        "ROBOTHOR_AUTONOMY_DASHBOARD_ORIGIN",
        "Public HTTPS origin of the authenticated dashboard for secure enrollment links. "
        "Empty returns a relative account path; never use a merchant-provided destination.",
    )

    restart_units: ClassVar[tuple[str, ...]] = (
        "robothor-autonomy",
        "robothor-engine",
        "robothor-bridge",
    )
    chromium_executable: str = declare(
        "",
        "ROBOTHOR_AUTONOMY_CHROMIUM_EXECUTABLE",
        "Sandbox-capable Chromium executable for protected browsing. Empty uses system Chromium, "
        "then Playwright's installed browser. Requires the host's user-namespace policy.",
    )
    socket: str = declare(
        "/run/robothor-autonomy/broker.sock",
        "ROBOTHOR_AUTONOMY_SOCKET",
        "Private Unix socket shared by the protected browser service and its authenticated clients. "
        "Its parent directory must be owned by the service user with mode 0700.",
    )
    terms_retention_days: int = declare(
        365,
        "ROBOTHOR_AUTONOMY_TERMS_RETENTION_DAYS",
        "How long a terms or receipt observation is kept before it is deleted outright. These "
        "hold the rendered review page — the owner's name, date of birth, address and the "
        "answers they gave a website — sealed with a key derived from the vault master key. "
        "The owner can also erase one at any time from the operation's page, which keeps the "
        "audit fact and drops the content. 0 disables the sweep and keeps them forever.",
    )
    payment_event_retention_days: int = declare(
        2555,
        "ROBOTHOR_AUTONOMY_PAYMENT_EVENT_RETENTION_DAYS",
        "How long a payment event is kept. Seven years by default, because these are financial "
        "records and a jurisdiction may require them for that long. NOT swept automatically: a "
        "payment position is reconstructed from its whole event log, so deleting part of one "
        "silently rewrites what was charged. Deleting them is an operator action against a "
        "closed operation, and the window above is the documented policy for it.",
    )


class CodingSettings(SettingsGroup):
    """The coding-job driver: Claude Code or Codex CLI (robothor/engine/coding/)."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    backend: str = declare(
        "claude_code",
        "ROBOTHOR_CODING_BACKEND",
        "CLI backend for delegated coding and review jobs: `claude_code` (default) or "
        "`codex` (the Codex CLI with ChatGPT subscription auth). A model prefixed with "
        "`codex/` selects `codex` regardless of this setting.",
        restart_required=False,
        since="unreleased",
    )
    claude_bin: str = declare(
        "",
        "ROBOTHOR_CLAUDE_BIN",
        "The Claude Code CLI a coding job runs. Empty looks for `claude` on PATH, then "
        "~/.local/bin/claude (where the native installer puts it).",
        restart_required=False,
        since="unreleased",
    )
    claude_code_auth: str = declare(
        "auto",
        "ROBOTHOR_CLAUDE_CODE_AUTH",
        "How a coding job authenticates. `auto` (the default) uses the "
        "CLAUDE_CODE_OAUTH_TOKEN stored by `robothor claude-code login` when there is one, "
        "otherwise the Claude Code login the engine's user already has on this host. "
        "`token` requires the stored token; `host` always uses the host login. The host "
        "login needs ~/.claude writable by the engine unit; personal settings, plugins and "
        "MCP servers are excluded either way.",
        restart_required=False,
        since="unreleased",
    )
    claude_code_model: str = declare(
        "",
        "ROBOTHOR_CLAUDE_CODE_MODEL",
        "Model alias a coding job uses when the agent names none (sonnet, opus, ...). "
        "Empty uses the Claude Code CLI's own default.",
        restart_required=False,
        since="unreleased",
    )
    max_budget_usd: float = declare(
        5.0,
        "ROBOTHOR_CLAUDE_CODE_MAX_BUDGET_USD",
        "Default dollar cap for one coding job across all its rounds, when the agent "
        "names none. Each round is told only what is left.",
        restart_required=False,
        since="unreleased",
    )
    max_turns: int = declare(
        80,
        "ROBOTHOR_CLAUDE_CODE_MAX_TURNS",
        "Claude Code turns allowed in one round of a coding job (--max-turns).",
        restart_required=False,
        since="unreleased",
    )
    round_timeout_s: float = declare(
        3600.0,
        "ROBOTHOR_CLAUDE_CODE_ROUND_TIMEOUT",
        "Seconds one Claude Code round may run before its process group is killed. "
        "A killed round still counts, and the next one resumes the same session.",
        restart_required=False,
        since="unreleased",
    )
    verify_timeout_s: float = declare(
        900.0,
        "ROBOTHOR_CODING_VERIFY_TIMEOUT",
        "Seconds a coding job's acceptance verify_command may run before it is killed "
        "and counted as a failure.",
        restart_required=False,
        since="unreleased",
    )
    max_concurrent: int = declare(
        2,
        "ROBOTHOR_CODING_MAX_CONCURRENT",
        "Coding jobs one tenant may run at once; more wait as `queued`.",
        since="unreleased",
    )
    worktree_root: str = declare(
        "",
        "ROBOTHOR_CODING_WORKTREE_ROOT",
        "Where coding jobs' git worktrees are created, one directory per job. Empty means "
        "<workspace>/.genus/worktrees. Must be writable by the engine: under the shipped "
        "unit that means inside the workspace or a ReadWritePaths= drop-in.",
        restart_required=False,
        since="unreleased",
    )
    repo_roots: str = declare(
        "",
        "ROBOTHOR_CODING_REPO_ROOTS",
        "Path-separated directories a coding job's repo_path must sit under. REQUIRED: "
        "empty refuses every claude_code_start. The live workspace itself, the service "
        "user's home itself, and any directory containing either are refused even under "
        "a root. The job still works only in its own worktree and never on main/master.",
        restart_required=False,
        since="unreleased",
    )
    workspace: str = declare(
        "",
        "ROBOTHOR_CODING_WORKSPACE",
        "Directory claude_code_repo_prepare clones repositories into, one per remote at "
        "<dir>/<owner>/<repo>, created on first use. Empty turns claude_code_repo_prepare off. "
        "When set it is also a repo root for claude_code_start, in addition to "
        "ROBOTHOR_CODING_REPO_ROOTS.",
        restart_required=False,
        since="unreleased",
    )
    remotes: str = declare(
        "",
        "ROBOTHOR_CODING_REMOTES",
        "Comma-separated remotes claude_code_repo_prepare may clone and claude_code_publish may "
        "push to: owner/repo (a GitHub repository) or a full clone URL. Empty refuses "
        "every remote.",
        restart_required=False,
        since="unreleased",
    )
    sandbox: str = declare(
        "required",
        "ROBOTHOR_CODING_SANDBOX",
        "`required` (the default) runs a coding job's Bash inside Claude Code's sandbox and "
        "fails the job where the sandbox cannot start. `off` sends no sandbox settings, for "
        "hosts that cannot run bubblewrap (containers without user namespaces): the job's "
        "Bash then runs with the engine's own access, and only the Edit/Write and secret-path "
        "permission rules still apply. Any other value is treated as `required`.",
        restart_required=False,
        since="unreleased",
    )
    allowed_domains: str = declare(
        "",
        "ROBOTHOR_CODING_ALLOWED_DOMAINS",
        "Comma-separated domains a code-mode job's sandboxed shell may reach (for "
        "example pypi.org,files.pythonhosted.org). Empty means no network at all. "
        "review and readonly jobs never have network, whatever this says.",
        restart_required=False,
        since="unreleased",
    )
    retention_days: int = declare(
        7,
        "ROBOTHOR_CODING_RETENTION_DAYS",
        "Days a finished coding job's private config directory and genus/cc-* branch, "
        "and a failed code job's worktree, are kept before the reaper removes them. "
        "Merge or push a job's branch before then. A review or read-only job never "
        "keeps its worktree, failed or not.",
        restart_required=False,
        since="unreleased",
    )
    git_name: str = declare(
        "",
        "ROBOTHOR_CODING_GIT_NAME",
        "Author name on coding-job commits. Empty uses the target repository's "
        "user.name, then a generic agent name.",
        restart_required=False,
        since="unreleased",
    )
    git_email: str = declare(
        "",
        "ROBOTHOR_CODING_GIT_EMAIL",
        "Author email on coding-job commits. Empty uses the target repository's "
        "user.email, then a generic placeholder address.",
        restart_required=False,
        since="unreleased",
    )


class PrReviewSettings(SettingsGroup):
    """The pr-reviewer suite: intake, review jobs and posting (robothor/pr_review/)."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    repos: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_REPOS",
        "Comma-separated owner/repo list the pr-reviewer watches (with "
        "ROBOTHOR_PR_REVIEW_WATCH_REPOS) and its ticket prefixes. Not a limit on "
        "requests: a pull request requesting the bot login's review, asked for by the "
        "operator, or linked in the Chat space is reviewed in any repository the token "
        "can read (a Chat link counts for these repositories, other repositories of "
        "their owners, and pull requests already tracked). An entry may carry its ticket "
        "prefix as owner/repo:PREFIX (another review bot's ALLOWED_REPOS format).",
        restart_required=False,
        since="unreleased",
    )
    watch_repos: bool = declare(
        False,
        "ROBOTHOR_PR_REVIEW_WATCH_REPOS",
        "Review every open, non-draft pull request in the configured repositories, and "
        "re-review when its head moves. False reviews a pull request only once someone "
        "asked: it requests the bot login's review, its link is posted in the Chat space, "
        "or the operator asks. A pull request that was asked for is then re-reviewed when "
        "its head moves, without asking again.",
        restart_required=False,
        since="unreleased",
    )
    watch_orgs: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_WATCH_ORGS",
        "Comma-separated GitHub organisation logins whose every non-archived repository "
        "the token can read is watched, so a new repository is reviewed from its first "
        "pull request. Pull requests already open when an organisation is first watched "
        "are baselined: reviewed only after a push, a review request or a Chat link. "
        "Independent of ROBOTHOR_PR_REVIEW_WATCH_REPOS. Empty watches no organisation.",
        restart_required=False,
        since="unreleased",
    )
    exclude_repos: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS",
        "Comma-separated owner/repo list (any case) never watched through "
        "ROBOTHOR_PR_REVIEW_WATCH_ORGS and not accepted by the owner rule for Chat links. "
        "Repositories in ROBOTHOR_PR_REVIEW_REPOS, pull requests already tracked and review "
        "requests are unaffected.",
        restart_required=False,
        since="unreleased",
    )
    bot_login: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_BOT_LOGIN",
        "GitHub login whose requested reviews are picked up, from any repository the token "
        "can read. Empty skips the requested-review source.",
        restart_required=False,
        since="unreleased",
    )
    peer_logins: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_PEER_LOGINS",
        "GitHub logins (comma-separated) of other automated reviewers paired with this one "
        "on the same pull requests. Nothing a peer wrote reaches the review prompt, so each "
        "opinion is independent, and a peer's reply on a finding never queues a re-review. "
        "Empty means no peer.",
        restart_required=False,
        since="unreleased",
    )
    chat_space: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_CHAT_SPACE",
        "Google Chat space resource names (spaces/..., comma-separated for several) watched "
        "for pull-request links and re-review requests; results are announced in the "
        "original thread, in the space it was posted in. Empty, with "
        "ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES off, disables the Chat source.",
        restart_required=False,
        since="unreleased",
    )
    chat_self_users: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS",
        "Comma-separated Chat user resource names (users/...) whose messages are the "
        "reviewer's own and are never treated as requests.",
        restart_required=False,
        since="unreleased",
    )
    chat_all_spaces: bool = declare(
        False,
        "ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES",
        "Also watch every Google Chat space (not direct messages or group chats) the "
        "signed-in Google account is a member of, so adding the account to a space is all "
        "it takes. The list is refreshed every 10 minutes; the spaces in "
        "ROBOTHOR_PR_REVIEW_CHAT_SPACE keep their behaviour and are polled first. Set "
        "ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS with it. False watches only the listed spaces.",
        restart_required=False,
        since="unreleased",
    )
    chat_exclude_spaces: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES",
        "Comma-separated Chat spaces (spaces/...) that ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES "
        "never watches. A space listed in ROBOTHOR_PR_REVIEW_CHAT_SPACE is still watched.",
        restart_required=False,
        since="unreleased",
    )
    chat_lookback_minutes: int = declare(
        60,
        "ROBOTHOR_PR_REVIEW_CHAT_LOOKBACK_MINUTES",
        "On the first poll of a Chat space, how far back to read. Later polls continue "
        "from the stored cursor.",
        restart_required=False,
        since="unreleased",
    )
    approved_reaction: str = declare(
        "\U0001f44d",
        "ROBOTHOR_PR_REVIEW_APPROVED_REACTION",
        "Emoji that replaces the claim reaction on the Chat message when its pull request "
        "is approved. Empty leaves the claim reaction in place.",
        restart_required=False,
        since="unreleased",
    )
    guidelines_path: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_GUIDELINES_PATH",
        "Instance review-guidelines file (e.g. <workspace>/brain/pr-review-guidelines.md). "
        "When set and readable, its content replaces the pr-review skill's generic "
        "guidelines in every review prompt; re-read for every review.",
        restart_required=False,
        since="unreleased",
    )
    review_effort: str = declare(
        "high",
        "ROBOTHOR_PR_REVIEW_EFFORT",
        "Claude Code --effort for review jobs: low, medium, high, xhigh or max. Empty "
        "leaves the CLI's default.",
        restart_required=False,
        since="unreleased",
    )
    review_max_turns: int = declare(
        80,
        "ROBOTHOR_PR_REVIEW_MAX_TURNS",
        "Claude Code turns one review round may take (--max-turns).",
        restart_required=False,
        since="unreleased",
    )
    deep_lines: int = declare(
        1500,
        "ROBOTHOR_PR_REVIEW_DEEP_LINES",
        "Changed lines (additions plus deletions) from which a review goes deep: "
        "ROBOTHOR_PR_REVIEW_DEEP_EFFORT and a full read of the diff before the result.",
        restart_required=False,
        since="unreleased",
    )
    deep_effort: str = declare(
        "xhigh",
        "ROBOTHOR_PR_REVIEW_DEEP_EFFORT",
        "Claude Code --effort for a deep review (low, medium, high, xhigh or max). Never "
        "lowers ROBOTHOR_PR_REVIEW_EFFORT.",
        restart_required=False,
        since="unreleased",
    )
    review_round_timeout_s: float = declare(
        1800.0,
        "ROBOTHOR_PR_REVIEW_ROUND_TIMEOUT",
        "Seconds one review round may run before Claude Code is killed.",
        restart_required=False,
        since="unreleased",
    )
    claim_reaction: str = declare(
        "\U0001f440",
        "ROBOTHOR_PR_REVIEW_CLAIM_REACTION",
        "Emoji reacted on a Chat message when its pull request or re-review is queued. "
        "Empty reacts with nothing.",
        restart_required=False,
        since="unreleased",
    )
    telegram_digest: bool = declare(
        False,
        "ROBOTHOR_PR_REVIEW_TELEGRAM_DIGEST",
        "pr_review_work sends a one-line Telegram digest per posted review (and per "
        "failure on a pull request with no Chat thread) to ROBOTHOR_TELEGRAM_CHAT_ID.",
        restart_required=False,
        since="unreleased",
    )
    require_ticket: bool = declare(
        False,
        "ROBOTHOR_PR_REVIEW_REQUIRE_TICKET",
        "A pull request with no ticket key in its title, branch, description or commit "
        "messages gets a blocking [no-ticket] finding and is never approved. Applies to "
        "the repositories in ROBOTHOR_PR_REVIEW_REPOS and those with their own prefix; "
        "one reviewed only on request, with no prefix of its own, is not blocked.",
        restart_required=False,
        since="unreleased",
    )
    ticket_prefixes: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_TICKET_PREFIXES",
        "Ticket key prefixes the reviewer links pull requests to: owner/repo:PREFIX "
        "entries apply to that repository, bare PREFIX entries (e.g. ABC) to every "
        "repository without its own, comma-separated. Empty accepts any uppercase KEY-123.",
        restart_required=False,
        since="unreleased",
    )
    blocking_event: str = declare(
        "REQUEST_CHANGES",
        "ROBOTHOR_PR_REVIEW_BLOCKING_EVENT",
        "Review event posted when a blocker or major finding remains: REQUEST_CHANGES, "
        "or COMMENT for a reviewer that should never block a merge. Never APPROVE.",
        restart_required=False,
        since="unreleased",
    )
    max_concurrent: int = declare(
        6,
        "ROBOTHOR_PR_REVIEW_MAX_CONCURRENT",
        "Review tasks the intake keeps open at once; further pull requests wait and are "
        "queued on a later poll. Above ROBOTHOR_PR_REVIEW_WORKERS, so the next review is "
        "ready the moment a worker frees.",
        restart_required=False,
        since="unreleased",
    )
    workers: int = declare(
        3,
        "ROBOTHOR_PR_REVIEW_WORKERS",
        "Reviews pr_review_work runs at once. Each is a Claude Code job, so "
        "ROBOTHOR_CODING_MAX_CONCURRENT must be at least this (one more leaves a slot "
        "for other coding work), or the extra reviews wait as queued jobs.",
        restart_required=False,
        since="unreleased",
    )
    status_file: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_STATUS_FILE",
        "Markdown file pr_review_work rewrites after each run with what it reviewed. "
        "Empty means <workspace>/brain/memory/pr-reviewer-status.md.",
        restart_required=False,
        since="unreleased",
    )
    agent_id: str = declare(
        "pr-reviewer",
        "ROBOTHOR_PR_REVIEW_AGENT",
        "Agent the intake assigns review tasks to.",
        restart_required=False,
        since="unreleased",
    )
    clone_root: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_CLONE_ROOT",
        "Where pr_review_prepare keeps one clone per reviewed repository. Empty means "
        "<workspace>/.genus/pr-review/repos. When ROBOTHOR_CODING_REPO_ROOTS is set it "
        "must include this directory.",
        restart_required=False,
        since="unreleased",
    )
    review_model: str = declare(
        "opus",
        "ROBOTHOR_PR_REVIEW_MODEL",
        "Model for review jobs. Under the default `claude_code` backend this is a Claude "
        "Code alias (default `opus`); under `ROBOTHOR_CODING_BACKEND=codex` (or with a "
        "`codex/` prefix) it is a Codex CLI model id. Empty uses the backend's default. "
        "The model actually used is named in each review's footer.",
        restart_required=False,
        since="unreleased",
    )
    review_budget_usd: float = declare(
        25.0,
        "ROBOTHOR_PR_REVIEW_BUDGET_USD",
        "Dollar cap for one review job across its rounds. On a Claude subscription this "
        "is the CLI's notional cost, a runaway guard rather than a bill.",
        restart_required=False,
        since="unreleased",
    )
    stale_after_minutes: int = declare(
        180,
        "ROBOTHOR_PR_REVIEW_STALE_AFTER_MINUTES",
        "A review queued or running this long without being finalized is marked failed, "
        "so a lost task never holds a concurrency slot forever.",
        restart_required=False,
        since="unreleased",
    )
    skip_labels: str = declare(
        "",
        "ROBOTHOR_PR_REVIEW_SKIP_LABELS",
        "Comma-separated pull-request labels that skip the review entirely. Empty (the "
        "default) skips by label never: anyone who can label a pull request could "
        "otherwise switch its review off.",
        restart_required=False,
        since="unreleased",
    )
    retry_cooldown_minutes: int = declare(
        60,
        "ROBOTHOR_PR_REVIEW_RETRY_COOLDOWN_MINUTES",
        "A failed review is retried on the same head after this long, at most 3 attempts "
        "per head; a new head is retried at once.",
        restart_required=False,
        since="unreleased",
    )


class WorkspaceSettings(SettingsGroup):
    """Which mail and calendar backend serves the gws_* tools (robothor/workspace/)."""

    restart_units: ClassVar[tuple[str, ...]] = ("robothor-engine",)

    workspace_provider: Literal["google", "microsoft365"] = declare(
        "google",
        "ROBOTHOR_WORKSPACE_PROVIDER",
        "Mail and calendar backend behind the gws_* tools: `google` (the gws CLI) or "
        "`microsoft365` (Microsoft Graph with an Entra app-only credential stored in the "
        "vault under workspace/microsoft365/). Under `microsoft365` the mail tools serve the "
        "assistant's Exchange mailbox and the calendar tools refuse until the Microsoft 365 "
        "calendar ships.",
        since="unreleased",
    )
    m365_assistant_mailbox: str = declare(
        "",
        "ROBOTHOR_M365_ASSISTANT_MAILBOX",
        "The assistant's own Exchange Online mailbox (user principal name or SMTP address) "
        "when the workspace provider is microsoft365. Mail is sent from it and its inbox is "
        "read.",
        since="unreleased",
    )
    m365_owner_mailbox: str = declare(
        "",
        "ROBOTHOR_M365_OWNER_MAILBOX",
        "The operator's Exchange Online mailbox when the workspace provider is microsoft365. "
        "Its calendar is the one the assistant reads and edits for the operator.",
        since="unreleased",
    )
    m365_scope_canary_mailbox: str = declare(
        "",
        "ROBOTHOR_M365_SCOPE_CANARY_MAILBOX",
        "A mailbox in the same Microsoft 365 tenant that the app must NOT be able to read. "
        "The doctor tries it to prove Exchange RBAC for Applications scopes the grant to the "
        "assistant and owner mailboxes; a readable canary is an error. Empty skips the check.",
        since="unreleased",
    )
    m365_ingest_interval_seconds: int = declare(
        60,
        "ROBOTHOR_M365_INGEST_INTERVAL_SECONDS",
        "Seconds between Microsoft 365 ingest rounds when the workspace provider is "
        "microsoft365: each round reads the assistant inbox's and the owner calendar's "
        "Graph delta, publishes email.new / calendar.* events for what is new and merges new "
        "mail into the email log. The doctor's ingest-freshness check allows three intervals. "
        "Has no effect on google, where the instance's own sync scripts publish these events.",
        since="unreleased",
    )
    gmail_push_enabled: bool = declare(
        False,
        "ROBOTHOR_GMAIL_PUSH_ENABLED",
        "Ingest the assistant's Gmail inbox on push when the workspace provider is google: a "
        "Pub/Sub push to the google_oidc webhook channel wakes one Gmail history round, which "
        "publishes email.new for each new unread inbox message, merges it into the email log "
        "and logs it to the CRM. Turn off the instance sync script's mail half first, or every "
        "message is published twice. Has no effect on microsoft365.",
        since="unreleased",
    )
    gmail_push_mailbox: str = declare(
        "",
        "ROBOTHOR_GMAIL_PUSH_MAILBOX",
        "The Gmail address gws is signed in as, when Gmail push is on. Pushes for any other "
        "address are ignored. Empty means the address Gmail's profile reports at start.",
        since="unreleased",
    )
    gmail_push_topic: str = declare(
        "",
        "ROBOTHOR_GMAIL_PUSH_TOPIC",
        "The Pub/Sub topic Gmail publishes inbox changes to (projects/<project>/topics/<topic>), "
        "when Gmail push is on. The engine calls Gmail's users.watch on it at start and daily. "
        "Empty means the watch is renewed elsewhere and the engine only consumes pushes.",
        since="unreleased",
    )
    gmail_push_stream: str = declare(
        "gmail",
        "ROBOTHOR_GMAIL_PUSH_STREAM",
        "The event-bus stream the google_oidc webhook channel for Gmail publishes to (its "
        "`stream:` in webhooks.yaml). The Gmail push consumer reads it.",
        since="unreleased",
    )
    workspace_email_log_path: str = declare(
        "",
        "ROBOTHOR_EMAIL_LOG_PATH",
        "The email-log.json the platform's mail ingest merges new messages into (the file the "
        "dashboards read). Empty means <workspace>/brain/memory/email-log.json.",
        since="unreleased",
    )
    workspace_triage_inbox_path: str = declare(
        "",
        "ROBOTHOR_TRIAGE_INBOX_PATH",
        "The triage-inbox.json the platform's Microsoft 365 ingest rebuilds after new mail and "
        "every five minutes: the pending email, calendar and jira items the email classifier "
        "and calendar monitor read. Empty means triage-inbox.json beside the email log. Has no "
        "effect on google, where the instance's own sync script writes it.",
        since="unreleased",
    )


class IntegrationSettings(SettingsGroup):
    """External systems the instance watches (robothor/integrations/)."""

    n8n_enabled: bool = declare(
        False,
        "ROBOTHOR_N8N_ENABLED",
        "Watch an external n8n instance: the engine's scheduler leader polls its workflows "
        "and failed executions, keeps a snapshot for the dashboard and the n8n_* agent "
        "tools, and notifies the main agent once per failed execution. Off: nothing is "
        "polled and the n8n section reads not configured.",
        since="unreleased",
    )
    n8n_base_url: str = declare(
        "",
        "ROBOTHOR_N8N_BASE_URL",
        "Root URL of the n8n instance, e.g. https://n8n.example.com (no /api/v1). The poller "
        "calls its public API under it, and execution links in notifications point into it.",
        since="unreleased",
    )
    n8n_api_key: str = declare(
        "",
        "ROBOTHOR_N8N_API_KEY",
        "An n8n public-API key (Settings > n8n API in n8n), sent as X-N8N-API-KEY. Resolved "
        "vault-first. Read-only use: the monitor never changes a workflow.",
        secret=True,
        since="unreleased",
    )
    n8n_poll_seconds: int = declare(
        120,
        "ROBOTHOR_N8N_POLL_SECONDS",
        "Seconds between n8n polls (minimum 30). The doctor's poll-freshness check and the "
        "dashboard's status allow three intervals before a snapshot counts as stale.",
        restart_required=False,
        since="unreleased",
    )
    n8n_allow_insecure_http: bool = declare(
        False,
        "ROBOTHOR_N8N_ALLOW_INSECURE_HTTP",
        "Let ROBOTHOR_N8N_BASE_URL be plain http:// on a host that is not loopback, for a "
        "self-hosted n8n reachable only on a private network. Off: the base URL must be "
        "https:// (http:// only for localhost), because the API key travels in every request.",
        since="unreleased",
    )
    datadog_api_key: str = declare(
        "",
        "ROBOTHOR_DATADOG_API_KEY",
        "The Datadog API key Genus reads the shared Datadog account with, sent as DD-API-KEY. "
        "One key for the whole instance, resolved vault-first from the root tenant: every "
        "tenant's reads go through it, bounded by that tenant's entry in "
        "ROBOTHOR_DATADOG_SCOPES. Use a key of a read-only service account.",
        secret=True,
        since="unreleased",
    )
    datadog_app_key: str = declare(
        "",
        "ROBOTHOR_DATADOG_APP_KEY",
        "The Datadog application key paired with ROBOTHOR_DATADOG_API_KEY, sent as "
        "DD-APPLICATION-KEY. Instance-wide and resolved vault-first like the API key; give it "
        "read scopes only.",
        secret=True,
        since="unreleased",
    )
    datadog_site: str = declare(
        "datadoghq.com",
        "ROBOTHOR_DATADOG_SITE",
        "The Datadog site the account lives on: datadoghq.com, us3.datadoghq.com, "
        "us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, ddog-gov.com "
        "or us2.ddog-gov.com. Anything else reads as not configured, so the keys are never "
        "sent to another host.",
        since="unreleased",
    )
    datadog_scopes: str = declare(
        "",
        "ROBOTHOR_DATADOG_SCOPES",
        'JSON object mapping a tenant id to what it may read, e.g. {"acme-child-a": {"logs": '
        '"service:shop-api", "spans": "service:shop-api", "monitors": "team:shop", '
        '"metric_tags": ["service:shop-api"]}}. Every query is ANDed with the filter; "*" '
        "means everything. Every part is opt-in: a missing spans, monitors or metric_tags "
        "means no access to it (the logs filter is never reused for spans). A tenant with no "
        "entry, a blank logs filter or a malformed entry is refused.",
        since="unreleased",
    )
    github_allowed_repos: str = declare(
        "",
        "ROBOTHOR_GITHUB_ALLOWED_REPOS",
        "Comma-separated owner/repo allowlist for GitHub code search and file read tools "
        "(github_search_code, github_read_file), matched case-insensitively. Empty allows any "
        "repository the tenant's GITHUB_TOKEN can read; non-empty fails closed on any repository "
        "outside the list.",
        since="unreleased",
    )
    github_code_interactive_only: bool = declare(
        False,
        "ROBOTHOR_GITHUB_CODE_INTERACTIVE_ONLY",
        "Require an interactive human trigger (webchat, telegram, slack, channel, ide, manual) "
        "for github_search_code and github_read_file. True refuses autonomous triggers (cron, "
        "hook, event, workflow, sub_agent, federation, channel_event, webhook) and empty or "
        "unknown triggers before making any GitHub API request.",
        since="unreleased",
    )


class GenusSettings(BaseSettings):
    """Every Genus OS setting, grouped.

    Build one with :func:`robothor.settings.get_settings`, which caches and
    applies the source precedence. Constructing this class directly bypasses
    the config.yaml and environment sources.
    """

    model_config = SettingsConfigDict(
        env_prefix="",
        extra="forbid",
        env_nested_delimiter=None,
        populate_by_name=True,
    )

    autonomy: AutonomySettings = Field(default_factory=AutonomySettings)
    coding: CodingSettings = Field(default_factory=CodingSettings)
    pr_review: PrReviewSettings = Field(default_factory=PrReviewSettings)
    workspace: WorkspaceSettings = Field(default_factory=WorkspaceSettings)
    integrations: IntegrationSettings = Field(default_factory=IntegrationSettings)
    paths: PathsSettings = Field(default_factory=PathsSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    ollama: OllamaSettings = Field(default_factory=OllamaSettings)
    providers: ProviderSettings = Field(default_factory=ProviderSettings)
    engine: EngineSettings = Field(default_factory=EngineSettings)
    channels: ChannelSettings = Field(default_factory=ChannelSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    flags: FlagSettings = Field(default_factory=FlagSettings)
    services: ServiceSettings = Field(default_factory=ServiceSettings)
    secrets: SecretSettings = Field(default_factory=SecretSettings)
    substrate: SubstrateSettings = Field(default_factory=SubstrateSettings)
    ops: OpsSettings = Field(default_factory=OpsSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        """Highest priority first: overrides, environment, config.yaml, defaults.

        The stock ``env_settings`` is replaced because it derives variable
        names from field names; ours reads the ``env`` each field declares,
        which is the only way a name can be both exact and documented.
        """
        from robothor.settings.sources import ConfigYamlSource, DeclaredEnvSource

        return (
            init_settings,
            DeclaredEnvSource(settings_cls),
            ConfigYamlSource(settings_cls),
        )
