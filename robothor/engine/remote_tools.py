"""Remote tools, target side: a parent tenant's agent runs one of this tenant's tools.

The path is home engine -> bridge -> this engine; engines never call each other.
The bridge is the only caller (``admin_remote_tools`` refuses anyone else) and
this module believes nothing it forwards beyond what it re-derives here:

* the plugin's own declaration (``PluginSet.remote``): undeclared is unknown,
* who is asking: a person's standing in the parent (``acting_role``), or for
  a person-less read the parent's grant (``parent_agent_grant``) and the
  ``parent_agent`` role,
* the attestations the declaration requires, against what the bridge presents,
* the arguments, against the tool's own JSON schema.

A write runs at most once per request id (``remote_tool_requests``), and a
replay is answered only for the same tool and arguments. A read carries no
request id here: whatever one the body names is ignored. The call
itself goes through the normal registry dispatch, so RBAC (with the derived role
and the person's user id), kill switches and the plugin's own audit all apply,
confined to this tenant. Every call leaves one ``agent.remote_tool_call`` audit
row under this tenant carrying a digest of the arguments, never the arguments
or the result.

Blocking work (the plugin loader, the database) runs off the loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

from robothor.tenancy import remote_contract as rc

logger = logging.getLogger(__name__)

#: The target's own execution budget. A module attribute so a test can shorten it.
TIMEOUT_S: float = rc.TARGET_TIMEOUT_S

#: The longest ``agent_id`` carried into the actor string and the audit row.
_AGENT_ID_MAX = 64

_MESSAGES = {
    rc.ERR_WRITE_FORBIDDEN: "This remote call may not write in this tenant.",
    rc.ERR_TOOL_UNKNOWN: "This tenant offers no remote tool by that name.",
    rc.ERR_ACCESS_MISMATCH: "The tool is not offered for that access.",
    rc.ERR_CALLER_FORBIDDEN: "Only the bridge may make remote tool calls.",
    rc.ERR_NOT_PERMITTED: "The caller is not permitted to run this tool in this tenant.",
    rc.ERR_ATTESTATION_MISSING: "The tool needs an attestation the caller did not present.",
    rc.ERR_BAD_ARGUMENTS: "The arguments do not match the tool's parameters.",
    rc.ERR_OUTCOME_UNKNOWN: "An earlier call with this request id has no known outcome.",
    rc.ERR_REQUEST_MISMATCH: (
        "This request id was used for another tool or other arguments; nothing was run."
    ),
    rc.ERR_TOO_LARGE: "The tool's result is larger than a remote call may return.",
    rc.ERR_TIMEOUT: "The tool did not finish in time.",
}


class Refused(Exception):  # noqa: N818 - a refusal, read as one
    """A refusal with its HTTP status and contract code."""

    def __init__(self, status: int, code: str, message: str = "", **extra: Any) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or _MESSAGES[code]
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message, "attestation": None, **self.extra}


def refusal_body(code: str) -> dict[str, Any]:
    """The refusal body for ``code`` with its fixed message."""
    return Refused(0, code).body()


# ── Declarations ─────────────────────────────────────────────────────────────

_declarations: tuple[int, dict[str, dict[str, Any]]] | None = None
_extras: tuple[float, list[dict[str, Any]], list[dict[str, Any]]] | None = None


def reset_caches() -> None:
    """Drop the declaration and catalogue caches. For tests."""
    global _declarations, _extras
    _declarations = None
    _extras = None


def declarations() -> dict[str, dict[str, Any]]:
    """Tool -> its remote declaration, from the loaded plugins. Blocking.

    Cached per plugin generation, as every other cache built from discovery.
    """
    global _declarations
    from robothor.plugins import generation, load_plugins

    current = generation()
    if _declarations is not None and _declarations[0] == current:
        return _declarations[1]
    declared = dict(load_plugins().remote)
    _declarations = (current, declared)
    return declared


def _schema(tool: str) -> dict[str, Any] | None:
    """The plugin tool's registered schema; None when the name is not the
    plugin's to run here (an external adapter routes it, so dispatch would
    send the call to that adapter, not to the plugin that declared it)."""
    from robothor.engine.tools.registry import get_registry

    registry = get_registry()
    if registry.get_adapter_route(tool):
        return None
    schema = registry.get_schema(tool)
    function = (schema or {}).get("function")
    return function if isinstance(function, dict) else None


async def _declared(tool: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The declaration and the registered schema of a remote tool, or 404."""
    declared = (await asyncio.to_thread(declarations)).get(tool)
    function = _schema(tool) if declared is not None else None
    if declared is None or function is None:
        raise Refused(404, rc.ERR_TOOL_UNKNOWN)
    return declared, function


