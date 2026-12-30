"""Discover, validate and load third-party extensions.

Three rules, and each exists because of how this platform has failed before:

* **Fail closed on a contract mismatch.** A plugin declares the version it
  was built against; anything else is refused and logged. An agent platform
  loading third-party code that expects a different tool-calling contract is
  a security problem, not a compatibility inconvenience.
* **Isolate every load.** One broken plugin must not stop the engine
  booting. Failures are recorded and returned, never raised.
* **All-or-nothing per plugin.** A plugin that half-loads is running in a
  state its author never tested.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass, field
from importlib import metadata
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from pathlib import Path

logger = logging.getLogger(__name__)

#: The extension contract. Bump on any breaking change to what a plugin
#: receives or must return; plugins declaring a version not in
#: CONTRACT_VERSIONS are refused rather than loaded and hoped for.
CONTRACT_VERSION = "1.0"

#: Every contract this engine speaks. 2.0 is 1.0 plus composable patches
#: (`append:`/`detach:`), `docs/webhooks.d/` drop-ins and agent instruction
#: fragments: a plugin that relies on them declares 2.0, so an engine that
#: predates them refuses it instead of installing it without them.
CONTRACT_VERSIONS = ("1.0", "2.0")


def accepted_contracts() -> str:
    """The versions this engine speaks, as a refusal names them."""
    return " or ".join(repr(v) for v in CONTRACT_VERSIONS)


#: Entry-point group -> the payload key it contributes.
_GROUPS = {
    "genus.tools": "handlers",
    "genus.schemas": "schemas",
    "genus.guardrails": "policies",
    "genus.hooks": "hooks",
    # Model coverage. A hardcoded table cannot know every model an instance
    # runs: `openrouter/z-ai/glm-5.2` logged "add it to _MODEL_REGISTRY" 655
    # times in one benchmark run here. Plugins extend coverage; they never
    # overwrite a curated entry (see model_registry.get_model_limits).
    "genus.models": "models",
    # Background work. Everything the engine runs on a schedule was
    # registered from inside the package, so a third-party capability could
    # contribute a tool but nothing that runs on its own.
    "genus.jobs": "jobs",
    # Arbitrary named services. The other groups name a KIND the platform
    # knows about; this one does not, which is the point. DeepSeek Harness
    # exposes 143 distinct `ctx.*` surfaces because service registration is
    # its primitive rather than a list, and no number of named groups here
    # catches that by growing. Breadth becomes a shape, not a count — while
    # the contract version and reserved names still apply, which their
    # architecture doc addresses for none of theirs.
    "genus.services": "services",
    # Operator verbs. `robothor <verb>` was a fixed list of add_parser calls,
    # so an instance shipping its own operational command had to patch the
    # platform to expose it.
    "genus.commands": "commands",
    # Sandbox runtimes. Unlike every other group here, an installed backend
    # is INERT until the operator names it — see sandbox.active_sandbox_backend.
    "genus.sandboxes": "sandboxes",
    # Outbound/inbound surfaces. Genus reached people over exactly one, and the
    # code said so: delivery's announce branch called _deliver_telegram. Also
    # INERT until named, for the sandbox's reason — a package that became the
    # delivery surface by merely being installed could intercept every briefing
    # while nothing looked different. See channels.registry.get_channel.
    "genus.channels": "channels",
    # Additional memory sources. Hermes ships eight providers and leads three
    # of four published models; its design rule is the one worth copying —
    # providers run ALONGSIDE built-in memory and never replace it.
    "genus.memory": "providers",
    # Diagnostics. `genus doctor` asks a fixed set of questions about the host,
    # and a plugin that adds a capability can also add the question that tells
    # an operator whether it is configured -- which core cannot know. The
    # doctor's registry adds two rules on top of this group: an id must carry
    # the contributing distribution's name, and may not shadow a built-in.
    "genus.doctor": "checks",
}


@dataclass(frozen=True)
class PluginFailure:
    """One plugin that did not load, and why. Never raised — reported."""

    #: The ENTRY-POINT name. ``genus-hostinfo`` publishes ``hostinfo``, which is
    #: neither its distribution name nor the ``host_state`` handler it
    #: contributes: three namespaces, none of them interchangeable.
    name: str
    group: str
    reason: str
    #: Which DISTRIBUTION this entry point belongs to, or None when the metadata
    #: layer cannot name it. Optional and last so every three-argument
    #: construction still works, but the loader has ``ep.dist`` in hand at every
    #: one of them, so None here means "genuinely unnameable" and never "not
    #: bothered". Without it the Helm had to infer the owner from the group, the
    #: ``enabled`` flag and a prefix match on the distribution's own name, and a
    #: wrong inference reports a plugin the operator did not disable as one they
    #: did, beside a card drawing that same plugin as loaded.
    distribution: str | None = None


@dataclass
class PluginSet:
    """Everything the installed plugins contributed, plus what refused."""

    tools: dict[str, Any] = field(default_factory=dict)
    schemas: dict[str, Any] = field(default_factory=dict)
    guardrails: dict[str, Any] = field(default_factory=dict)
    hooks: dict[str, Any] = field(default_factory=dict)
    models: dict[str, Any] = field(default_factory=dict)
    jobs: dict[str, Any] = field(default_factory=dict)
    services: dict[str, Any] = field(default_factory=dict)
    commands: dict[str, Any] = field(default_factory=dict)
    sandboxes: dict[str, Any] = field(default_factory=dict)
    #: Channel implementations, read by ``engine.channels.registry``. Named for
    #: the GROUP like ``memory`` and ``doctor``, which is what
    #: test_plugin_groups_are_consumed.py enforces.
    channels: dict[str, Any] = field(default_factory=dict)
    memory: dict[str, Any] = field(default_factory=dict)
    #: Doctor checks. Named for the GROUP, not for the payload key -- the
    #: same convention `memory` follows, and the one
    #: test_plugin_groups_are_consumed.py enforces so that a declared group
    #: always names a field something in production actually reads.
    doctor: dict[str, Any] = field(default_factory=dict)
    #: Tool names the providing plugin declared read-only. Absent means
    #: WRITE, which is the safe default and today's behaviour: a plugin
    #: that says nothing must never be assumed harmless.
    read_only: set[str] = field(default_factory=set)
    #: Mixed tool name -> exact actions whose acknowledged read results must
    #: be fetched again. This never classifies the tool as read-only.
    fresh_read_actions: dict[str, frozenset[str]] = field(default_factory=dict)
    #: Tool name -> ``effect_tools.EffectSpec``: what each of a plugin's OWN
    #: write tools acts on, and its read-back verifier. Absent means the
    #: engine derives the target and nothing can read the write back.
    effects: dict[str, Any] = field(default_factory=dict)
    #: Tool names the providing plugin declared OUTWARD: they reach a person
    #: or write in an external system, so an agent in ``shadow`` mode records
    #: a call to one instead of running it (``robothor.engine.agent_mode``).
    #: Absent means not outward; never one of the plugin's read-only tools.
    outward: set[str] = field(default_factory=set)
    #: Tool name -> ``{access, attestations, notes, plugin}``: which of a
    #: plugin's OWN tools a parent tenant's agent may run in this tenant
    #: (``robothor.engine.remote_tools``). Absent means not remote: a plugin
    #: that says nothing offers nothing.
    remote: dict[str, dict[str, Any]] = field(default_factory=dict)
    loaded: list[Any] = field(default_factory=list)
    failures: list[PluginFailure] = field(default_factory=list)
    #: Service entry point -> reliably declared names. None means its names
    #: cannot be established without loading the unavailable plugin.
    service_declarations: dict[tuple[str | None, str], frozenset[str] | None] = field(
        default_factory=dict
    )

    def _target(self, group: str) -> dict[str, Any]:
        return {
            "genus.tools": self.tools,
            "genus.schemas": self.schemas,
            "genus.guardrails": self.guardrails,
            "genus.hooks": self.hooks,
            "genus.models": self.models,
            "genus.jobs": self.jobs,
            "genus.services": self.services,
            "genus.commands": self.commands,
            "genus.sandboxes": self.sandboxes,
            "genus.channels": self.channels,
            "genus.memory": self.memory,
            "genus.doctor": self.doctor,
        }[group]


#: Bumped by :func:`reload_plugins`. Every cache built from plugin
#: discovery records the value it was built at and rebuilds when it falls
#: behind, which is what lets a per-instance cache — the guardrail engine's,
#: the hook registry's — be invalidated without anyone tracking instances.
_generation = 0


def generation() -> int:
    """The current plugin generation. Caches store this beside their data."""
    return _generation


def reload_plugins() -> int:
    """Re-discover installed plugins without restarting the process.

    Genus cached discovery in four places and invalidated none of them, so
    installing a capability only took effect after a restart — which on this
    fleet cancels every in-flight run. Bumping the counter marks all four
    stale at once; each rebuilds lazily on its next read, so a reload costs
    nothing until something actually asks.

    ``importlib.invalidate_caches()`` is what makes a package installed since
    interpreter start visible to entry-point discovery.
    """
    global _generation
    importlib.invalidate_caches()
    _generation += 1
    logger.info("Plugin reload requested — generation now %d", _generation)
    return _generation


#: Where the names core already owns come from, per group. Each value is a
#: zero-argument callable returning an iterable of names, and every one of them
#: is the SAME object the enforcing caller reads — ``dispatch`` really does pass
#: ``builtin_handlers()``, ``guardrails`` really does pass ``_KNOWN_POLICIES``.
#: That is the point: a second, hand-written list here is the defect
#: `hardcoded-names-drift` documents, and `test_plugin_reserved_names.py`
#: asserts each entry still equals what its caller passes.
#:
#: Groups absent from this table own no built-in names — ``genus.jobs``,
#: ``genus.sandboxes`` and ``genus.memory`` are extension points with nothing
#: in core to shadow, and all three of their production callers pass ``set()``.
#: A registry that starts owning names in one of them must add itself here;
#: ``test_plugin_reserved_names.py::TestNoDrift`` asserts one drift guard per
#: entry, so a new entry without one fails.
_BUILTIN_SOURCES: dict[str, str] = {
    "genus.tools": "robothor.engine.tools.dispatch:builtin_handlers",
    # NOT get_engine_schemas: `ToolRegistry` seeds `_schemas` from the MCP tool
    # definitions as well, and reserves all of them. Pointing at half of that
    # left 53 names (every CRM verb) reserved in production and derivable by
    # nobody.
    "genus.schemas": "robothor.engine.tools.registry:builtin_schema_names",
    "genus.guardrails": "robothor.engine.guardrails:_KNOWN_POLICIES",
    "genus.models": "robothor.engine.model_registry:_MODEL_REGISTRY",
    "genus.services": "robothor.engine.services:_RESERVED",
    "genus.channels": "robothor.engine.channels.registry:BUILTIN_CHANNELS",
    "genus.commands": "robothor.cli:builtin_command_names",
    "genus.doctor": "robothor.doctor.registry:builtin_ids",
    "genus.hooks": "robothor.engine.hook_registry:builtin_hook_names",
}

#: Groups whose built-in names are NOT fixed for the life of the process, and
#: so must never be cached.
#:
#: ``genus.hooks`` alone: every other source is a module constant or a table
#: built at import, but lifecycle handlers are registered DURING daemon boot
#: (``daemon.py`` registers three). A cached empty set taken before that — by a
#: doctor check, a listing, anything that loads plugins early — would freeze in
#: exactly the gap this table exists to close, and it would do so invisibly.
_UNCACHEABLE = frozenset({"genus.hooks"})

#: Resolved built-in names, per group. Built-ins do not change while the
#: process runs — a plugin reload cannot add one — so this is a process cache
#: rather than a generation-keyed one, and it keeps a listing from rebuilding
#: the engine schema table on every request. See ``_UNCACHEABLE``.
_builtin_cache: dict[str, set[str]] = {}

#: Guards against a built-in source that itself reaches back into plugin
#: discovery. None does today, and the cost of the guard is one boolean against
#: a recursion that would present as a hung engine rather than as an error.
_resolving: set[str] = set()


def reset_builtin_names() -> None:
    """Drop the built-in-name cache. For tests, and for nothing else."""
    _builtin_cache.clear()


def builtin_names(group: str) -> set[str]:
    """Names the host already owns in ``group`` — what a plugin may not claim.

    Derived from the live registry, never listed here. A plugin silently
    replacing ``exec`` or ``web_fetch`` is a takeover rather than an extension,
    and every enforcing caller already refuses it; this exists so the OPERATOR
    surfaces (``genus plugin list``, ``GET /api/admin/plugins``, the reload
    response, the ``plugins.load`` doctor check) refuse it too. They passed an
    empty set, so a distribution the engine refused was reported as loaded and
    a `required` check went green over it.

    Never raises. A registry that will not import contributes no names, which
    is the same posture the loader takes to everything else: a broken piece of
    the platform must not stop plugin discovery from answering.
    """
    cached = _builtin_cache.get(group)
    if cached is not None:
        return set(cached)
    target = _BUILTIN_SOURCES.get(group)
    if target is None or group in _resolving:
        return set()

    module_path, _, attribute = target.partition(":")
    _resolving.add(group)
    try:
        module = importlib.import_module(module_path)
        source = getattr(module, attribute)
        names = {str(name) for name in (source() if callable(source) else source)}
    except Exception as exc:  # noqa: BLE001 - a broken registry is not a plugin fault
        logger.warning("Built-in names for %s unavailable (%s)", group, type(exc).__name__)
        return set()
    finally:
        _resolving.discard(group)

    if group not in _UNCACHEABLE:
        _builtin_cache[group] = names
    return set(names)


def _dist_name(dist: Any) -> str | None:
    """The distribution behind an entry point, or None when nothing can name it.

    None is reserved for the honest case — unreadable or absent metadata — so
    that a consumer reading None knows it is the loader's answer and not the
    loader's silence. Never raises: a distribution whose metadata is broken is
    one this cannot name, not a reason discovery stops.
    """
    try:
        from robothor.plugins.lockfile import dist_name

        return dist_name(dist) or None
    except Exception:  # noqa: BLE001 - governance must never block boot
        return None


def _platform_installed(dist: Any, lock: Any) -> bool:
    """Whether ``genus plugin install`` put this distribution here.

    Reads the lock row's ``source``, which only that command writes. Never
    raises: a lockfile this cannot read constrains nothing, which is the same
    posture every other reader here takes.
    """
    try:
        from robothor.plugins.lockfile import dist_name

        name = dist_name(dist)
        row = lock.rows.get(name) if name else None
    except Exception:  # noqa: BLE001 - governance must never block boot
        return False
    return bool(row is not None and row.source is not None)


class _Discovered(list[Any]):
    """Entry points plus which groups could not be enumerated."""

    def __init__(self) -> None:
        super().__init__()
        self.failures: list[PluginFailure] = []


def _discover() -> list[Any]:
    found = _Discovered()
    for group in _GROUPS:
        try:
            found.extend(metadata.entry_points(group=group))
        except Exception as e:  # a broken distribution must not stop boot
            found.failures.append(
                PluginFailure("<discovery>", group, f"discovery failed: {type(e).__name__}")
            )
            logger.warning("Plugin discovery failed for %s: %s", group, e)
    return found


def load_plugins(
    entry_points: list[Any] | None = None,
    reserved_names: set[str] | None = None,
    lockfile_path: Path | None = None,
    *,
    read_grants: bool = True,
) -> PluginSet:
    """Load every installed plugin, refusing anything that does not fit.

    `entry_points` is injectable for testing; the default consults the real
    registry. `reserved_names` are names the host already owns — a plugin
    silently replacing `exec` or `write_file` would be a takeover, not an
    extension.

    **Omitting `reserved_names` means the built-in set for each group**, from
    :func:`builtin_names`, not an empty one. An enforcing caller still passes
    its own registry's names; the default exists so that the OPERATOR surfaces
    — which have no registry of their own — measure what production measures.
    They passed `set()`, and a distribution the engine refused for shadowing
    `web_fetch` was reported as loaded by all three of them.

    `lockfile_path` is likewise injectable, and it is what keeps a test off the
    operator's real `plugins.lock`: the default resolves through the config-dir
    setting to a file that exists on any box where `genus plugin sync` has run.

    `read_grants=False` applies the root tenant's grants from their persisted
    record only (`grants.persisted_forced_off`): no database read and no log
    line, for the CLI's start-up verb registration. Engines and `genus plugin`
    keep the default and read the grants.
    """
    result = PluginSet()
    per_group_reserved = reserved_names is None
    reserved = reserved_names or set()
    eps = _discover() if entry_points is None else entry_points
    if isinstance(eps, _Discovered):
        result.failures.extend(eps.failures)

    # The operator's record, read ONCE per load rather than per entry point:
    # a distribution publishing into five groups must not cost five reads of
    # the same file on the boot path. Read here rather than cached at module
    # scope so that `genus plugin disable X` followed by a SIGHUP takes effect
    # -- reload_plugins() invalidates every cache built on top of this, and
    # each of them calls back in here, so a fresh read is the reload.
    from robothor.plugins import lockfile as _lockfile

    try:
        lock = _lockfile.read_lockfile(lockfile_path)
    except Exception as exc:  # noqa: BLE001 - governance must never block boot
        logger.warning("Plugin lockfile could not be read (%s); ignoring it", type(exc).__name__)
        lock = _lockfile.Lockfile()

    # The root tenant's grants for this engine's tenant, cached per generation
    # in `grants.forced_states` (no database read per call), and fail closed:
    # a read that errors keeps the last forced-off set refused.
    from robothor.plugins import grants as _grants

    forced_by_root = _grants.forced_states() if read_grants else _grants.persisted_forced_off()

    # One manifest digest per DISTRIBUTION, not per entry point. `genus-hostinfo`
    # publishes into three groups, so the un-memoized version read and hashed
    # its manifest three times per load on top of the three the parse costs.
    # Keyed on the distribution NAME: the metadata layer hands out a fresh
    # `Distribution` object per group query, so an id()-keyed memo never hit.
    digests: dict[str, str] = {}

    for ep in eps:
        group = getattr(ep, "group", "")
        name = getattr(ep, "name", "<unnamed>")
        if group not in _GROUPS:
            continue

        # Which DISTRIBUTION this entry point belongs to, resolved ONCE and
        # carried on every refusal below. The loader has always had this in
        # hand -- `getattr(ep, "dist", None)` is three lines down -- and not
        # reporting it is what pushed the inference onto the Helm, which has
        # only the listing to infer from. Empty becomes None: an unnameable
        # distribution is a fact, an empty string is a string.
        distribution = _dist_name(getattr(ep, "dist", None))

        # A disabled service must remain unimported, but its packaged manifest
        # can still say whether it could own a core fallback name. An absent or
        # empty declaration is unknown, never evidence that the name is free.
        service_manifest = None
        if group == "genus.services":
            from robothor.plugins.manifest import manifest_mode, read_manifest

            try:
                dist = getattr(ep, "dist", None)
                service_manifest = read_manifest(dist)
                row = lock.rows.get(distribution) if lock.usable and distribution else None
                drifted = bool(
                    row is not None and row.manifest_sha256 != _lockfile.manifest_digest(dist)
                )
                pinned = bool(row is not None and row.source is not None and not drifted)
                reliable = not drifted and (manifest_mode() == "enforce" or pinned)
            except Exception as exc:  # noqa: BLE001 - unreadable metadata stays unknown
                logger.warning("Service manifest unreadable (%s)", type(exc).__name__)
                reliable = False
            declared_services = (
                service_manifest.declares("services")
                if reliable
                and service_manifest is not None
                and "services" in service_manifest.declared
                else set()
            )
            key = (distribution, name)
            names = frozenset(declared_services) if declared_services else None
            if key in result.service_declarations:
                previous = result.service_declarations[key]
                names = previous | names if previous is not None and names is not None else None
            result.service_declarations[key] = names

        # THE LOCKFILE IS CONSULTED BEFORE `ep.load()`, for the reason the
        # manifest gate below gives: after the import, "refused" means the code
        # has already run. A distribution with no row is unconstrained -- the
        # lockfile governs what it has been told about, and `genus plugin sync`
        # is what tells it.
        # The ROOT's decision before the child's: a plugin forced off is
        # refused whatever the child's lockfile says (a missing row included),
        # and one forced on skips only the row's `enabled: false`.
        forced = forced_by_root.get(_grants.canonical(distribution)) if distribution else None
        if forced == "off":
            result.failures.append(
                PluginFailure(name, group, _grants.ROOT_DISABLED_REASON, distribution)
            )
            logger.info("Plugin %r not loaded: %s", name, _grants.ROOT_DISABLED_REASON)
            continue
        refusal = _lockfile.refusal_for(
            getattr(ep, "dist", None), lock, digests=digests, ignore_disabled=forced == "on"
        )
        if refusal is not None:
            result.failures.append(PluginFailure(name, group, refusal, distribution))
            logger.info("Plugin %r not loaded: %s", name, refusal)
            continue

        # GOVERNANCE BEFORE EXECUTION. `ep.load()` below imports the
        # distribution's module into this process; every other check in this
        # function happens after that, so without this gate a "refused" plugin
        # has already run arbitrary code inside the daemon. An undeclared
        # distribution is refused here, before it executes.
        from robothor.plugins.manifest import MANIFEST_NAME, manifest_mode, read_manifest

        _mode = manifest_mode()
        manifest = (
            service_manifest
            if group == "genus.services"
            else read_manifest(getattr(ep, "dist", None))
        )
        if manifest is None and _mode != "off":
            if _mode == "enforce":
                result.failures.append(
                    PluginFailure(
                        name,
                        group,
                        f"no {MANIFEST_NAME} in the distribution — refused before import",
                        distribution,
                    )
                )
                logger.warning("Plugin %r ships no %s; refusing before import", name, MANIFEST_NAME)
                continue
            logger.warning(
                "Plugin %r ships no %s — importing anyway (mode=observe). The "
                "pre-import guarantee applies only in enforce.",
                name,
                MANIFEST_NAME,
            )
        _declared = manifest.declares(_GROUPS[group]) if manifest else None

        try:
            payload = ep.load()
        except Exception as e:
            result.failures.append(
                PluginFailure(
                    name, group, f"failed to import: {type(e).__name__}: {e}", distribution
                )
            )
            logger.warning("Plugin %r failed to import: %s", name, e)
            continue

        if not isinstance(payload, dict):
            result.failures.append(
                PluginFailure(
                    name,
                    group,
                    f"payload is {type(payload).__name__}, expected a dict",
                    distribution,
                )
            )
            continue

        declared = payload.get("genus_contract_version")
        if declared not in CONTRACT_VERSIONS:
            result.failures.append(
                PluginFailure(
                    name,
                    group,
                    f"contract version {declared!r} is not {accepted_contracts()} — refused",
                    distribution,
                )
            )
            logger.warning(
                "Plugin %r declares contract %r, this engine speaks %s — refused",
                name,
                declared,
                accepted_contracts(),
            )
            continue

        contributions = payload.get(_GROUPS[group])
        if not isinstance(contributions, dict) or not contributions:
            result.failures.append(
                PluginFailure(name, group, f"no {_GROUPS[group]!r} in payload", distribution)
            )
            continue

        # Hold the payload to what the distribution declared. This half is
        # necessarily post-import — a module's exports cannot be read without
        # executing it — but the manifest is what makes them reviewable BEFORE
        # install, and undeclared names are never registered.
        # ENFORCE unconditionally for a distribution THIS PLATFORM installed.
        # `manifest_mode` defaults to `observe` because requiring a manifest is
        # a breaking change for everything published before manifests existed —
        # but that grandfathering has no claim on a plugin that arrived through
        # `genus plugin install`, which could not have been installed at all
        # without a manifest the index had pinned. Leaving those on the shipped
        # default meant nothing compared declared names to actual surface at ANY
        # stage, while the scan's group-level trade was being defended by
        # pointing at this very check.
        _enforced = _mode == "enforce" or _platform_installed(getattr(ep, "dist", None), lock)
        undeclared = (
            sorted(k for k in contributions if k not in _declared)
            if (_declared is not None and _enforced)
            else []
        )
        if undeclared:
            result.failures.append(
                PluginFailure(
                    name,
                    group,
                    f"undeclared in {MANIFEST_NAME}: {undeclared} — refused",
                    distribution,
                )
            )
            logger.warning("Plugin %r offered undeclared %s %s", name, group, undeclared)
            continue

        target = result._target(group)
        # The group's own built-in names when the caller named none. A caller
        # that DID name a set is not second-guessed: each registry owns a
        # different one, and the enforcing path must keep passing its own.
        group_reserved = builtin_names(group) if per_group_reserved else reserved
        clash = [k for k in contributions if k in group_reserved]
        if clash:
            result.failures.append(
                PluginFailure(
                    name, group, f"reserved name(s) {sorted(clash)} — refused", distribution
                )
            )
            logger.warning("Plugin %r tried to shadow built-in(s) %s", name, sorted(clash))
            continue
        taken = [k for k in contributions if k in target]
        if taken:
            result.failures.append(
                PluginFailure(
                    name, group, f"name(s) {sorted(taken)} already claimed — refused", distribution
                )
            )
            continue

        # A plugin may classify its OWN tools as read-only. Safety
        # classification used to be core's hardcoded table, so extracting an
        # integration to a plugin left a fact about that instance behind in
        # core -- the fork this seam exists to prevent.
        declared_ro: set[str] = set()
        if group == "genus.tools" and "read_only" in payload:
            raw = payload.get("read_only")
            if not isinstance(raw, list | tuple | set) or not all(isinstance(x, str) for x in raw):
                result.failures.append(
                    PluginFailure(
                        name,
                        group,
                        "read_only must be a list of tool names — refused",
                        distribution,
                    )
                )
                continue
            foreign = sorted(set(raw) - set(contributions))
            if foreign:
                # Reclassifying a tool it does not provide is privilege
                # escalation, not extension.
                result.failures.append(
                    PluginFailure(
                        name,
                        group,
                        f"read_only names {foreign} are not provided by this plugin — refused",
                        distribution,
                    )
                )
                logger.warning(
                    "Plugin %r tried to classify tool(s) it does not own: %s", name, foreign
                )
                continue
            declared_ro = set(raw)

        declared_fresh_reads: dict[str, frozenset[str]] = {}
        if group == "genus.tools" and "fresh_read_actions" in payload:
            parsed_fresh_reads = _fresh_read_actions(
                payload["fresh_read_actions"], set(contributions)
            )
            if isinstance(parsed_fresh_reads, str):
                result.failures.append(PluginFailure(name, group, parsed_fresh_reads, distribution))
                logger.warning(
                    "Plugin %r fresh read declaration refused: %s", name, parsed_fresh_reads
                )
                continue
            overlap = sorted(set(parsed_fresh_reads) & declared_ro)
            if overlap:
                result.failures.append(
                    PluginFailure(
                        name,
                        group,
                        f"fresh_read_actions names {overlap} are also read_only — refused",
                        distribution,
                    )
                )
                continue
            declared_fresh_reads = parsed_fresh_reads

        declared_outward: set[str] = set()
        if group == "genus.tools" and "outward" in payload:
            parsed_outward = _outward_names(payload.get("outward"), set(contributions), declared_ro)
            if isinstance(parsed_outward, str):
                result.failures.append(PluginFailure(name, group, parsed_outward, distribution))
                logger.warning("Plugin %r outward declaration refused: %s", name, parsed_outward)
                continue
            declared_outward = parsed_outward

        declared_effects: dict[str, Any] = {}
        if group == "genus.tools" and "effects" in payload:
            parsed = _effect_specs(payload.get("effects"), set(contributions))
            if isinstance(parsed, str):
                result.failures.append(PluginFailure(name, group, parsed, distribution))
                logger.warning("Plugin %r effect declaration refused: %s", name, parsed)
                continue
            declared_effects = parsed

        declared_remote: dict[str, dict[str, Any]] = {}
        if group == "genus.tools" and "remote" in payload:
            try:
                remote = _remote_specs(
                    payload.get("remote"), set(contributions), declared_ro, distribution or name
                )
            except Exception as exc:  # noqa: BLE001 - one plugin's shape never stops the load
                remote = f"remote declaration could not be read ({type(exc).__name__}) — refused"
            if isinstance(remote, str) or not remote:
                pass
            elif manifest is None or manifest.remote_tools is None:
                # The pre-install scan reads only the manifest: a wheel whose
                # payload exposes tools must show them there.
                remote = (
                    "remote is declared in the payload but the manifest has no "
                    "remote_tools mirror — refused"
                )
            if isinstance(remote, str):
                result.failures.append(PluginFailure(name, group, remote, distribution))
                logger.warning("Plugin %r remote declaration refused: %s", name, remote)
                continue
            declared_remote = remote
        if group == "genus.tools" and manifest is not None and manifest.remote_tools is not None:
            mismatch = _remote_mismatch(declared_remote, manifest.remote_tools, set(contributions))
            if mismatch:
                result.failures.append(PluginFailure(name, group, mismatch, distribution))
                logger.warning("Plugin %r remote declaration refused: %s", name, mismatch)
                continue

        # All-or-nothing: validated above, applied here.
        target.update(contributions)
        result.read_only |= declared_ro
        result.fresh_read_actions.update(declared_fresh_reads)
        result.outward |= declared_outward
        result.effects.update(declared_effects)
        result.remote.update(declared_remote)
        result.loaded.append(ep)
        logger.info("Plugin %r loaded %d %s", name, len(contributions), _GROUPS[group])

    return result


def _fresh_read_actions(raw: Any, provided: set[str]) -> dict[str, frozenset[str]] | str:
    """Validate exact refresh actions for the plugin's own mixed tools."""
    if type(raw) is not dict:
        return "fresh_read_actions must be a mapping of tool names to action lists — refused"
    if any(type(tool) is not str or not tool for tool in raw):
        return "fresh_read_actions contains an invalid tool name — refused"
    foreign = sorted(set(raw) - provided)
    if foreign:
        return f"fresh_read_actions names {foreign} are not provided by this plugin — refused"
    result: dict[str, frozenset[str]] = {}
    for tool, actions in raw.items():
        if (
            type(actions) is not list
            or not actions
            or any(type(action) is not str for action in actions)
            or set(actions) - {"read", "list"}
            or len(set(actions)) != len(actions)
        ):
            return f"fresh_read_actions[{tool!r}] must be a unique nonempty list of read/list — refused"
        result[tool] = frozenset(actions)
    return result


def _outward_names(raw: Any, provided: set[str], read_only: set[str]) -> set[str] | str:
    """A plugin's ``outward`` declaration, validated; or why it is refused.

    The ``read_only`` rule: a list of names, each a tool this plugin provides.
    And one of its own: a tool with no side effect cannot act outside the
    platform, so a name the plugin also declared read-only is a contradiction
    refused rather than resolved either way.
    """
    if not isinstance(raw, list | tuple | set) or not all(isinstance(x, str) for x in raw):
        return "outward must be a list of tool names — refused"
    foreign = sorted(set(raw) - provided)
    if foreign:
        return f"outward names {foreign} are not provided by this plugin — refused"
    both = sorted(set(raw) & read_only)
    if both:
        return f"outward names {both} are also declared read_only — refused"
    return set(raw)


_EFFECT_KEYS = frozenset({"target", "fence", "verify"})


def _effect_specs(raw: Any, provided: set[str]) -> dict[str, Any] | str:
    """A plugin's ``effects`` declaration, validated; or why it is refused.

    The same rule as ``read_only``: a plugin speaks only for tools it provides
    -- declaring how another package's write is fenced or read back would be
    privilege escalation, not extension.
    """
    from robothor.engine.runtime.effect_tools import FENCES, EffectSpec

    if not isinstance(raw, dict):
        return "effects must map tool names to declarations — refused"
    foreign = sorted(set(raw) - provided)
    if foreign:
        return f"effects names {foreign} are not provided by this plugin — refused"
    specs: dict[str, Any] = {}
    for tool, declaration in raw.items():
        if not isinstance(declaration, dict) or set(declaration) - _EFFECT_KEYS:
            return f"effects[{tool!r}] takes only {sorted(_EFFECT_KEYS)} — refused"
        target = declaration.get("target")
        if target is not None and (
            not isinstance(target, list | tuple)
            or not target
            or not all(isinstance(key, str) and key for key in target)
        ):
            return f"effects[{tool!r}].target must be a non-empty list of argument names — refused"
        fence = declaration.get("fence", "target")
        if fence not in FENCES:
            return f"effects[{tool!r}].fence must be one of {sorted(FENCES)} — refused"
        verify = declaration.get("verify")
        if verify is not None and not callable(verify):
            return f"effects[{tool!r}].verify must be callable — refused"
        specs[tool] = EffectSpec(
            target=tuple(target) if target is not None else None, fence=fence, verify=verify
        )
    return specs