# ── Catalogue ────────────────────────────────────────────────────────────────

#: Absolute-looking paths in a check's detail: where an instance keeps its
#: files is not a fact another tenant gets.
_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\s\\/'\"]+){2,}[\\/]?")
#: A URL in a check's detail. Only its scheme, host and port are kept: its
#: credentials (``user:pass@``), path, query and fragment are dropped.
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]*[^\s'\"<>.,:;)\]]")
_DETAIL_MAX = 200


def _bare_url(match: re.Match[str]) -> str:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(match.group(0))
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "<url>"
    # Nothing after the authority: services carry credentials in the path
    # (webhook tokens, bot tokens), and the redactor knows none of them.
    return f"{parts.scheme}://{host}{port}"


def _clean(text: str) -> str:
    """A check's detail as another tenant may read it: secrets redacted,
    filesystem paths replaced, URLs cut to scheme, host and port."""
    from robothor.secrets.redaction import redact

    urls: list[str] = []

    def hold(match: re.Match[str]) -> str:
        urls.append(redact(_bare_url(match)))
        return f"\x00{len(urls) - 1}\x00"

    # URLs first: the redactor rewrites a URL's credentials in place, which
    # would leave the URL unrecognisable to the path scrubber.
    held = redact(_URL_RE.sub(hold, str(text or "")[:4096]))
    scrubbed = _PATH_RE.sub("<path>", held)
    restored = re.sub("\x00(\\d+)\x00", lambda m: urls[int(m.group(1))], scrubbed)
    return restored[:_DETAIL_MAX]


def _check_status(severity: str, status: str) -> str:
    if status == "pass":
        return "ok"
    if status == "skip":
        return "skip"
    return "fail" if severity == "required" else "warn"


async def _run_checks() -> list[dict[str, Any]]:
    """The installed plugins' doctor checks, run offline, redacted."""
    from robothor.doctor import runner
    from robothor.doctor.context import DoctorContext
    from robothor.doctor.registry import plugin_checks

    checks = await asyncio.to_thread(plugin_checks)
    if not checks:
        return []
    report = await runner.run(
        DoctorContext(offline=True, total_timeout_s=float(rc.CHECKS_BUDGET_S)), checks=list(checks)
    )
    return [
        {
            "name": row.id,
            "status": _check_status(row.severity, row.status),
            "detail": _clean(row.detail),
        }
        for row in report.results
    ]


def _plugins() -> list[dict[str, Any]]:
    from robothor.plugins.inventory import inventory

    return [
        {"name": s.name, "version": s.version, "enabled": bool(s.enabled and s.state == "loaded")}
        for s in inventory()
    ]


async def _plugins_and_checks() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Plugins and checks, cached for ``CHECK_CACHE_TTL_S``."""
    global _extras
    now = time.monotonic()
    if _extras is not None and now - _extras[0] < rc.CHECK_CACHE_TTL_S:
        return _extras[1], _extras[2]
    try:
        plugins = await asyncio.to_thread(_plugins)
    except Exception:  # noqa: BLE001 - a broken inventory must not break the catalogue
        logger.warning("remote tools: plugin inventory unavailable", exc_info=True)
        plugins = []
    try:
        checks = await _run_checks()
    except Exception:  # noqa: BLE001 - a broken check must not break the catalogue
        logger.warning("remote tools: plugin checks unavailable", exc_info=True)
        checks = []
    _extras = (now, plugins, checks)
    return plugins, checks


async def catalogue(tenant_id: str) -> dict[str, Any]:
    """``GET /api/admin/remote-tools``: what this tenant offers its parent."""
    declared = await asyncio.to_thread(declarations)
    tools: list[dict[str, Any]] = []
    for name in sorted(declared):
        function = _schema(name)
        if function is None:
            continue
        spec = declared[name]
        tools.append(
            {
                "name": name,
                "plugin": spec["plugin"],
                "access": spec["access"],
                "attestations": list(spec["attestations"]),
                "description": str(function.get("description") or "")[: rc.DESCRIPTION_MAX_CHARS],
            }
        )
    plugins, checks = await _plugins_and_checks()
    return {
        "tenant_id": tenant_id,
        "as_of": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "plugins": plugins,
        "tools": tools,
        "checks": checks,
    }


async def describe(tool: str) -> dict[str, Any]:
    """``GET /api/admin/remote-tools/{tool}``: one tool's declaration and schema."""
    spec, function = await _declared(tool)
    return {
        "name": tool,
        "plugin": spec["plugin"],
        "access": spec["access"],
        "attestations": list(spec["attestations"]),
        "notes": spec["notes"],
        "description": str(function.get("description") or ""),
        "parameters": function.get("parameters") or {"type": "object", "properties": {}},
    }


# ── Argument validation (the JSON Schema subset tool schemas use) ────────────

_TYPES: dict[str, Any] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def schema_problem(value: Any, schema: Any, where: str = "args") -> str | None:
    """Why ``value`` does not fit ``schema``, or None.

    Types, ``enum``, an object's ``required``, ``properties`` and
    ``additionalProperties: false``, and an array's ``items``. A keyword
    outside that subset is not checked: the tool's handler still validates
    what it reads.
    """
    if not isinstance(schema, dict):
        return None
    expected = schema.get("type")
    if expected is not None:
        names = expected if isinstance(expected, list) else [expected]
        known = [n for n in names if n in _TYPES]
        if known and not any(_TYPES[n](value) for n in known):
            return f"{where} must be {' or '.join(known)}"
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        return f"{where} must be one of the allowed values"
    if isinstance(value, dict):
        raw_properties = schema.get("properties")
        properties: dict[str, Any] = raw_properties if isinstance(raw_properties, dict) else {}
        for key in schema.get("required") or ():
            if key not in value:
                return f"{where}.{key} is required"
        if schema.get("additionalProperties") is False:
            extra = sorted(str(k) for k in value if k not in properties)
            if extra:
                return f"{where} has unknown parameter(s): {', '.join(extra)}"
        for key, sub in properties.items():
            if key in value:
                problem = schema_problem(value[key], sub, f"{where}.{key}")
                if problem:
                    return problem
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            problem = schema_problem(item, schema["items"], f"{where}[{index}]")
            if problem:
                return problem
    return None


# ── The request ledger (remote_tool_requests) ────────────────────────────────


def claim_request(
    tenant_id: str, request_id: str, tool: str, args_digest: str
) -> dict[str, Any] | None:
    """Claim ``request_id`` as running for ``tool`` with ``args_digest``.

    None when claimed now, else the existing row ``{state, result, tool,
    args_digest}``, unchanged. Blocking; raises when the ledger cannot be read.
    """
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO remote_tool_requests (tenant_id, request_id, tool, args_digest, state) "
            "VALUES (%s, %s, %s, %s, 'running') ON CONFLICT (tenant_id, request_id) DO NOTHING "
            "RETURNING request_id",
            (tenant_id, request_id, tool, args_digest),
        )
        if cur.fetchone() is not None:
            return None
        cur.execute(
            "SELECT state, result, tool, args_digest FROM remote_tool_requests "
            "WHERE tenant_id = %s AND request_id = %s",
            (tenant_id, request_id),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError("a claimed request could not be read back")
    result = row[1]
    if isinstance(result, str):
        result = json.loads(result)
    return {"state": row[0], "result": result, "tool": row[2], "args_digest": row[3]}


def finish_request(tenant_id: str, request_id: str, result: dict[str, Any]) -> None:
    """Mark a claimed request done with the answer it gave. Blocking."""
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE remote_tool_requests SET state = 'done', result = %s::jsonb, "
            "finished_at = NOW() WHERE tenant_id = %s AND request_id = %s",
            (json.dumps(result, default=str), tenant_id, request_id),
        )


def release_request(tenant_id: str, request_id: str) -> None:
    """Drop a RUNNING claim whose tool provably never ran. Blocking."""
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM remote_tool_requests "
            "WHERE tenant_id = %s AND request_id = %s AND state = 'running'",
            (tenant_id, request_id),
        )


# ── Audit ────────────────────────────────────────────────────────────────────


def audit(
    *,
    tenant_id: str,
    home_tenant: str,
    user_id: str,
    agent_id: str,
    tool: str,
    access: str,
    outcome: str,
    dry_run: bool,
    request_id: str | None,
    args: Any,
    correlation_id: str | None = None,
) -> None:
    """One ``agent.remote_tool_call`` row under this tenant. Never raises."""
    try:
        from robothor.audit.logger import log_event
        from robothor.engine.event_writer import get_event_writer

        details: dict[str, Any] = {
            "home_tenant": home_tenant,
            "user_id": user_id,
            "agent_id": agent_id,
            "tool": tool,
            "access": access,
            "outcome": outcome,
            "dry_run": dry_run,
            "request_id": request_id,
            "args_digest": rc.args_digest(args),
        }
        if correlation_id:
            details["correlation_id"] = correlation_id[:128]
        from robothor.audit.logger import COLUMN_LIMITS

        agent = agent_id[:_AGENT_ID_MAX]
        room = COLUMN_LIMITS["actor"] - len("remote::") - len(agent)
        get_event_writer().submit(
            log_event,
            event_type=rc.EVENT_REMOTE_TOOL_CALL,
            action=tool,
            category="agent",
            # Cut to the column: a longer value would lose the whole row.
            actor=f"remote:{home_tenant[:room]}:{agent}",
            user_id=user_id,
            details=details,
            target=tenant_id[: COLUMN_LIMITS["target"]],
            status=rc.audit_status(outcome, access),
            tenant_id=tenant_id,
        )
    except Exception:  # noqa: BLE001 - audit must not break the call it records
        logger.warning("remote tool audit row could not be queued", exc_info=True)