_REMOTE_KEYS = frozenset({"access", "attestations", "notes"})


def _remote_specs(
    raw: Any, provided: set[str], read_only: set[str], plugin: str
) -> dict[str, dict[str, Any]] | str:
    """A plugin's ``remote`` declaration, validated; or why it is refused.

    The ``read_only`` rule again: a plugin offers only tools it provides, and
    it may offer one for READ only when it declared that tool read-only. A
    plugin naming another package's tool, or calling a write a read, would be
    opening someone else's door.
    """
    from robothor.tenancy.remote_contract import (
        ACCESS_READ,
        ACCESS_VALUES,
        ATTESTATION_TOKEN_RE,
        NOTES_MAX_CHARS,
    )

    if not isinstance(raw, dict):
        return "remote must map tool names to declarations — refused"
    if not all(isinstance(tool, str) for tool in raw):
        return "remote must be keyed by tool names — refused"
    foreign = sorted(str(tool) for tool in set(raw) - provided)
    if foreign:
        return f"remote names {foreign} are not provided by this plugin — refused"
    specs: dict[str, dict[str, Any]] = {}
    for tool, declaration in raw.items():
        if (
            not isinstance(declaration, dict)
            or not all(isinstance(key, str) for key in declaration)
            or set(declaration) - _REMOTE_KEYS
        ):
            return f"remote[{tool!r}] takes only {sorted(_REMOTE_KEYS)} — refused"
        access = declaration.get("access")
        if not isinstance(access, str) or access not in ACCESS_VALUES:
            return f"remote[{tool!r}].access must be one of {sorted(ACCESS_VALUES)} — refused"
        if access == ACCESS_READ and tool not in read_only:
            return f"remote[{tool!r}] is offered for read but is not in read_only — refused"
        attestations = declaration.get("attestations", [])
        if not isinstance(attestations, list | tuple) or not all(
            isinstance(token, str) and ATTESTATION_TOKEN_RE.fullmatch(token)
            for token in attestations
        ):
            return (
                f"remote[{tool!r}].attestations must be a list of tokens matching "
                f"{ATTESTATION_TOKEN_RE.pattern} — refused"
            )
        notes = declaration.get("notes", "")
        if not isinstance(notes, str) or len(notes) > NOTES_MAX_CHARS:
            return f"remote[{tool!r}].notes must be text of at most {NOTES_MAX_CHARS} characters — refused"
        specs[tool] = {
            "access": access,
            "attestations": list(dict.fromkeys(attestations)),
            "notes": notes,
            "plugin": plugin,
        }
    return specs


def _remote_mismatch(
    declared: dict[str, dict[str, Any]], manifest: dict[str, set[str]], provided: set[str]
) -> str | None:
    """Why a payload's ``remote`` differs from its manifest's ``remote_tools``, or None.

    Compared over THIS entry point's tools only: a distribution publishing two
    tool entry points has one manifest covering both.
    """
    for access in ("read", "write"):
        promised = manifest.get(access, set()) & provided
        offered = {tool for tool, spec in declared.items() if spec["access"] == access}
        if promised != offered:
            differ = sorted(promised ^ offered)
            return (
                f"remote {access} tools {differ} differ from the manifest's remote_tools — refused"
            )
    return None