# ── Execute ──────────────────────────────────────────────────────────────────


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


async def _identity(requested_by: Any, home: str, here: str, access: str) -> tuple[str, str]:
    """``(user_id, role)`` for this call, re-derived here; or a refusal."""
    if not home or home == here:
        raise Refused(403, rc.ERR_NOT_PERMITTED)
    if requested_by is not None:
        from robothor.auth.acting import acting_role
        from robothor.rooms.keys import canonical_uuid

        user_id = canonical_uuid(requested_by)
        role = await asyncio.to_thread(acting_role, user_id, home, here) if user_id else None
        if not user_id or role is None:
            raise Refused(403, rc.ERR_NOT_PERMITTED)
        if access == rc.ACCESS_WRITE and role != "owner":
            raise Refused(403, rc.ERR_WRITE_FORBIDDEN)
        return user_id, role
    if access == rc.ACCESS_WRITE:
        raise Refused(403, rc.ERR_WRITE_FORBIDDEN)
    from robothor.auth.acting import parent_agent_grant

    if not await asyncio.to_thread(parent_agent_grant, home, here):
        raise Refused(403, rc.ERR_NOT_PERMITTED)
    return "", rc.ROLE_PARENT_AGENT


def _answer(
    outcome: str, request_id: Any, tool: str, result: Any, would: Any = None
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "request_id": request_id,
        "tool": tool,
        "result": result,
        "would": would,
    }


#: The keys of a tool result that say how a call ended.
_SIGNALS = ("error", "refused", "gate", "gate_name", "outcome_unknown", "tool_crashed")


def _text_keys(value: Any, seen: frozenset[int] = frozenset()) -> Any:
    """``value`` with every mapping key as text (a UUID, datetime or tuple key
    would stop ``json.dumps``). Raises ValueError on a cycle."""
    if isinstance(value, dict | list | tuple):
        if id(value) in seen:
            raise ValueError("circular result")
        inner = seen | {id(value)}
        if isinstance(value, dict):
            return {
                (k if isinstance(k, str) else str(k)): _text_keys(v, inner)
                for k, v in value.items()
            }
        return [_text_keys(v, inner) for v in value]
    return value


def _plain(result: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """``result`` as strict JSON (anything else as text, NaN and infinities as
    strings), and its encoded size."""

    def _text_constant(name: str) -> str:
        return name  # NaN, Infinity, -Infinity: kept as their names

    try:
        text = json.dumps(_text_keys(result), default=str)
        plain = json.loads(text, parse_constant=_text_constant)
        encoded = json.dumps(plain, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        # A circular result, or one deeper than JSON goes. The signals the
        # caller settles on come along, as text, so nothing reads as success.
        plain = {"result_unencodable": True, "type": type(result).__name__}
        for key in _SIGNALS:
            if key in result:
                value = result[key]
                plain[key] = value if isinstance(value, bool) else str(value)[:500]
        encoded = json.dumps(plain)
    if not isinstance(plain, dict):
        plain = {"result": plain}
    return plain, len(encoded.encode("utf-8"))


def _rbac_denied(result: dict[str, Any]) -> bool:
    return bool(result.get("refused")) and result.get("gate") == "role"


def _refused_before_running(result: dict[str, Any]) -> bool:
    """A control declined the call (the engine's refusal marker): nothing ran."""
    return result.get("refused") is True


def _outcome_unknown(result: dict[str, Any]) -> bool:
    """A write's result that cannot say whether the remote system changed.

    The signals the effect ledger already reads: the tool's own
    ``outcome_unknown`` (which the dispatcher also sets for a write whose
    transport failed, ``response_failure``) and ``tool_crashed`` (the tool
    raised). A plain error the tool RETURNED is a completed call: stored,
    replayed, never fenced. (A timeout never gets here: it keeps the claim.)
    """
    if _refused_before_running(result):
        return False
    return result.get("outcome_unknown") is True or result.get("tool_crashed") is True


async def execute(
    tenant_id: str,
    body: Any,
    *,
    correlation_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """``POST /api/admin/remote-tools/call``, after the caller check.

    Returns ``(status, body)`` and audits every answer, refusals included.
    """
    body = body if isinstance(body, dict) else {}
    tool = _text(body.get("tool"))
    access = _text(body.get("access"))
    home = _text(body.get("home_tenant"))
    agent_id = _text(body.get("agent_id"))[:_AGENT_ID_MAX]
    raw_request_id = body.get("request_id")
    # Preserve request_id on reads for end-to-end auditing; only writes claim,
    # replay, or release rows in remote_tool_requests.
    request_id = (
        raw_request_id[:200] if isinstance(raw_request_id, str) and raw_request_id.strip() else None
    )
    if correlation_id is None:
        raw_cid = body.get("correlation_id")
        if isinstance(raw_cid, str) and raw_cid.strip():
            correlation_id = raw_cid.strip()[:128]
    args = body.get("args", {})
    dry_run_asked = body.get("dry_run", False)
    seen: dict[str, Any] = {"user_id": "", "dry_run": dry_run_asked is True}

    def audited(status: int, payload: dict[str, Any], outcome: str) -> tuple[int, dict[str, Any]]:
        audit(
            tenant_id=tenant_id,
            home_tenant=home,
            user_id=seen["user_id"],
            agent_id=agent_id,
            tool=tool,
            access=access,
            outcome=outcome,
            dry_run=seen["dry_run"],
            request_id=request_id,
            correlation_id=correlation_id,
            args=args,
        )
        return status, payload

    try:
        status, payload = await _execute(
            tenant_id, tool, access, home, agent_id, request_id, args, dry_run_asked, body, seen
        )
    except Refused as refused:
        return audited(refused.status, refused.body(), refused.code)
    except Exception:
        # Audited like every other answer. A write's claim, if it was taken,
        # stays running: whether the tool ran is unknown, so it never re-runs.
        logger.exception("remote tool call failed")
        return audited(
            500,
            {"error": "internal_error", "message": "the call failed", "attestation": None},
            "internal_error",
        )
    if payload.get("outcome_unknown") is True:
        return audited(status, payload, rc.ERR_OUTCOME_UNKNOWN)
    return audited(status, payload, str(payload.get("outcome") or payload.get("error")))


async def _execute(
    tenant_id: str,
    tool: str,
    access: str,
    home: str,
    agent_id: str,
    request_id: str | None,
    args: Any,
    dry_run_asked: Any,
    body: dict[str, Any],
    seen: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    write = access == rc.ACCESS_WRITE
    # 2. the declaration
    spec, function = await _declared(tool)
    if spec["access"] != access:
        raise Refused(409, rc.ERR_ACCESS_MISMATCH)
    # 3. who is asking
    user_id, role = await _identity(body.get("requested_by"), home, tenant_id, access)
    seen["user_id"] = user_id
    # 4. attestations
    presented = {t for t in body.get("attestations") or () if isinstance(t, str)}
    for token in spec["attestations"]:
        if token not in presented:
            raise Refused(403, rc.ERR_ATTESTATION_MISSING, attestation=token)
    # 5. arguments
    if not isinstance(dry_run_asked, bool):
        raise Refused(422, rc.ERR_BAD_ARGUMENTS, "dry_run must be true or false.")
    if not write and dry_run_asked:
        raise Refused(422, rc.ERR_BAD_ARGUMENTS, "A read has no dry run; drop dry_run.")
    parameters = function.get("parameters") or {"type": "object", "properties": {}}
    properties = parameters.get("properties") if isinstance(parameters, dict) else None
    if (
        isinstance(args, dict)
        and "dry_run" in args
        and not (isinstance(properties, dict) and "dry_run" in properties)
    ):
        # Most likely meant as org_tool_write's own dry run: the tool would
        # ignore it and run for real.
        raise Refused(
            422,
            rc.ERR_BAD_ARGUMENTS,
            "This tool takes no dry_run argument; pass dry_run at the top level of "
            "the call, beside args, for a dry run.",
        )
    problem = (
        "args must be an object" if not isinstance(args, dict) else schema_problem(args, parameters)
    )
    if problem:
        raise Refused(422, rc.ERR_BAD_ARGUMENTS, f"The arguments do not fit the tool: {problem}.")
    # 6. a dry run executes nothing
    if write and dry_run_asked:
        seen["dry_run"] = True
        return 200, _answer(
            rc.OUTCOME_DRY_RUN, request_id, tool, None, {"tool": tool, "args": args}
        )
    # 7. a write runs at most once
    if write:
        if not request_id:
            raise Refused(422, rc.ERR_BAD_ARGUMENTS, "A remote write needs a request_id.")
        replay = await _claim(tenant_id, request_id, tool, rc.args_digest(args))
        if replay is not None:
            return replay
    # 8. the normal dispatch, confined to this tenant
    status, payload, settle = await _dispatch(
        tenant_id, tool, args, home, agent_id, user_id, role, request_id, write=write
    )
    if write and request_id:
        await _settle(tenant_id, request_id, settle, status, payload)
    return status, payload


async def _settle(
    tenant_id: str, request_id: str, settle: str, status: int, payload: dict[str, Any]
) -> None:
    """What a write's claim becomes: ``done`` with its answer, released (a
    control refused it, nothing ran), or kept ``running`` (outcome unknown, so
    a replay is a 409 and the write is never run again)."""
    if settle == _KEEP:
        return
    try:
        if settle == _RELEASE:
            await asyncio.to_thread(release_request, tenant_id, request_id)
        else:
            await asyncio.to_thread(
                finish_request, tenant_id, request_id, {"status": status, "body": payload}
            )
    except Exception:  # noqa: BLE001 - the claim stays running: a 409 later, never a re-run
        logger.warning("remote tool request claim could not be settled", exc_info=True)


#: How :func:`_dispatch` says to settle a write's claim.
_DONE, _RELEASE, _KEEP = "done", "release", "keep"


async def _claim(
    tenant_id: str, request_id: str, tool: str, digest: str
) -> tuple[int, dict[str, Any]] | None:
    """None when this call may run; else the stored answer (replayed); or 409.

    A finished row answers only the call it was claimed for: another tool or
    other arguments under the same id is ``remote_request_mismatch``.
    """
    try:
        prior = await asyncio.to_thread(claim_request, tenant_id, request_id, tool, digest)
    except Exception:  # noqa: BLE001 - an unreadable ledger is an unknown outcome
        logger.warning("remote tool request ledger unavailable", exc_info=True)
        raise Refused(409, rc.ERR_OUTCOME_UNKNOWN) from None
    if prior is None:
        return None
    stored = prior.get("result")
    if (
        prior.get("state") != "done"
        or not isinstance(stored, dict)
        or not isinstance(stored.get("body"), dict)
    ):
        raise Refused(409, rc.ERR_OUTCOME_UNKNOWN)
    if prior.get("tool") != tool or prior.get("args_digest") != digest:
        raise Refused(409, rc.ERR_REQUEST_MISMATCH)
    status = int(stored.get("status") or 200)
    body = dict(stored["body"])
    if status == 200:
        # The first answer's outcome stays readable: a replayed error is
        # still an error to the caller.
        body["original_outcome"] = body.get("outcome")
        body["outcome"] = rc.OUTCOME_REPLAYED
    return status, body


async def _dispatch(
    tenant_id: str,
    tool: str,
    args: dict[str, Any],
    home: str,
    agent_id: str,
    user_id: str,
    role: str,
    request_id: str | None,
    *,
    write: bool,
) -> tuple[int, dict[str, Any], str]:
    """``(status, answer, how to settle a write's claim)``."""
    from robothor.engine.tools.registry import get_registry

    try:
        async with asyncio.timeout(TIMEOUT_S):
            result = await get_registry().execute(
                tool,
                args,
                agent_id=f"remote:{home}:{agent_id}",
                run_id="",
                tenant_id=tenant_id,
                user_id=user_id,
                user_role=role,
                accessible_tenant_ids=(tenant_id,),
                timeout=0,  # this module's own budget, so a timeout is told apart
            )
    except TimeoutError:
        raise Refused(504, rc.ERR_TIMEOUT) from None
    if not isinstance(result, dict):
        result = {"result": result}
    if _rbac_denied(result):
        # The role refused before the handler ran, so a write's claim is
        # released for a retry. A read has no claim to release.
        if write and request_id:
            try:
                await asyncio.to_thread(release_request, tenant_id, request_id)
            except Exception:  # noqa: BLE001 - a kept claim is a 409 later, never a re-run
                logger.warning("remote tool request claim could not be released", exc_info=True)
        raise Refused(403, rc.ERR_NOT_PERMITTED)
    # One plain-JSON copy of the result, used for the size, the ledger and the
    # answer alike: a datetime, Decimal, UUID or NaN would otherwise pass the
    # size check, be stored, and then fail to render AFTER the write ran.
    # How the call ended is read from the RAW result, before it is made plain.
    outcome = rc.OUTCOME_ERROR if "error" in result else rc.OUTCOME_OK
    settle = _DONE
    unknown = False
    if write and _refused_before_running(result):
        settle = _RELEASE  # a control refused it: a retry may run once lifted
    elif write and _outcome_unknown(result):
        settle, unknown = _KEEP, True
    result, size = _plain(result)
    if size > rc.REMOTE_RESULT_MAX_BYTES:
        if not write:
            return 413, refusal_body(rc.ERR_TOO_LARGE), settle
        # A write has acted: it is answered as done, its result withheld,
        # never as a refusal a caller would retry.
        answer = _answer(outcome, request_id, tool, None)
        answer["result_withheld"] = {
            "reason": rc.WITHHELD_TOO_LARGE,
            "bytes": size,
            "max_bytes": rc.REMOTE_RESULT_MAX_BYTES,
        }
    else:
        answer = _answer(outcome, request_id, tool, result)
    if unknown:
        answer["outcome_unknown"] = True
    return 200, answer, settle
