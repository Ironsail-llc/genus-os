"""Google Workspace (gws CLI) tool handlers."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.engine.tools.constants import (
    CALENDAR_ADD_ATTENDEES_TOOL,
    CALENDAR_READ_TOOLS,
    CALENDAR_RESPOND_TOOL,
    CALENDAR_UPDATE_TOOL,
    CALENDAR_WRITE_TOOLS,
    CHAT_SEND_TOOLS,
    CHAT_TOOLS,
    MAIL_ATTACHMENT_TOOL,
    MAIL_WRITE_TOOLS,
    MAX_TOOL_OUTPUT_CHARS,
    WORKSPACE_TOOLS,
)
from robothor.workspace.bridge import bind_engine_loop

# The Gmail parsers live with the Google adapter now (pure, provider-side). The
# names stay importable from here: autonomy/mailbox.py, autonomy/verification.py
# and the tests reach them through this module.
# Re-exported under their old names: autonomy/ and existing tests import
# these from gws. `x as x` marks the re-export explicit for mypy.
from robothor.workspace.google.gmail_parse import (
    _decode_b64 as _decode_b64,
)
from robothor.workspace.google.gmail_parse import (
    _extract_attachments as _extract_attachments,
)
from robothor.workspace.google.gmail_parse import (
    _extract_body as _extract_body,
)
from robothor.workspace.google.gmail_parse import (
    _header_map as _header_map,
)
from robothor.workspace.google.gmail_parse import (
    _html_to_text as _html_to_text,
)
from robothor.workspace.google.gmail_parse import (
    _HtmlToText as _HtmlToText,
)
from robothor.workspace.google.gmail_parse import (
    _shape_envelope as _shape_envelope,
)
from robothor.workspace.google.gmail_parse import (
    _shape_message as _shape_message,
)
from robothor.workspace.google.gmail_parse import (
    _strip_non_content_regions as _strip_non_content_regions,
)
from robothor.workspace.google.gmail_parse import (
    _walk_parts as _walk_parts,
)
from robothor.workspace.query import parse_query
from robothor.workspace.types import CalendarRef, as_calendar_ref

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from robothor.engine.tools.dispatch import ToolContext
    from robothor.workspace.protocols import (
        BlockingCalendar,
        BlockingMail,
        CalendarProvider,
        Workspace,
    )
    from robothor.workspace.types import EventQuery

logger = logging.getLogger(__name__)

# ── What has to fit in a tool result ──────────────────────────────────
#
# `MAX_TOOL_OUTPUT_CHARS` is the cap applied when a tool result is PERSISTED
# with the run step (see robothor/engine/tools/constants.py for where it does
# and does not apply). Past it the stored JSON is cut head-and-tail with a
# marker in the middle. `GMAIL_BODY_MAX_CHARS` is derived from the cap so that
# raising the cap raises it; the rest are picked, and `_fit_one_message` is
# what makes a picked number safe — it measures the real result and sheds
# fields until it fits.

#: Room for the headers, labels, snippet and JSON punctuation around a body.
#:
#: Picked, not derived — the docstring above used to claim otherwise. It is a
#: measured-generous guess at what a normal envelope costs, and the reason it
#: does not have to be exact is `_fit_one_message`, which measures the real
#: thing and sheds fields until it fits.
_GMAIL_ENVELOPE_CHARS = 1500

#: Default cap on ONE message's decoded body. A body longer than this is cut
#: here, by the handler, which can say `body_truncated` and keep the beginning
#: intact — rather than by the engine, which cuts blind and lands its hole
#: wherever the character count falls.
GMAIL_BODY_MAX_CHARS = MAX_TOOL_OUTPUT_CHARS - _GMAIL_ENVELOPE_CHARS

#: The floor a per-message budget never goes below in a long thread, so that
#: "the messages in order" does not degrade into a list of empty strings.
GMAIL_THREAD_MIN_BODY_CHARS = 300

#: The longest a single header may be in a SEARCH result. A `To:` addressed to
#: a distribution list is routinely a few KB on its own — one realistic header
#: measured at 2,268 characters, 1.5x the entire envelope allowance — and one
#: such message used to starve every other result out of the answer. Generous
#: enough to keep a real recipient list readable, small enough that it cannot
#: eat the budget.
GMAIL_SEARCH_HEADER_MAX_CHARS = 200

#: How many messages one search describes, however many the query matched.
#: Each result carries its headers now, so a hundred of them would be a
#: hundred results with a hole in the middle. Fewer, whole, beats more, cut.
GMAIL_SEARCH_MAX_RESULTS = 25

#: Metadata fetches issued at once when describing a search's results. The CLI
#: spawns a process per call; this is a small enough number to be polite to
#: Google and large enough that ten results do not cost ten round trips.
GMAIL_METADATA_CONCURRENCY = 5


def _resolve_robothor_email() -> str:
    """Resolve the bot's own email for duplicate-reply detection.

    ROBOTHOR_AI_EMAIL is the bot's sending address (e.g. bot@example.com).
    This must NOT use owner_config/ROBOTHOR_OWNER_EMAIL — that is the operator's
    address, and stripping it from reply recipients causes "No recipients
    found in thread" errors on every thread the operator is part of.

    Callers MUST truthiness-check before substring matching —
    `"" in <anything>` is True, which silently drops every reply.
    """
    # ROBOTHOR_AI_EMAIL is the bot's email — always prefer it
    ai_email = os.environ.get("ROBOTHOR_AI_EMAIL", "").lower().strip()
    if ai_email:
        return ai_email
    # Fallback: try owner_config only if AI email not set (legacy installs)
    try:
        from robothor.owner_config import load_owner_config

        cfg = load_owner_config()
        if cfg is not None and cfg.email:
            return cfg.email.lower().strip()
    except Exception as e:  # noqa: BLE001 - callers treat "" as unknown
        logger.debug("Bot email not resolvable from owner config: %s", e)
    return ""


ROBOTHOR_EMAIL = _resolve_robothor_email()
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")

HANDLERS: dict[str, Any] = {}

#: Every calendar tool: what a provider without a calendar refuses up front.
CALENDAR_TOOLS: frozenset[str] = CALENDAR_READ_TOOLS | CALENDAR_WRITE_TOOLS


# ── The transport seam ─────────────────────────────────────────────────
# Every mail and calendar call below goes through the workspace provider the
# `workspace_provider` setting selects (Google, over the gws CLI, by default).
# Only TRANSPORT moves behind it: every guard in this module — do-not-contact,
# no-auto, dedup, duplicate-reply, reply-all assembly, CRM write-through,
# benchmark refusal — stays here and runs before any provider is called.
# These handlers run in a worker thread, so they use the provider's
# synchronous face (`robothor.workspace.bridge.blocking`).


#: The platform tenant of the tool call being served. Set by the async handler
#: and copied into the worker thread by ``asyncio.to_thread``, so a provider
#: with per-tenant credentials (Microsoft 365) reads the right vault.
_tool_tenant: ContextVar[str | None] = ContextVar("gws_tool_tenant", default=None)


@contextmanager
def _bind_tenant(tenant_id: str | None) -> Iterator[None]:
    token = _tool_tenant.set(tenant_id)
    try:
        yield
    finally:
        _tool_tenant.reset(token)


def _workspace() -> Workspace:
    from robothor.workspace import get_workspace

    return get_workspace(_tool_tenant.get())


def _mail() -> BlockingMail:
    from robothor.workspace.bridge import blocking

    mail: BlockingMail = blocking(_workspace().mail)
    return mail


def _calendar_provider() -> CalendarProvider:
    return _workspace().calendar


def _calendar() -> BlockingCalendar:
    from robothor.workspace.bridge import blocking

    calendar: BlockingCalendar = blocking(_calendar_provider())
    return calendar


def _workspace_unavailable(tool_name: str, tenant_id: str | None) -> dict[str, Any] | None:
    """The refusal when the configured provider cannot serve this tool's family yet.

    A provider lists a family it cannot serve in ``Workspace.unavailable``;
    that family's tools are refused here, before any guard or transport runs.
    Google and Microsoft 365 both serve mail and calendar, so today this only
    reports a provider that cannot be built (unknown, or not configured).
    """
    from robothor.workspace import get_workspace
    from robothor.workspace.bridge import error_result
    from robothor.workspace.errors import Unsupported, WorkspaceError

    try:
        ws = get_workspace(tenant_id)
    except WorkspaceError as exc:
        return error_result(exc)
    family = "calendar" if tool_name in CALENDAR_TOOLS else "mail"
    reason = ws.unavailable.get(family)
    if reason:
        return error_result(Unsupported(reason, code="provider_not_available"))
    return None


#: What a chat tool says on a workspace with no chat service behind it.
CHAT_UNAVAILABLE = (
    "Google Chat is not available on a Microsoft 365 workspace; Teams chat is a later phase"
)


def _chat_unavailable(tenant_id: str | None) -> dict[str, Any] | None:
    """The refusal for a ``gws_chat_*`` call the configured provider cannot serve.

    The chat tools speak to Google Chat through the gws CLI. A workspace whose
    capabilities declare no chat (Microsoft 365) has no Google account behind
    that CLI, so the call is refused here, before any subprocess, rather than
    failing later with a confusing "gws is not signed in".
    """
    from robothor.workspace import get_workspace
    from robothor.workspace.bridge import error_result
    from robothor.workspace.errors import Unsupported, WorkspaceError

    try:
        ws = get_workspace(tenant_id)
    except WorkspaceError as exc:
        return error_result(exc)
    if ws.capabilities.get("chat", "none") == "google_chat":
        return None
    message = (
        CHAT_UNAVAILABLE
        if ws.provider == "microsoft365"
        else (f"Google Chat is not available on a {ws.provider} workspace")
    )
    return error_result(Unsupported(message, code="provider_not_available"))


def _workspace_provider_name() -> str:
    """Which provider serves the calendar: the CRM keys its event rows by it."""
    return _workspace().provider


# ── Contact 360 write-through helpers ────────────────────────────────────────
# After a successful gws Gmail / Calendar write, mirror it into the Contact
# 360 fabric (message + message_participant + timeline_activity, or
# calendar_event + participants). Best-effort — failure does not propagate.


def _resolve_person_by_email(email: str, *, tenant_id: str | None = None) -> str | None:
    """Look up person_id for an email address. Checks contact_identifiers
    across any channel (production data has operator emails on channel='api'
    and channel='email' mixed), and falls back to crm_people.email /
    additional_emails so the operator and any other person who only has
    their address on the person row still resolves."""
    try:
        from robothor.db.connection import get_connection

        addr = email.lower().strip()
        if not addr:
            return None
        # The mail writer already bound the actor for the entire operation.
        # Filter both lookup paths as well, including on privileged connections.
        with get_connection() as conn:
            cur = conn.cursor()
            # 1. contact_identifiers — any channel where identifier matches.
            identifier_sql = """
                SELECT ci.person_id
                  FROM contact_identifiers ci
                  JOIN crm_people p ON p.id = ci.person_id
                 WHERE lower(ci.identifier) = %s
                   AND p.deleted_at IS NULL
            """
            identifier_params: list[str] = [addr]
            if tenant_id:
                identifier_sql += " AND ci.tenant_id = %s AND p.tenant_id = %s"
                identifier_params.extend((tenant_id, tenant_id))
            cur.execute(identifier_sql + " LIMIT 1", tuple(identifier_params))
            row = cur.fetchone()
            if row:
                pid = row[0] if not isinstance(row, dict) else row.get("person_id")
                if pid:
                    return str(pid)
            # 2. crm_people direct match (primary email + additional_emails JSONB).
            person_sql = """
                SELECT id
                  FROM crm_people
                 WHERE deleted_at IS NULL
                   AND (lower(email) = %s
                        OR additional_emails::text ILIKE %s)
            """
            person_params = [addr, f'%"{addr}"%']
            if tenant_id:
                person_sql += " AND tenant_id = %s"
                person_params.append(tenant_id)
            cur.execute(person_sql + " LIMIT 1", tuple(person_params))
            row = cur.fetchone()
            if row:
                pid = row[0] if not isinstance(row, dict) else row.get("id")
                return str(pid) if pid else None
            return None
    except Exception as e:  # noqa: BLE001
        logger.debug("email person resolve failed: %s", e)
        return None


def _record_sent_email(
    *,
    result: dict[str, Any],
    to: str,
    cc: str,
    subject: str,
    body: str,
    tenant_id: str | None = None,
) -> None:
    """Write message_thread + message + message_participant + timeline_activity
    for a gmail send response. Called only on success (no 'error' key).
    """
    try:
        from robothor.db.connection import get_connection, tenant_scope

        if not tenant_id:
            logger.warning("gws email write-through skipped: tenant context missing")
            return

        if not isinstance(result, dict) or "error" in result:
            return
        gmail_id = result.get("id")
        thread_id_ext = result.get("threadId") or gmail_id
        if not gmail_id or not thread_id_ext:
            return
        recipients = [addr for addr in _EMAIL_RE.findall(to or "") if addr]
        cc_recipients = [addr for addr in _EMAIL_RE.findall(cc or "") if addr]
        if not recipients and not cc_recipients:
            return

        with tenant_scope(tenant_id), get_connection() as conn:
            cur = conn.cursor()

            # 1. message_thread upsert.
            cur.execute(
                """
                INSERT INTO message_thread
                    (tenant_id, channel, external_thread_id, subject,
                     last_message_at, message_count)
                VALUES (%s, 'email', %s, %s, NOW(), 1)
                ON CONFLICT (tenant_id, channel, external_thread_id)
                DO UPDATE SET last_message_at = EXCLUDED.last_message_at,
                              message_count   = message_thread.message_count + 1,
                              updated_at      = NOW()
                RETURNING id
                """,
                (tenant_id, str(thread_id_ext), subject or None),
            )
            row = cur.fetchone()
            thread_row_id = row[0] if not isinstance(row, dict) else row["id"]

            # 2. message insert.
            snippet = (body or "")[:200]
            cur.execute(
                """
                INSERT INTO message
                    (tenant_id, thread_id, channel, direction,
                     external_message_id, subject, body_text, snippet, occurred_at)
                VALUES (%s, %s, 'email', 'outbound', %s, %s, %s, %s, NOW())
                ON CONFLICT (tenant_id, channel, external_message_id)
                DO UPDATE SET thread_id = EXCLUDED.thread_id
                RETURNING id, (xmax = 0) AS inserted
                """,
                (
                    tenant_id,
                    thread_row_id,
                    str(gmail_id),
                    subject or None,
                    body or None,
                    snippet or None,
                ),
            )
            r = cur.fetchone()
            if isinstance(r, dict):
                message_id, inserted = r["id"], r["inserted"]
            else:
                message_id, inserted = r[0], r[1]
            if not inserted:
                return  # already linked — don't duplicate participants/timeline

            # 3. participants per role. Sender is the operator (ROBOTHOR_EMAIL).
            told: set[str] = set()
            for role, addrs in (("to", recipients), ("cc", cc_recipients)):
                for addr in addrs:
                    pid = _resolve_person_by_email(addr, tenant_id=tenant_id)
                    cur.execute(
                        """
                        INSERT INTO message_participant
                            (tenant_id, message_id, role, person_id, handle)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (tenant_id, message_id, role, pid, addr),
                    )
                    # 4. timeline_activity for resolved recipients.
                    # One row each: the table keeps one per source id.
                    if pid and pid not in told:
                        source_id = f"{message_id}:{pid}" if told else str(message_id)
                        told.add(pid)
                        cur.execute(
                            """
                            INSERT INTO timeline_activity
                                (tenant_id, person_id, occurred_at, activity_type,
                                 source_table, source_id, channel, direction,
                                 title, snippet)
                            VALUES (%s, %s, NOW(), 'email', 'message', %s,
                                    'email', 'outbound', %s, %s)
                            ON CONFLICT (tenant_id, source_table, source_id) DO NOTHING
                            """,
                            (
                                tenant_id,
                                pid,
                                source_id,
                                subject or None,
                                snippet or None,
                            ),
                        )

            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("gws email write-through failed: %s", e)


def _record_calendar_event(
    *,
    result: dict[str, Any],
    tenant_id: str | None = None,
    provider: str = "google",
) -> None:
    """Upsert calendar_event + calendar_event_participant rows from a gws
    calendar-create response. Emits timeline_activity per resolved attendee.

    The row is keyed by ``(tenant_id, provider, external_event_id)``
    (migration 148). Google events also keep ``google_event_id`` (dual-write);
    other providers leave it NULL."""
    try:
        from robothor.constants import DEFAULT_TENANT
        from robothor.db.connection import get_connection

        if not isinstance(result, dict) or "error" in result:
            return
        external_id = result.get("id")
        if not external_id:
            return
        google_id = str(external_id) if provider == "google" else None
        tenant_id = tenant_id or DEFAULT_TENANT

        summary = result.get("summary")
        status = result.get("status")
        html_link = result.get("htmlLink")
        description = result.get("description")
        location = result.get("location")
        start_at = (result.get("start") or {}).get("dateTime") or (result.get("start") or {}).get(
            "date"
        )
        end_at = (result.get("end") or {}).get("dateTime") or (result.get("end") or {}).get("date")
        attendees = result.get("attendees") or []
        organizer_email = (result.get("organizer") or {}).get("email")

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO calendar_event
                    (tenant_id, provider, external_event_id, google_event_id,
                     title, description, location,
                     start_at, end_at, organizer_email, hangout_link, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, provider, external_event_id)
                DO UPDATE SET title            = EXCLUDED.title,
                              description      = EXCLUDED.description,
                              location         = EXCLUDED.location,
                              start_at         = EXCLUDED.start_at,
                              end_at           = EXCLUDED.end_at,
                              organizer_email  = EXCLUDED.organizer_email,
                              hangout_link     = EXCLUDED.hangout_link,
                              status           = EXCLUDED.status,
                              updated_at       = NOW()
                RETURNING id
                """,
                (
                    tenant_id,
                    provider,
                    str(external_id),
                    google_id,
                    summary,
                    description,
                    location,
                    start_at,
                    end_at,
                    organizer_email,
                    html_link,
                    status,
                ),
            )
            row = cur.fetchone()
            event_id = row[0] if not isinstance(row, dict) else row["id"]

            # Purge previous participants for this event and re-insert (keeps
            # response_status fresh on repeat calls).
            cur.execute("DELETE FROM calendar_event_participant WHERE event_id = %s", (event_id,))

            for att in attendees:
                email = (att.get("email") or "").lower().strip()
                if not email:
                    continue
                pid = _resolve_person_by_email(email)
                is_organizer = bool(att.get("organizer"))
                cur.execute(
                    """
                    INSERT INTO calendar_event_participant
                        (tenant_id, event_id, person_id, role, email,
                         display_name, response_status, organizer)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tenant_id,
                        event_id,
                        pid,
                        "organizer" if is_organizer else "attendee",
                        email,
                        att.get("displayName"),
                        att.get("responseStatus"),
                        is_organizer,
                    ),
                )
                if pid:
                    cur.execute(
                        """
                        INSERT INTO timeline_activity
                            (tenant_id, person_id, occurred_at, activity_type,
                             source_table, source_id, channel, title, snippet)
                        VALUES (%s, %s, %s, 'calendar_event', 'calendar_event', %s,
                                'calendar', %s, %s)
                        ON CONFLICT (tenant_id, source_table, source_id) DO NOTHING
                        """,
                        (
                            tenant_id,
                            pid,
                            start_at,
                            str(event_id),
                            summary,
                            (description or summary or "")[:200]
                            if (description or summary)
                            else None,
                        ),
                    )

            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("gws calendar write-through failed: %s", e)


def _resolve_owner_email() -> str:
    """Operator email from ``.robothor/owner.yaml``, env-var fallback."""
    try:
        from robothor.owner_config import load_owner_config

        cfg = load_owner_config()
        if cfg is not None and cfg.email:
            return cfg.email.lower()
    except Exception:
        logger.debug("owner_config unavailable; using env fallback", exc_info=True)
    return os.environ.get("ROBOTHOR_OWNER_EMAIL", "").strip().lower()


def _send_updates() -> str:
    """Who Google emails about an event this agent touched.

    Delegates to the governed flag
    (``robothor.engine.feature_flags.calendar_send_updates``) rather than
    reading the environment here, so "stop emailing my attendees" is an
    operator control on the dashboard instead of a private edit on a box.
    """
    from robothor.engine.feature_flags import calendar_send_updates

    try:
        return calendar_send_updates()
    except Exception:  # noqa: BLE001 - a flag problem must not lose the invitation
        logger.debug("calendar_send_updates unreadable; sending to all", exc_info=True)
        return "all"


#: The only two values ``calendar`` may take.
_CALENDAR_CHOICES = ("operator", "own")


def _operator_calendar_address() -> str:
    """The operator's address, or ``""`` when it is not usable as a calendar id.

    ``owner_config`` coerces with ``str(data.get("email", ""))``, so a malformed
    ``owner.yaml`` produces a truthy non-address:

        email: null   -> "none"        email: 12345  -> "12345"
        email: no-at  -> "no-at"       email: [a@b]  -> "['a@b']"

    Each of those was handed to Google as a ``calendarId`` while the result
    reported ``kind: "operator"`` — the tool writing somewhere that does not
    exist and saying it went to the operator, which is the precise lie class
    this whole change exists to eliminate. And ``email:`` with nothing after it
    is a shape this very branch produced four times in its own manifests.

    An address with no ``@`` is not an address. Returning ``""`` takes the
    existing, already-tested degradation: ``primary``, ``kind: "own"``, and the
    warning the resolver already emits — honest rather than confidently wrong.
    Full owner-config validation is the proper home for the type checking; this
    is the guard at the point of use.
    """
    email = _resolve_owner_email()
    # A FULL match, not "contains an @": `str(['a@example.com'])` contains one and is
    # a stringified list, not an address.
    if not _EMAIL_RE.fullmatch(email):
        if email:
            logger.warning(
                "the configured operator address is not an email address "
                "(~/.robothor/owner.yaml); treating the operator calendar as unknown"
            )
        return ""
    return email


class _InvalidCalendarError(ValueError):
    """``calendar`` was given something that is not one of the two choices.

    Anything unrecognised used to fall through to the operator branch, so
    ``calendar="primary"`` — the single most likely wrong value a model can
    emit, the word every Google Calendar document uses and this tool's own
    default until the previous commit — meant the EXACT OPPOSITE of what it
    says. An agent meaning "keep this on my own scratch calendar" wrote a real
    event to a human's real calendar and mailed them an invitation.

    An unrecognised value is an error, not a silent write to a person's
    calendar.
    """

    def __init__(self, given: str) -> None:
        super().__init__(given)
        self.given = given

    def as_result(self) -> dict[str, Any]:
        return {
            "error": (
                f"calendar={self.given!r} is not valid. Use calendar='operator' for the "
                "operator's own calendar (the default), or calendar='own' for YOUR "
                "calendar, which the operator never sees. For a third, shared calendar "
                "pass its address as calendar_id — note that 'primary' as a calendar_id "
                "means YOUR account's calendar, not the operator's."
            ),
            "hint": "invalid_params",
        }


def _resolve_calendar(args: dict[str, Any]) -> tuple[str, str]:
    """``(calendar id, kind)`` -- :func:`_resolve_calendar_ref` as a pair."""
    ref = _resolve_calendar_ref(args)
    return ref.calendar_id, ref.kind


def _resolve_calendar_ref(args: dict[str, Any]) -> CalendarRef:
    """Which calendar a calendar tool call targets. Kind is the honest half.

    THE defect of 2026-09-16: ``calendar_id`` defaulted to ``"primary"``, and
    ``primary`` is the calendar of whichever account the ``gws`` CLI is signed
    in as — the ASSISTANT's own Google account, not the operator's. An itinerary
    was planned, inserted, and reported as "on your calendar". It was on the
    bot's. The operator was added as an attendee, which made the event look
    right in the API response, and no invitation was sent, so nothing ever
    reached him.

    So the default is the OPERATOR's calendar, and reaching the assistant's own
    requires saying ``calendar="own"`` out loud. A tool whose default quietly
    does the wrong thing is worse than one that refuses.

    The operator's address comes from ``owner.yaml`` through
    ``robothor.owner_config`` — never a literal, which would be instance data in
    platform code. With no owner configured there is no operator calendar to
    write to, so it degrades to the assistant's own calendar and SAYS ``own``:
    the caller is told which calendar it got, and can say so.

    The provider names the calendars (``resolve``): for Google, "own" is
    ``primary``, the signed-in account's calendar.

    What changed since (2026-10): this is still every calendar tool's default,
    but ``gws_calendar_create`` now goes through
    :func:`_resolve_create_calendar_ref` first, and a MEETING — an event with a
    guest other than the operator — lands on the assistant's own calendar with
    the operator invited. The assistant must own the meeting and its
    notes/transcript; on the operator's calendar the Meet transcript was the
    operator's and the assistant could not read it. Edits and cancels follow
    the organizer through :func:`_resolve_existing_event_ref`. Guest-less events
    (the itinerary above) still default here.
    """
    explicit = str(args.get("calendar_id") or "").strip()
    owner_email = _operator_calendar_address()
    if explicit:
        # The id the caller wrote goes through as written; `primary` is the
        # schema's word for this account's own calendar.
        if explicit.lower() == "primary":
            return CalendarRef(explicit, "own")
        if owner_email and explicit.lower() == owner_email:
            return CalendarRef(explicit, "operator", mailbox=owner_email)
        return CalendarRef(explicit, "other")

    raw = args.get("calendar")
    choice = "operator" if raw is None or raw == "" else str(raw).strip().lower()
    if choice not in _CALENDAR_CHOICES:
        raise _InvalidCalendarError(choice)
    if choice == "own":
        return _calendar().resolve("own")
    if owner_email:
        return _calendar().resolve("operator", address=owner_email)
    logger.warning(
        "calendar=%r requested but no operator identity is configured "
        "(~/.robothor/owner.yaml); falling back to this account's own calendar",
        choice,
    )
    return _calendar().resolve("own")


def _has_guests(args: dict[str, Any], owner_email: str) -> bool:
    """Does the event invite anyone other than the operator?"""
    for entry in args.get("attendees") or []:
        addr = str(entry or "").strip().lower()
        if addr and addr != owner_email:
            return True
    return False


def _resolve_create_calendar_ref(args: dict[str, Any]) -> CalendarRef:
    """Which calendar ``gws_calendar_create`` writes. A meeting is the assistant's.

    :func:`_resolve_calendar_ref` defaults to the operator's calendar, and for
    an itinerary leg, a hold or a personal block that is still right (the
    2026-09-16 fix). For a MEETING it was wrong: the assistant booked a call
    with two outside guests on the operator's calendar, the operator was the
    organizer, and the Google Meet notes and transcript were the operator's —
    the assistant, which booked the call in order to follow it up, could not
    read them. The assistant must own the meeting and its notes/transcript.

    So when neither ``calendar`` nor ``calendar_id`` is given AND the event has
    at least one guest other than the operator, it goes on the assistant's own
    calendar (the assistant organizes) and :func:`_recipients_for` invites the
    operator. Everything else is :func:`_resolve_calendar_ref` unchanged: an
    explicit choice always wins, a guest-less event stays on the operator's
    calendar with nobody invited, and with no operator configured the answer
    was already ``own``. Provider-neutral: the provider resolves "own".
    """
    explicit_id = str(args.get("calendar_id") or "").strip()
    raw = args.get("calendar")
    if explicit_id or not (raw is None or raw == ""):
        return _resolve_calendar_ref(args)
    owner_email = _operator_calendar_address()
    if owner_email and _has_guests(args, owner_email):
        return _calendar().resolve("own")
    return _resolve_calendar_ref(args)


def _resolve_existing_event_ref(args: dict[str, Any], event_id: str) -> CalendarRef:
    """Which calendar an edit or a cancel of ``event_id`` targets.

    The other half of :func:`_resolve_create_calendar_ref`. A meeting the
    assistant organizes lives on the assistant's calendar, and the operator
    holds only an attendee's copy of it — so the operator-calendar default sent
    "add a guest to the meeting you just booked" to a copy the organizer's
    change never reaches (Microsoft 365: a different id, so not found at all).

    So with no explicit ``calendar`` / ``calendar_id``, the assistant's own
    calendar is read first, and used only when the event is there AND the
    assistant is its organizer. Anything else — not found, an invitation the
    assistant merely attends, a read error — falls through to
    :func:`_resolve_calendar_ref` unchanged.
    """
    default = _resolve_calendar_ref(args)
    explicit_id = str(args.get("calendar_id") or "").strip()
    raw = args.get("calendar")
    if explicit_id or not (raw is None or raw == "") or default.kind == "own":
        return default
    try:
        cal = _calendar()
        own = cal.resolve("own")
        with cal.session() as api:
            event = api.get(own, event_id)
    except Exception:  # noqa: BLE001 - the probe is best-effort; the default stands
        logger.debug("own-calendar probe for %s failed", event_id, exc_info=True)
        return default
    if (
        isinstance(event, dict)
        and "error" not in event
        and (event.get("organizer") or {}).get("self") is True
    ):
        return own
    return default


def _recipients_for(args: dict[str, Any], calendar_kind: str) -> list[str]:
    """Every address the insert will invite, in order, deduplicated.

    The operator is auto-added ONLY when the event is going somewhere they
    would not otherwise see it. On their own calendar they are the organiser:
    adding them made them an attendee of their own itinerary, so Google asked
    them to RSVP to it and mailed them once per leg — ten emails for a ten-leg
    trip. That auto-add existed because the default used to be this account's
    `primary` calendar, where being an attendee was the only way the operator
    learned the event existed. The default is now theirs for a guest-less
    event; a meeting with guests defaults back to the assistant's calendar
    (:func:`_resolve_create_calendar_ref`), and this auto-add is what puts the
    operator on it.

    One function, because the do-not-contact screen and the insert have to
    agree about who gets mail. They did not: the screen ran on the caller's
    list and the auto-add happened afterwards, so an operator on the opt-out
    list was refused as an explicit attendee and mailed as an implicit one.
    """
    recipients = [str(e).strip() for e in (args.get("attendees") or []) if e]
    owner_email = _operator_calendar_address()
    if (
        owner_email
        and calendar_kind != "operator"
        and not any(e.lower() == owner_email for e in recipients)
    ):
        recipients.append(owner_email)
    return recipients


def _calendar_block(calendar_id: str, kind: str) -> dict[str, str]:
    """The ``calendar`` field every calendar result carries.

    The assistant reported "it's on your calendar" because the API said the
    insert succeeded, and nothing in the result said whose calendar that was.
    Now it does, in every answer, so a truthful report is the easy one.
    """
    return {"kind": kind, "id": calendar_id}


def _normalize_summary(s: str) -> str:
    """Lowercase, collapse whitespace, strip punctuation for loose title matching."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip().lower()


def _summaries_match(a: str, b: str) -> bool:
    """Do these two titles name the same appointment?

    **Never a bare substring test**, which is what it was. When the
    attendee-less dedup branch was added, that weakness stopped being dormant:
    two genuinely different appointments at the same instant, one title
    containing the other, produced ``status: "deduped"`` and NO event —

        create 'Call'  against existing 'Call with the bank'  -> deduped
        create '1:1'   against existing '1:1 with Bob'        -> deduped
        create 'a'     against existing 'Anything at all'     -> deduped

    That is the original incident's failure class — an event the operator asked
    for does not exist — reached from the other direction.

    **Equality after normalisation, and nothing else.** The first fix replaced
    the bare substring test with a prefix rule gated on a 10-character minimum,
    kept for the case where attendees corroborate. That minimum is lower than
    real calendar titles: "Weekly team" is eleven characters and swallowed
    "Weekly team retro"; "Quarterly planning session" swallowed the same
    meeting "… with Legal". Any two events within a fortnight sharing a
    10-character prefix and one attendee collapsed into one, so a recurring 1:1
    booked a week at a time was silently not created from week two — the
    original failure class again, through the door the first fix left open.

    Normalisation is what the prefix rule was reaching for and is enough on its
    own: it strips punctuation and collapses whitespace, so "Hotel — Lisbon"
    and "hotel lisbon" are the same title while "Weekly team retro" is not
    "Weekly team". What identifies the same occurrence of a series is the
    START, which both branches of ``_find_duplicate_event`` now check.
    """
    na, nb = _normalize_summary(a), _normalize_summary(b)
    return bool(na) and na == nb


def _attendee_set(event_like: Any) -> set[str]:
    """Extract attendee emails (lowercased) from a create-payload list or a gws event dict."""
    out: set[str] = set()
    if isinstance(event_like, list):
        for entry in event_like:
            if isinstance(entry, str):
                out.add(entry.strip().lower())
            elif isinstance(entry, dict) and entry.get("email"):
                out.add(str(entry["email"]).strip().lower())
    elif isinstance(event_like, dict):
        for entry in event_like.get("attendees", []) or []:
            if isinstance(entry, dict) and entry.get("email"):
                out.add(str(entry["email"]).strip().lower())
    return out


def _attendees_overlap(proposed: set[str], existing: set[str], owner_email: str) -> bool:
    """Overlap rule for dedup.

    Ignore the operator's own email on both sides (it's auto-added, not a signal).
    Match if the smaller side has at least half its attendees in the other side,
    OR absolute overlap is at least 2.

    When BOTH sides are empty there is no attendee signal either way, and the
    answer is "yes, as far as attendees are concerned" — the title and the start
    time decide. Returning False there made dedup inert for exactly the events
    that caused the 2026-09-16 incident: a flight, a hotel, a trip leg, none of
    which has attendees. Only ONE side being empty is still a mismatch: an event
    with guests and an event without are not the same event.
    """
    a = {e for e in proposed if e and e != owner_email}
    b = {e for e in existing if e and e != owner_email}
    if not a and not b:
        return True
    if not a or not b:
        return False
    inter = a & b
    if len(inter) >= 2:
        return True
    smaller = min(len(a), len(b))
    return smaller > 0 and (len(inter) / smaller) >= 0.5


def _same_start(proposed: str, event: dict[str, Any]) -> bool:
    """Do these two start at the same moment? Tolerant of format and offset.

    A NAIVE timestamp is read as UTC, which is what the Calendar API does with
    a start carrying no offset and no timeZone, and what
    ``guardrails._days_from_now`` does with the same string. This compared a
    naive side against an aware one by WALL CLOCK, so the two modules
    disagreed about what one string meant: a proposed
    ``2026-10-01T11:00:00+02:00`` against an existing naive ``09:00:00`` — the
    same instant — was not a match, and a duplicate was created.
    """
    from datetime import UTC, datetime

    existing = (event.get("start") or {}).get("dateTime") or (event.get("start") or {}).get(
        "date", ""
    )
    if not existing or not proposed:
        return False
    try:
        a = datetime.fromisoformat(proposed)
        b = datetime.fromisoformat(str(existing))
    except ValueError:
        return str(existing)[:16] == str(proposed)[:16]
    a = a.replace(tzinfo=UTC) if a.tzinfo is None else a
    b = b.replace(tzinfo=UTC) if b.tzinfo is None else b
    return a == b


def _find_duplicate_event(
    summary: str,
    start: str,
    attendees: list[str],
    calendar_id: CalendarRef | str,
    owner_email: str,
    window_days: int = 14,
) -> dict[str, Any] | None:
    """Return an existing event dict if one in the ±window overlaps this proposal, else None.

    Matches on an equal (normalised) summary AND the same start time AND, when
    either side has attendees, an attendee overlap per ``_attendees_overlap``.

    The start check used to be on the attendee-less branch only, so with
    attendees the rule was title-plus-overlap and nothing else: "same title,
    seven days later, same attendee" deduped, and a recurring 1:1 booked weekly
    was not created from week two. Two events are the same event when they are
    at the same moment; a series occurrence is distinguished by exactly the
    field that was not being read.

    Silent on any list failure: dedup is best-effort, and an event the operator
    asked for is worth more than a duplicate they did not.
    """
    from datetime import datetime, timedelta

    try:
        base = datetime.fromisoformat(start)
    except ValueError:
        logger.debug("gws_calendar_create dedup: unparseable start=%s — skipping check", start)
        return None

    time_min = (base - timedelta(days=window_days)).isoformat()
    time_max = (base + timedelta(days=window_days)).isoformat()

    listed = _calendar().list(
        as_calendar_ref(calendar_id),
        {
            "time_min": time_min,
            "time_max": time_max,
            "single_events": True,
            "order_by": "startTime",
            "max_results": 250,
        },
    )
    if not isinstance(listed, dict) or "error" in listed:
        logger.debug("gws_calendar_create dedup: list failed — skipping (result=%s)", listed)
        return None

    proposed_attendees = _attendee_set(attendees)
    for event in listed.get("items", []) or []:
        if not isinstance(event, dict):
            continue
        if event.get("status") == "cancelled":
            continue
        existing_attendees = _attendee_set(event)
        if not _summaries_match(summary, event.get("summary", "") or ""):
            continue
        # On BOTH branches. "Flight to Lisbon" twice in a fortnight is two
        # flights unless they leave at the same moment, and "Weekly 1:1" with
        # the same person next Tuesday is next Tuesday's 1:1.
        if not _same_start(start, event):
            continue
        if not _attendees_overlap(proposed_attendees, existing_attendees, owner_email):
            continue
        return event
    return None


_GWS_BINARY: str | None = None

#: The real Rust binary the npm installer extracts, bypassing the Node.js
#: wrapper. Named here rather than inline so the availability probe below and
#: the resolver below that cannot drift apart about what "installed" means.
_GWS_REAL_BINARY = "/usr/lib/node_modules/@googleworkspace/cli/node_modules/.bin_real/gws"


def gws_available() -> bool:
    """Whether a gws CLI exists on this box at all.

    Deliberately UNCACHED, and deliberately not ``_resolve_gws_binary()``: that
    function's last resort is the bare string ``"gws"``, which it then stores in
    ``_GWS_BINARY`` for the life of the process. Asking it "is gws installed?"
    would therefore answer "yes" on a box with no gws — and poison the cache so
    that every later tool call spawned a command that does not exist.

    Used by the email channel to decide between its two transports, so a wrong
    answer here is a briefing sent from the wrong address or not at all.
    """
    import shutil

    if Path(_GWS_REAL_BINARY).is_file() and os.access(_GWS_REAL_BINARY, os.X_OK):
        return True
    return shutil.which("gws") is not None


def gws_signed_in() -> bool:
    """Whether the gws CLI has a credential to send with. Spawns nothing.

    The sources the CLI reads, as :mod:`robothor.engine.calendar_transport`
    reads them: an access token or a credentials file named in the
    environment, or a stored credential in its config directory. Presence, not
    validity -- a revoked credential is found only by sending -- but an
    installed CLI with none of these fails every send with "No credentials",
    and the stock image installs the CLI whether or not anyone signs it in.
    """
    from robothor.settings import get_settings

    settings = get_settings().channels
    if (settings.google_workspace_token or "").strip():
        return True
    named = (settings.google_workspace_credentials_file or "").strip()
    if named and Path(named).expanduser().is_file():
        return True
    config_dir = (
        Path(settings.google_workspace_config_dir).expanduser()
        if settings.google_workspace_config_dir
        else Path.home() / ".config" / "gws"
    )
    return any((config_dir / name).is_file() for name in ("credentials.enc", "credentials.json"))


def run_gws(args: list[str], timeout: int = 30) -> dict[str, Any]:
    """Run one gws CLI command. The public name for :func:`_run_gws`.

    Same call, same return shape — parsed JSON, ``{"output": …}`` for anything
    that is not JSON, ``{"error": …}`` for a non-zero exit, a timeout or a
    missing binary. It exists so a caller outside this module (the email
    channel) does not have to reach for an underscore-prefixed name, and it
    adds nothing: a second way to run gws would be a second set of timeouts and
    a second way to read a failure.
    """
    return _run_gws(args, timeout)


# ── gws_gmail_search / gws_gmail_get ──────────────────────────────────


def _fetch_message(message_id: str, fmt: str) -> dict[str, Any]:
    """One raw message from the CLI, by id. NEVER raises.

    ``pool.map`` re-raises on iteration, so an exception in one of N metadata
    fetches took the whole search down with it — while the error-DICT path was
    correctly isolated nine survivors out of ten. The isolation lived in the
    caller, one function away from the code that needed it. Today ``_run_gws``'s
    broad except makes this hard to reach; that is what makes it fragile, not
    what makes it safe.
    """
    try:
        result = _mail().get_message(message_id, fmt=fmt)
    except Exception as exc:  # noqa: BLE001 - one bad id must not lose the search
        logger.warning("gws: metadata fetch for %s raised %s", message_id, type(exc).__name__)
        return {
            "error": f"could not fetch this message: {type(exc).__name__}",
            "hint": "the other results in this search are unaffected",
        }
    return result if isinstance(result, dict) else {"error": str(result)[:200]}


def _fits(payload: dict[str, Any]) -> bool:
    """Would this result survive the engine's tool-output cap intact?"""
    import json as _json

    return len(_json.dumps(payload, default=str)) <= MAX_TOOL_OUTPUT_CHARS


def _gmail_search(args: dict[str, Any]) -> dict[str, Any]:
    """Search the mailbox and DESCRIBE what was found.

    The old version returned the Gmail API's ``{"messages": [{"id", "threadId"}]}``
    and nothing else, so every search had to be followed by a `gws_gmail_get`
    per id just to learn who a message was from. Production shows the loop it
    produced: five overlapping searches inside one minute, none of which told
    the agent anything it could answer with.

    One metadata call per id, a few at a time, is the cost of that. It is paid
    once per search instead of once per id per turn.
    """
    import contextvars

    query = str(args.get("query", ""))
    try:
        requested = int(args.get("max_results", 10))
    except (TypeError, ValueError):
        requested = 10
    max_results = max(1, min(requested, GMAIL_SEARCH_MAX_RESULTS))

    mail = _mail()
    listed = mail.search(parse_query(query), max_results=max_results)
    if not isinstance(listed, dict):
        return {"error": "gws returned an unexpected shape for a message list"}
    if "error" in listed:
        return listed

    stubs = [m for m in (listed.get("messages") or []) if isinstance(m, dict)][:max_results]
    if not stubs:
        return {"query": query, "count": 0, "messages": [], "truncated": False}

    ids = [str(m.get("id", "")) for m in stubs]
    # Pool threads start with an empty context; each fetch gets a copy of this
    # one, so a provider that needs the engine loop (bridge.py) still finds it.
    parent = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=GMAIL_METADATA_CONCURRENCY) as pool:
        raw = list(pool.map(lambda i: parent.copy().run(_fetch_message, i, "metadata"), ids))

    described: list[dict[str, Any]] = []
    for stub, message in zip(stubs, raw, strict=False):
        if "error" in message:
            described.append(
                {
                    "id": str(stub.get("id", "")),
                    "thread_id": str(stub.get("threadId", "")),
                    "error": str(message.get("error", ""))[:200],
                    "hint": str(message.get("hint", "")),
                }
            )
            continue
        envelope = mail.shape_envelope(message, max_header_chars=GMAIL_SEARCH_HEADER_MAX_CHARS)
        # The ids we asked with are authoritative: a metadata response that
        # omits them still describes the message we listed.
        if not envelope["id"]:
            envelope["id"] = str(stub.get("id", ""))
        if not envelope["thread_id"]:
            envelope["thread_id"] = str(stub.get("threadId", ""))
        described.append(envelope)

    return _fit_search_results(query, described)


#: Envelope fields a search result can do without when the answer will not fit.
#: `to` and `cc` are the largest and the least load-bearing: an agent deciding
#: which message to open reads the sender, the subject and the snippet. They are
#: shed from the biggest entry first, and `gws_gmail_get` still has them.
_SEARCH_OPTIONAL_FIELDS = ("to", "cc")


def _fit_search_results(query: str, described: list[dict[str, Any]]) -> dict[str, Any]:
    """Make N described messages fit the tool-output cap, losing as little as possible.

    The first version popped from the end with no floor:
    ``while described and not _fits(out): described.pop()``. The pop was
    positional, so one oversized entry starved every other — four matches, one
    of them addressed to a 200-person list, produced ``count: 0`` in a
    166-character result against a 4,000-character cap. The tool reported no
    results for a query that matched four messages, and the agent's next move is
    the search-loop this whole change exists to eliminate.

    Three rules, in order of how much they cost the reader:

    1. **Shed optional fields from the largest entry first.** A recipient list
       is the usual offender and the least useful field in a search result.
    2. **Then drop whole entries, largest first** — the offender, not the tail.
    3. **Never return zero.** One described message beats none: it is what the
       agent asked for, and a truncated answer it can act on is worth more than
       an empty one it cannot. The last survivor is shed to its bare identity
       if that is what fitting takes.
    """
    total = len(described)
    kept = list(described)

    def envelope(messages: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "query": query,
            "count": len(messages),
            "messages": messages,
            "truncated": len(messages) < total,
        }
        if out["truncated"]:
            out["results_truncated"] = total - len(messages)
            out["note"] = (
                f"{total - len(messages)} of {total} match(es) omitted to fit the "
                "tool-output limit; narrow the query or lower max_results."
            )
        return out

    def largest(messages: list[dict[str, Any]]) -> int:
        import json as _json

        return max(
            range(len(messages)),
            key=lambda i: len(_json.dumps(messages[i], default=str)),
        )

    # 1. Shed optional fields, biggest entry first, until they are all gone.
    while not _fits(envelope(kept)):
        index = largest(kept)
        shed = [f for f in _SEARCH_OPTIONAL_FIELDS if kept[index].get(f)]
        if not shed:
            break
        trimmed = dict(kept[index])
        for field in shed:
            trimmed.pop(field, None)
        trimmed["fields_omitted"] = list(shed)
        kept[index] = trimmed

    # 2. Then drop whole entries, biggest first, never below one.
    while len(kept) > 1 and not _fits(envelope(kept)):
        kept.pop(largest(kept))

    # 3. A single entry that still does not fit keeps its identity and its
    #    subject; everything else goes. An id the agent can pass to
    #    gws_gmail_get is the minimum useful answer.
    if kept and not _fits(envelope(kept)):
        bare = {k: kept[0].get(k, "") for k in ("id", "thread_id", "from", "date")}
        bare["subject"] = str(kept[0].get("subject", ""))[:GMAIL_SEARCH_HEADER_MAX_CHARS]
        bare["fields_omitted"] = sorted(set(kept[0]) - set(bare))
        kept = [bare]

    return envelope(kept)


def _fit_thread(thread_id: str, shaped: list[dict[str, Any]]) -> dict[str, Any]:
    """Make a whole thread fit the cap, and say what it cost.

    The per-message fitting never reached this path: `_fit_one_message` ran only
    on the `message_id` branch, and the `while len(shaped) > 1` guard meant a
    ONE-message thread could not shrink at all. So the same message read two
    ways gave opposite answers —

        one-message thread, 200-recipient To:  json_len=4236  truncated: false
        the same message via message_id:       json_len= 779

    — 3x the cap at worst, while claiming nothing was lost. Three steps, in the
    order that costs the reader least:

    1. shrink each message's own envelope (attachments, recipients, snippet),
       which is what the `message_id` path already did;
    2. drop the OLDEST bodies, keeping their headers, so the conversation still
       reads end to end and only the newest messages carry their text;
    3. only then drop whole messages, oldest first — the newest is the one that
       was asked about.

    The note is added BEFORE the final fit check, because measuring the envelope
    without it overshot by the length of the note on every truncated thread.
    """
    total = len(shaped)
    kept = [_fit_one_message(m) for m in shaped]

    def envelope(messages: list[dict[str, Any]], bodies_dropped: int) -> dict[str, Any]:
        out: dict[str, Any] = {
            "thread_id": thread_id,
            "count": len(messages),
            "messages": messages,
            "messages_in_thread": total,
            "truncated": len(messages) < total or bool(bodies_dropped),
        }
        if out["truncated"]:
            lost = []
            if len(messages) < total:
                lost.append(f"the {total - len(messages)} oldest of {total} message(s)")
            if bodies_dropped:
                lost.append(f"the body of the {bodies_dropped} oldest kept message(s)")
            out["bodies_omitted"] = bodies_dropped
            out["note"] = (
                " and ".join(lost)
                + " were omitted to fit the tool-output limit; fetch them by id with "
                "gws_gmail_get."
            )
        return out

    bodies_dropped = 0
    # 2. Shed bodies oldest-first, keeping the headers so the thread still reads.
    for index in range(len(kept)):
        if _fits(envelope(kept, bodies_dropped)):
            break
        if len(kept) - index <= 1:
            break  # never strip the newest message's body here
        if not kept[index].get("body_text"):
            continue
        stripped = dict(kept[index])
        stripped["body_text"] = ""
        stripped["body_truncated"] = True
        stripped["body_omitted"] = True
        kept[index] = stripped
        bodies_dropped += 1

    # 3. Then whole messages, oldest first, never below one.
    while len(kept) > 1 and not _fits(envelope(kept, bodies_dropped)):
        dropped = kept.pop(0)
        if dropped.get("body_omitted"):
            bodies_dropped -= 1

    # A single remaining message that still does not fit gets the same
    # last-resort shedding the search path uses.
    if len(kept) == 1 and not _fits(envelope(kept, bodies_dropped)):
        only = dict(kept[0])
        body = str(only.get("body_text", ""))
        while body and len(body) > 100 and not _fits(envelope([only], bodies_dropped)):
            body = body[: len(body) // 2]
            only["body_text"] = body
            only["body_truncated"] = True
        kept = [only]

    return envelope(kept, bodies_dropped)


def _gmail_get(args: dict[str, Any]) -> dict[str, Any]:
    """Read one message, or a whole thread, as text.

    ``format`` stays for compatibility with instructions already written
    against it: ``metadata`` and ``minimal`` return the envelope only, and the
    default ``full`` decodes the body.
    """
    message_id = str(args.get("message_id", "") or "")
    thread_id = str(args.get("thread_id", "") or "")
    fmt = str(args.get("format", "full") or "full").strip().lower()
    if fmt not in ("full", "metadata", "minimal"):
        return {
            "error": (
                f"format={fmt!r} is not valid. Use 'full' (the default, with the decoded "
                "body), or 'metadata'/'minimal' for headers and snippet only."
            ),
            "hint": "invalid_params",
        }
    with_body = fmt == "full"
    try:
        max_chars = int(args.get("max_chars", GMAIL_BODY_MAX_CHARS))
    except (TypeError, ValueError):
        max_chars = GMAIL_BODY_MAX_CHARS
    # Clamped to what can actually survive: an unclamped 10_000_000 re-decoded
    # a 3 MB base64 payload once per halving of the fit loop.
    max_chars = max(0, min(max_chars, GMAIL_BODY_MAX_CHARS))

    if not message_id and not thread_id:
        return {
            "error": "Either message_id or thread_id is required",
            "hint": "invalid_params: get the id from gws_gmail_search",
        }

    mail = _mail()
    if thread_id:
        raw = mail.get_thread(thread_id, fmt="full" if with_body else "metadata")
        if not isinstance(raw, dict):
            return {"error": "gws returned an unexpected shape for a thread"}
        if "error" in raw:
            return raw
        messages = [m for m in (raw.get("messages") or []) if isinstance(m, dict)]
        # Every message in the thread shares one budget: a thread of ten must
        # not be ten full bodies, nine of which the cap would eat.
        per_message = (
            max(GMAIL_THREAD_MIN_BODY_CHARS, max_chars // max(1, len(messages))) if with_body else 0
        )
        shaped = [
            mail.shape_message(m, max_chars=per_message) if with_body else mail.shape_envelope(m)
            for m in messages
        ]
        return _fit_thread(thread_id or str(raw.get("id", "")), shaped)

    raw = mail.get_message(message_id, fmt="full" if with_body else "metadata")
    if not isinstance(raw, dict):
        return {"error": "gws returned an unexpected shape for a message"}
    if "error" in raw:
        return raw
    if not with_body:
        # Through the SAME fitting as every other shape. This returned
        # `_shape_envelope(raw)` raw — no header bound, no cap — so one message
        # came back bounded through `format=full` and 6,975 characters through
        # `format=metadata`, which the model chooses from a schema enum. It is
        # the "same message, two entry points, opposite answers" defect the
        # thread path was fixed for, in a third entry point.
        return _fit_one_message(mail.shape_envelope(raw))
    message = mail.shape_message(raw, max_chars=max_chars)
    # A single pathological body (a 3 MB newsletter) can still overflow once
    # the envelope is counted; tighten until it fits rather than hand the
    # engine something it will cut in the middle of a word.
    budget = max_chars
    while budget > GMAIL_THREAD_MIN_BODY_CHARS and not _fits(message):
        budget //= 2
        message = mail.shape_message(raw, max_chars=budget)
    return _fit_one_message(message)


#: Attachments listed in full before the list is summarised. Sixty attachments
#: is 7 KB of filenames on its own — the body shrink loop cannot help, because
#: it only ever shrank the body.
_GMAIL_MAX_LISTED_ATTACHMENTS = 10

#: Labels listed in full before the list is summarised. Gmail's own system
#: labels are short and few; a mailbox with a hundred long USER label ids is
#: rare and not impossible, and 120 of them is 6,889 characters on their own.
#: Eight keeps every system label a message realistically carries.
_GMAIL_MAX_LISTED_LABELS = 8


def _fit_one_message(message: dict[str, Any]) -> dict[str, Any]:
    """Shrink the ENVELOPE when the body alone was not the problem.

    ``_gmail_get`` halved the body and gave up at 300 characters regardless of
    whether the result fitted, because ``to``, ``subject``, ``snippet``,
    ``labels`` and the whole ``attachments`` list were never counted. Measured:
    60 attachments produced a 7,373-character result with
    ``body_truncated: false``; add a 120-recipient ``To`` and a 400-character
    subject and it reached 10,237 against a 4,000 cap.

    Shed in order of what it costs the reader: the attachment list first (it is
    the biggest and the least often needed), then the label list, then the
    recipient headers, then the snippet — which is redundant beside a body —
    and only then the body.

    Everything shed is REPORTED. A result that quietly loses a 6,798-character
    ``To`` and comes back saying ``truncated: false`` is the contradiction the
    thread path was fixed to remove, and the single-message path had it too:
    only a trailing ``…`` recorded the loss.
    """
    if _fits(message):
        return message

    out = dict(message)
    shed: list[str] = []

    def done() -> dict[str, Any]:
        """Stamp what this cost before handing the result back."""
        if shed:
            out["truncated"] = True
            out["fields_omitted"] = list(shed)
        return out

    attachments = out.get("attachments") or []
    if len(attachments) > _GMAIL_MAX_LISTED_ATTACHMENTS:
        out["attachments"] = attachments[:_GMAIL_MAX_LISTED_ATTACHMENTS]
        out["attachments_omitted"] = len(attachments) - _GMAIL_MAX_LISTED_ATTACHMENTS
        shed.append("attachments")
        if _fits(done()):
            return done()

    # `labels` was the one field this never touched, which contradicted the
    # docstring above it — and no test gave a message more than one label, so a
    # commit could claim this was here while it was not.
    labels = out.get("labels") or []
    if len(labels) > _GMAIL_MAX_LISTED_LABELS:
        out["labels"] = labels[:_GMAIL_MAX_LISTED_LABELS]
        out["labels_omitted"] = len(labels) - _GMAIL_MAX_LISTED_LABELS
        shed.append("labels")
        if _fits(done()):
            return done()

    for field in ("to", "cc"):
        if out.get(field):
            out[field] = str(out[field])[:GMAIL_SEARCH_HEADER_MAX_CHARS] + "…"
            shed.append(field)
            if _fits(done()):
                return done()

    if out.get("snippet"):
        # The snippet is Gmail's preview of the body, and the body is right
        # there. It is the one field that costs nothing to lose.
        out.pop("snippet")
        shed.append("snippet")
        if _fits(done()):
            return done()

    if out.get("subject"):
        out["subject"] = str(out["subject"])[:GMAIL_SEARCH_HEADER_MAX_CHARS] + "…"
        shed.append("subject")
        if _fits(done()):
            return done()

    # Everything above failed, so the body is what is left to cut.
    body = str(out.get("body_text", ""))
    while body and len(body) > 100 and not _fits(done()):
        body = body[: len(body) // 2]
        out["body_text"] = body
        out["body_truncated"] = True
    return done()


def _resolve_gws_binary() -> str:
    """Resolve the actual gws binary, bypassing the Node.js wrapper.

    The ``gws`` symlink (``/usr/bin/gws -> run-gws.js``) launches a Node.js
    shim that calls ``process.cwd()`` before invoking the real Rust binary.
    When the engine daemon has a deleted CWD, this crashes with
    ``ENOENT: no such file or directory, uv_cwd``.

    Resolving to the Rust binary directly avoids the Node.js layer entirely.
    """
    global _GWS_BINARY
    if _GWS_BINARY is not None:
        return _GWS_BINARY

    # Primary: the real Rust binary extracted by the npm installer
    real_bin = _GWS_REAL_BINARY
    if Path(real_bin).is_file() and os.access(real_bin, os.X_OK):
        _GWS_BINARY = real_bin
        logger.debug("gws: using direct binary at %s", real_bin)
        return _GWS_BINARY

    # Fallback: resolve via shutil (follows symlinks)
    import shutil

    resolved = shutil.which("gws")
    if resolved:
        real_resolved = os.path.realpath(resolved)
        _GWS_BINARY = real_resolved
        logger.debug("gws: resolved via which -> %s", real_resolved)
        return _GWS_BINARY

    # Last resort: use "gws" and hope for the best
    _GWS_BINARY = "gws"
    return _GWS_BINARY


#: The exit-code/text patterns that say WHY a gws call failed, in the order
#: they are tried. `gws` writes nothing to stderr for several failure classes,
#: so the only thing the agent was told was "gws exited with code 1" — three
#: times in one week, once because an agent had copied the placeholder thread
#: id out of a benchmark prompt and put it in a real Gmail call. A reason it
#: can act on is the difference between retrying with a real id and retrying
#: with the same fake one.
_GWS_ERROR_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("404", "not found", "notfound", "does not exist"),
        "not_found: the id does not exist in this mailbox",
    ),
    # Rate limiting BEFORE auth: Google returns 403 for `userRateLimitExceeded`,
    # and classifying a throttle as `auth` sent the agent to `gws auth status`
    # for a problem that fixes itself in a minute. "token" and "permission"
    # are gone as needles too — they matched unrelated failures.
    (
        (
            "429",
            "rate limit",
            "ratelimit",
            "quota",
            "userratelimitexceeded",
            "too many requests",
        ),
        "rate_limited: Google is throttling this account",
    ),
    (
        (
            "401",
            "403",
            "unauthorized",
            "unauthenticated",
            "invalid_grant",
            "invalid credentials",
            "sign in",
            "signed in",
            "login",
            "insufficient permission",
        ),
        "auth: gws is not signed in",
    ),
    (
        ("400", "invalid", "malformed", "bad request", "unrecognized", "required"),
        "invalid_params",
    ),
)

#: What to say when nothing matched. Never a bare exit code — and never "it
#: said nothing" when it said something, which contradicted the `error` beside
#: it in the same dict.
_GWS_UNCLASSIFIED_HINT = (
    "unclassified: gws failed for a reason this handler does not recognise. "
    "The arguments may be malformed, or the CLI may not be signed in — check "
    "`gws auth status` on the host."
)
_GWS_SILENT_HINT = (
    "unclassified: gws failed and printed nothing at all. The arguments may be "
    "malformed, or the CLI may not be signed in — check `gws auth status`."
)


#: gws tags some failures with their class (`error[auth]: ...`). The tag is the
#: CLI's own verdict, so it wins over the words that follow it: a missing
#: credentials FILE "does not exist", which the needles above read as a
#: missing message id.
_GWS_TAGGED_HINTS = {"error[auth]": "auth: gws is not signed in"}


def _classify_gws_failure(returncode: int, stdout: str, stderr: str) -> str:
    """A reason for a failed gws call, from whatever text it produced."""
    haystack = f"{stderr}\n{stdout}".lower()
    for tag, hint in _GWS_TAGGED_HINTS.items():
        if tag in haystack:
            return hint
    for needles, hint in _GWS_ERROR_HINTS:
        if any(needle in haystack for needle in needles):
            return hint
    return _GWS_UNCLASSIFIED_HINT if haystack.strip() else _GWS_SILENT_HINT


def _run_gws(args: list[str], timeout: int = 30) -> dict[str, Any]:
    """Run a gws CLI command, return parsed JSON or ``{"error", "hint"}``."""
    import json as _json

    try:
        # Ensure the process CWD is valid — the engine daemon may have a
        # deleted temp dir as CWD which breaks subprocess spawning on some
        # systems (libc getcwd failure in posix_spawn).
        work_dir = str(Path.home())
        try:
            Path.cwd()
        except OSError:
            os.chdir(work_dir)

        proc = subprocess.run(
            [_resolve_gws_binary()] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=work_dir,
        )
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            stdout = (proc.stdout or "").strip()
            hint = _classify_gws_failure(proc.returncode, stdout, stderr)
            # stdout counts as diagnostics: a failure whose only message went
            # there was discarded, and the agent got the generic hint while the
            # real reason sat unread.
            return {
                "error": (stderr or stdout)[:1000] or hint,
                "hint": hint,
            }
        try:
            result: dict[str, Any] = _json.loads(proc.stdout)
            return result
        except _json.JSONDecodeError:
            # Zero exit, unparseable stdout — a banner, an upgrade notice, a
            # progress line. This used to return {"output": …} with NO error
            # key, and every Gmail call site tests only `"error" in raw`: the
            # message became "that email is blank" and the search became "your
            # query matched nothing". A fabricated negative, from the tool
            # whose stated purpose is to stop lying about mail.
            return {
                "error": "gws returned output that is not JSON",
                "hint": "unparseable: the CLI printed something unexpected — check its version",
                "output": proc.stdout[:MAX_TOOL_OUTPUT_CHARS],
            }
    except subprocess.TimeoutExpired:
        return {
            "error": f"gws command timed out after {timeout}s",
            "hint": "timeout: Google or the CLI did not answer; retry once, then report it",
        }
    except FileNotFoundError:
        return {
            "error": "gws CLI not found — install with: npm install -g @googleworkspace/cli",
            "hint": "not_installed: this host has no gws binary",
        }
    except Exception as e:
        return {"error": f"gws failed: {e}", "hint": _GWS_UNCLASSIFIED_HINT}


# ── do-not-contact guard ─────────────────────────────────────────────────────

#: How long the one retry waits. Long enough for a connection pool to hand
#: back a live socket or a restarting Postgres to accept again; short enough
#: that it is invisible next to the CLI call this guard sits in front of.
_DNC_RETRY_DELAY_SECONDS = 0.5


def _dnc_mode() -> str:
    """``enforce`` (default) or ``observe`` for this send.

    Delegates to the governed flag ``ROBOTHOR_DNC_MODE``
    (``robothor.engine.feature_flags.do_not_contact_mode``) rather than reading
    ``os.environ`` here. Fail-closed is the right default for a compliance
    flag, but a default with no lever is one nobody can respond to: when the
    guard is wrong at 3am the only move left is editing code, and what actually
    happens is that someone comments out the call. ``observe`` keeps the check
    running and still files its evidence while the mail flows.

    Going through the flag store rather than the environment is what makes that
    lever an operator control instead of a private edit: DB-store-first
    resolution puts it in ``/api/controls``, on the dashboard, and in the flag
    audit log. Read per call — the store caches the DB answer briefly and reads
    the env live — so a flip needs no deploy. Anything unrecognised enforces.
    """
    from robothor.engine.feature_flags import do_not_contact_mode

    return do_not_contact_mode()


def _dnc_lookup(addresses: list[str], tenant_id: str) -> set[str]:
    """Read the opt-out list, with ONE retry on a connection-level failure.

    A dropped socket or a restarting Postgres is the common transient here and
    is over in well under a second; refusing on the first blip turns routine
    database churn into a mail outage, which is how an operator learns to
    distrust a guard and switch it off. One attempt more, then the answer
    stands — a retry loop inside a send path is how a transient fault becomes
    a hung run. ``OperationalError`` only: a ``ProgrammingError`` means the
    query is wrong, and asking again gets the same answer.
    """
    from psycopg2 import OperationalError

    from robothor.crm.dal import do_not_contact_emails

    try:
        return do_not_contact_emails(addresses, tenant_id=tenant_id)
    except OperationalError as exc:
        logger.warning(
            "do_not_contact lookup hit a connection error (%s) — one retry in %ss",
            exc,
            _DNC_RETRY_DELAY_SECONDS,
        )
        time.sleep(_DNC_RETRY_DELAY_SECONDS)
        return do_not_contact_emails(addresses, tenant_id=tenant_id)


def _dnc_outcome(
    tool_name: str,
    reason: str,
    message: str,
    run_id: str,
    *,
    record: bool = True,
) -> dict[str, Any] | None:
    """Turn a would-be refusal into the mode's answer: refuse, or note and pass.

    ``record`` is False on the one path where the guardrail write cannot work —
    a lookup that failed goes to the same database this write would.
    """
    if _dnc_mode() == "observe":
        logger.warning(
            "do_not_contact OBSERVE: %s would have been refused (%s) — sending anyway "
            "because ROBOTHOR_DNC_MODE=observe.",
            tool_name,
            reason,
        )
        if record:
            _log_dnc_block(tool_name, reason, run_id, action="observed", mode="observe")
        return None

    if record:
        _log_dnc_block(tool_name, reason, run_id)
    return {"error": message, "guard": "do_not_contact"}


def _dnc_refusal(
    tool_name: str,
    *recipient_fields: str,
    run_id: str = "",
    tenant_id: str | None = None,
) -> dict[str, Any] | None:
    """Refuse an outbound email addressed to anyone flagged ``do_not_contact``.

    Returns ``None`` when the send may proceed, or the tool error to return
    instead of sending. ``recipient_fields`` are raw header-ish strings — a To
    line, a Cc line, a joined reply-all list — and every address in them is
    checked, because an opt-out honoured only on the primary To would leave
    reply-all as an open door.

    Decisions worth stating plainly, since each is the kind that quietly turns
    a control into decoration:

    * A recipient the CRM has never heard of is ALLOWED. This is an opt-out
      list, not an allow-list.
    * A call with no tenant REFUSES. The list is per-tenant; reading some
      other tenant's list would answer a question nobody asked.
    * A lookup that RAISES refuses the send, after one bounded retry
      (``_dnc_lookup``). "We could not read the opt-out list" is not "nobody
      opted out", and the engine writes its own run rows to this same
      database — if it is unreachable the run is already failing.
    * ``ROBOTHOR_DNC_MODE=observe`` (``_dnc_mode``) turns every one of those
      refusals into a logged, recorded note and lets the mail go. That is the
      lever; it exists so nobody has to reach for the one below it, which is
      commenting out this call.

    The refusal is written to ``agent_guardrail_events`` so the control has
    evidence independent of this function's own log line. That write needs a
    real run (``run_id`` is NOT NULL and references ``agent_runs``), so a call
    made outside a run still refuses — it just has nowhere to file the note.
    """
    from psycopg2.errors import UndefinedColumn, UndefinedTable

    addresses = sorted(
        {a.lower() for field in recipient_fields for a in _EMAIL_RE.findall(field or "")}
    )
    if not addresses:
        return None

    # The opt-out list is per-tenant. Falling back to DEFAULT_TENANT here would
    # answer a question nobody asked — it can clear a recipient who is flagged
    # in the tenant this send actually belongs to, while reporting itself as
    # having checked. A guard may not guess whose list it is reading.
    tenant = (tenant_id or "").strip()
    if not tenant:
        logger.error(
            "do_not_contact refused %s: no tenant on the call, so there is no opt-out "
            "list to read. The caller must pass tenant_id (ToolContext.tenant_id).",
            tool_name,
        )
        return _dnc_outcome(
            tool_name,
            "no tenant on the call — opt-out list could not be scoped",
            f"{tool_name} refused: this call carries no tenant, so the do-not-contact "
            "list could not be scoped and it is unknown whether a recipient has opted "
            "out. Not sending. This is a wiring fault, not something to work around — "
            "report it to the operator.",
            run_id,
        )

    from robothor.db.connection import tenant_scope

    try:
        # Bind both connection checkouts, including the existing retry, to
        # the same tool actor used for the recipient query.
        with tenant_scope(tenant):
            blocked = _dnc_lookup(addresses, tenant)
    except (UndefinedColumn, UndefinedTable) as exc:
        # Deploy beat `robothor migrate`. Pre-113 nobody can have been flagged,
        # so there is no opt-out to honour and refusing would only manufacture
        # an outage. ERROR, not debug: the window is meant to be minutes.
        #
        # Scoped to THIS column by name, not to the exception class. The same
        # SQL also names crm_people.deleted_at/tenant_id/additional_emails and
        # the whole contact_identifiers table; a carve-out keyed on the type
        # would turn any of those going missing — a botched migration, a
        # partial restore, a rename — into a silent allow, which is the exact
        # failure this guard exists to prevent. Anything else is an unreadable
        # list, and an unreadable list refuses.
        if "do_not_contact" not in str(exc):
            return _dnc_lookup_failed(tool_name, exc, run_id)
        logger.error(
            "do_not_contact check skipped for %s — schema predates migration 113 (%s). "
            "Run `robothor migrate` on this instance.",
            tool_name,
            exc,
        )
        return None
    except Exception as exc:
        return _dnc_lookup_failed(tool_name, exc, run_id)

    if not blocked:
        return None

    listed = ", ".join(sorted(blocked))
    return _dnc_outcome(
        tool_name,
        f"recipients flagged do_not_contact: {listed}",
        f"{tool_name} refused: {listed} has opted out of contact "
        "(crm_people.do_not_contact). Do not send to this address, and do not "
        "work around it by using another channel or another address for the same "
        "person. Remove them from the recipients and try again if the message is "
        "for someone else.",
        run_id,
    )


def _dnc_lookup_failed(tool_name: str, exc: BaseException, run_id: str) -> dict[str, Any] | None:
    """Refuse a send whose opt-out lookup could not be read.

    Deliberately does NOT file a guardrail event. That write goes to the same
    database the lookup just failed on, over its own connection, so it raises
    too — buying nothing but a second traceback stacked on the real one. The
    ERROR line below is the evidence for this branch; ``agent_guardrail_events``
    records blocks, which is a claim about a person, and there is no person
    here — only a list we could not read.
    """
    logger.error("do_not_contact lookup failed for %s: %s", tool_name, exc)
    return _dnc_outcome(
        tool_name,
        f"opt-out list could not be checked: {exc}",
        f"{tool_name} refused: the do-not-contact list could not be read, so it is "
        "unknown whether a recipient has opted out. Not sending. Retry once the CRM "
        "database is reachable, or tell the operator plainly that it did not go out.",
        run_id,
        record=False,
    )


def _log_dnc_block(
    tool_name: str,
    reason: str,
    run_id: str,
    *,
    action: str = "blocked",
    mode: str = "enforce",
) -> None:
    """File the refusal in ``agent_guardrail_events``; never raise."""
    if not run_id:
        return
    try:
        from robothor.engine.tracking import log_guardrail_event

        log_guardrail_event(
            run_id,
            "do_not_contact",
            action,
            tool_name=tool_name,
            reason=reason,
            mode=mode,
        )
    except Exception as exc:  # noqa: BLE001 — evidence must never break a run
        logger.error("could not record do_not_contact guardrail event: %s", exc)


# ── gws_calendar_* ────────────────────────────────────────────────────
#
# Split out of `_handle_gws_tool`, which was a 473-line if/elif chain. These
# three share one question — WHOSE calendar — and for a year the answer they
# gave was "the assistant's own", silently. See `_resolve_calendar`.


def _calendar_list(args: dict[str, Any]) -> dict[str, Any]:
    """Read a calendar. Says whose in the result — see `_resolve_calendar`."""
    time_min = args.get("time_min", "")
    if not time_min:
        return {"error": "time_min is required"}
    try:
        ref = _resolve_calendar_ref(args)
    except _InvalidCalendarError as bad:
        return bad.as_result()
    try:
        max_results = int(args.get("max_results") or 20)
    except (TypeError, ValueError):
        # A model emitting "max_results": null or "20" is ordinary, and raising
        # TypeError at it loses the whole call over a coercible argument.
        max_results = 20
    query: EventQuery = {
        "time_min": time_min,
        "single_events": True,
        "order_by": "startTime",
        "max_results": max(1, min(max_results, 250)),
    }
    time_max = args.get("time_max")
    if time_max:
        query["time_max"] = time_max
    listed = _calendar().list(ref, query)
    if isinstance(listed, dict) and "error" not in listed:
        # "Nothing on your calendar today" is a different sentence from
        # "nothing on MY calendar today", and the agent could not tell them
        # apart. Now every read says which one it read.
        listed["calendar"] = _calendar_block(ref.calendar_id, ref.kind)
    return listed


def _calendar_create(
    args: dict[str, Any], *, run_id: str = "", tenant_id: str | None = None
) -> dict[str, Any]:
    """Put an event on a calendar and tell the attendees.

    Passes ``sendUpdates``, and picks the calendar with
    :func:`_resolve_create_calendar_ref`: a guest-less event (an itinerary leg)
    goes on the OPERATOR's calendar — its absence let an itinerary be created on
    the assistant's own calendar with nobody told (2026-09-16) — while a meeting
    with guests is organized by the ASSISTANT, operator invited, so the
    assistant owns the meeting and its notes/transcript (changed after a booked
    call's transcript turned out to be the operator's and unreadable).
    """
    summary = args.get("summary", "")
    start = args.get("start", "")
    end = args.get("end", "")
    if not summary or not start or not end:
        return {"error": "summary, start, and end are required"}

    # Which calendar comes first, because who gets invited depends on it: the
    # operator is auto-added only for a calendar that is not theirs. Nothing
    # has reached the CLI at this point, so a bad `calendar` still refuses
    # before any read or write.
    try:
        ref = _resolve_create_calendar_ref(args)
    except _InvalidCalendarError as bad:
        return bad.as_result()
    calendar_id, calendar_kind = ref.calendar_id, ref.kind
    owner_email = _operator_calendar_address()

    # Google emails every attendee on insert and on every edit, so this is
    # outbound mail with a different sender. Checked before even the dedup
    # read, so nothing goes out for a blocked invitation.
    #
    # EVERY address that will receive an invitation, not just the caller's
    # list. The operator used to be auto-added AFTER this screen, which left a
    # live opt-out bypass: the same address refused through one door and mailed
    # through the other with `sendUpdates: "all"` on the wire.
    # `_recipients_for` is what the insert will actually send, computed once
    # and used for both.
    attendee_emails = _recipients_for(args, calendar_kind)
    refusal = _dnc_refusal(
        "gws_calendar_create", *attendee_emails, run_id=run_id, tenant_id=tenant_id
    )
    if refusal is not None:
        return refusal

    if not args.get("force"):
        # Against the SAME calendar the insert will use. A duplicate check
        # pointed at the assistant's calendar while the event goes to the
        # operator's finds nothing and then creates the duplicate.
        dup = _find_duplicate_event(
            summary=summary,
            start=start,
            attendees=attendee_emails,
            calendar_id=ref,
            owner_email=owner_email,
        )
        if dup is not None:
            existing_start = (dup.get("start") or {}).get("dateTime") or (
                dup.get("start") or {}
            ).get("date", "")
            logger.warning(
                "gws_calendar_create deduped against existing event %s "
                "(summary=%r start=%s) — use force=true to override",
                dup.get("id"),
                dup.get("summary"),
                existing_start,
            )
            # Which rule fired, stripping the operator from both sides the
            # way `_attendees_overlap` does. It is auto-added, not a guest —
            # so on an attendee-less event created with `calendar="own"` the
            # raw list is non-empty and this used to read "an overlapping guest
            # list" for an event nobody was invited to. Round-2 Minor 2 fixed
            # that sentence once for the explicit case; this is the same untruth
            # reached through the auto-add.
            owner = _operator_calendar_address()
            proposed_guests = {e.lower() for e in attendee_emails if e.lower() != owner}
            existing_guests = {e for e in _attendee_set(dup) if e != owner}
            matched_on = (
                "the same title and start time"
                if not proposed_guests and not existing_guests
                else "the same title and start time, and an overlapping guest list"
            )
            return {
                "status": "deduped",
                "calendar": _calendar_block(calendar_id, calendar_kind),
                "existing_event_id": dup.get("id"),
                "summary": dup.get("summary"),
                "start": existing_start,
                "htmlLink": dup.get("htmlLink"),
                # Nothing was created and nothing was sent — said outright,
                # because the schema tells the model to report both and the
                # htmlLink here belongs to the EXISTING event.
                "invitations_requested": False,
                # Names which rule fired. It used to claim "overlapping
                # attendees" on the attendee-less path, where neither side had
                # any: the same class of untruth I12 removed, in the sentence
                # the agent relays to the operator.
                "reason": (
                    f"An event with {matched_on} already exists within ±14 days. "
                    "NOT creating a duplicate and NOT sending any invitation; "
                    "htmlLink points at the EXISTING event. Pass force=true to "
                    "override."
                ),
            }

    event_body: dict[str, Any] = {
        "summary": summary,
        "start": {"dateTime": start},
        "end": {"dateTime": end},
    }
    if args.get("description"):
        event_body["description"] = args["description"]
    if args.get("location"):
        event_body["location"] = args["location"]
    # Already includes the auto-added operator where one applies, and is the
    # same list the do-not-contact screen above was run over.
    attendees = [{"email": e} for e in attendee_emails]
    if attendees:
        event_body["attendees"] = attendees

    with_meet = args.get("with_meet", True)
    if with_meet:
        request_id = f"robothor-{summary[:20]}-{start[:10]}".replace(" ", "-")
        event_body["conferenceData"] = {
            "createRequest": {
                "requestId": request_id,
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }

    # Without this Google mails nobody. An event on a calendar the attendee
    # does not read, with no invitation, is an event that did not happen as
    # far as the attendee is concerned — which is exactly what the operator
    # experienced on 2026-09-16.
    send_updates = _send_updates() if attendees else "none"
    cal_result = _calendar().create(
        ref,
        event_body,
        conference=bool(with_meet),
        # No attendees: no `sendUpdates` on the wire at all.
        send_updates=send_updates if attendees else None,
    )
    created = cal_result if isinstance(cal_result, dict) else {}
    provider = _workspace_provider_name()
    if provider == "google":
        _record_calendar_event(result=created)
    else:
        # Keyed (tenant, provider, external id): a Graph immutable id is not
        # a Google event id and must not be filed as one.
        _record_calendar_event(result=created, provider=provider)
    if isinstance(cal_result, dict) and "error" not in cal_result:
        cal_result["calendar"] = _calendar_block(calendar_id, calendar_kind)
        # With no attendees Google mails nobody whatever the flag says, so
        # `invitations_requested: true` there would be a claim about an empty set.
        # It means "Google was asked to send invitations", which is the only
        # thing the handler can know.
        cal_result["invitations_requested"] = bool(attendees) and send_updates != "none"
        cal_result["send_updates"] = send_updates
        # WHO was mailed is Google's decision, not this handler's: under
        # `externalOnly` it does not mail same-domain attendees, and the
        # operator — auto-added, always same-domain — was being reported as
        # notified when Google had told them nothing.
        #
        # Only `all` lets the handler name the recipients. Under any other
        # setting the key is OMITTED rather than returned empty: an empty list
        # beside `invitations_requested: true` read as "nobody was told", which
        # contradicted the boolean in the same dict — and returning [] when the
        # answer is "unknown" is the same class of false precision. Absent
        # means absent.
        if send_updates == "all" and attendees:
            cal_result["attendees_notified"] = [a["email"] for a in attendees]
        if with_meet and calendar_kind == "own":
            note = _enable_meeting_artifacts(cal_result)
            if note:
                cal_result["transcription"] = note
    return cal_result


def _enable_meeting_artifacts(created: dict[str, Any]) -> str:
    """Turn transcription and smart notes on for a meeting the assistant organizes.

    Best-effort by construction: the booking already happened and must stand,
    so every failure — a missing ``meetings.space.settings`` scope, an API
    error, an exception — becomes a one-line note in the result and a warning
    in the log, never an error and never a retry. Returns ``""`` when there is
    nothing to report (flag off, no conference, or a provider with no such
    call — Microsoft 365 is a no-op).
    """
    from robothor.engine.feature_flags import calendar_meet_artifacts_enabled

    try:
        if not calendar_meet_artifacts_enabled():
            return ""
        enable = getattr(_calendar(), "enable_meeting_artifacts", None)
        if enable is None:
            return ""
        outcome = enable(created)
    except Exception as exc:  # noqa: BLE001 - never lose the booking over this
        logger.warning("gws_calendar_create: meeting artifacts call failed: %s", exc)
        return f"not_enabled: {str(exc)[:200] or type(exc).__name__}"
    if not isinstance(outcome, dict) or not outcome:
        return ""
    if outcome.get("error"):
        reason = " ".join(str(outcome["error"]).split())[:200]
        logger.warning("gws_calendar_create: transcription not enabled: %s", reason)
        return f"not_enabled: {reason}"
    return "enabled" if outcome.get("enabled") else ""


def _calendar_delete(args: dict[str, Any]) -> dict[str, Any]:
    """Remove an event and email the attendees a cancellation."""
    event_id = args.get("event_id", "")
    if not event_id:
        return {"error": "event_id is required"}
    try:
        ref = _resolve_existing_event_ref(args, str(event_id))
    except _InvalidCalendarError as bad:
        return bad.as_result()
    # A cancellation nobody is told about is not a cancellation: the attendees
    # keep the slot and turn up. Hoisted, because the flag store caches for 5s
    # and reading it twice let the report contradict the call it described.
    send_updates = _send_updates()
    deleted = _calendar().delete(ref, event_id, send_updates=send_updates)
    if isinstance(deleted, dict) and "error" not in deleted:
        deleted["calendar"] = _calendar_block(ref.calendar_id, ref.kind)
        deleted["event_id"] = event_id
        # What was ASKED of Google, not a claim about who it mailed. The
        # handler never reads the event, so it does not know whether it had
        # attendees — and reporting `cancellations_sent: true` for an event
        # with none is the same class of untruth as "the API said success so I
        # said it is on your calendar", which is the defect this all began as.
        deleted["send_updates"] = send_updates
    return deleted


_ATTENDEE_RE = re.compile(r"[^\s@,<>]+@[^\s@,<>]+\.[^\s@,<>]+")


def _email_list(value: Any, field: str) -> tuple[list[str], dict[str, Any] | None]:
    """A list of addresses, or the error to return. Absent is an empty list."""
    if value is None:
        return [], None
    if not isinstance(value, list) or any(
        not isinstance(e, str) or not _ATTENDEE_RE.fullmatch(e.strip()) for e in value
    ):
        return [], {"error": f"{field} must be a list of email addresses"}
    return [e.strip() for e in value], None


def _no_auto_refusal(emails: list[str]) -> dict[str, Any] | None:
    """The CRM's per-person ``scheduling_policy='no_auto'``, for anyone being added.

    A data policy, not a confirmation gate: agents may not put this person on a
    meeting at all — only the operator can. It guarded ``gws_calendar_create``
    (``guardrails.recurring_meeting_proposal_required``) and nothing else, so
    adding them to an existing meeting was the way round it. Guests already on
    the meeting are not re-screened: moving a meeting does not invite anyone.
    """
    if not emails:
        return None
    from robothor.engine.guardrails import _lookup_scheduling_policies

    policies = _lookup_scheduling_policies([e.casefold() for e in emails])
    blocked = sorted(email for email, policy in policies.items() if policy == "no_auto")
    if not blocked:
        return None
    return {
        "error": (
            f"Blocked — {', '.join(blocked)} has scheduling_policy='no_auto'. Agents may not "
            "add this person to a meeting; only the operator can."
        ),
        "guardrail": "scheduling_policy",
        "invitations_requested": False,
    }


def _calendar_update(
    args: dict[str, Any],
    *,
    run_id: str = "",
    tenant_id: str | None = None,
    cancelled: Any = None,
    tool_name: str = "gws_calendar_update",
) -> dict[str, Any]:
    """Change an existing event in one call: guests, time, title, notes, place.

    A direct write — no draft, no confirmation. Reads the event, merges what
    was asked for into what is there (existing guests and their RSVPs are kept
    whole), writes it conditionally on the version read, and reads it back.
    """
    from robothor.engine.calendar_attendees import TEXT_FIELDS, invalid_update, update_event

    event_id = args.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        return {"error": "event_id is required — find it with gws_calendar_list"}
    add, bad = _email_list(args.get("add_attendees"), "add_attendees")
    if bad:
        return bad
    remove, bad = _email_list(args.get("remove_attendees"), "remove_attendees")
    if bad:
        return bad
    fields: dict[str, Any] = {}
    for key in TEXT_FIELDS:
        value = args.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            return {"error": f"{key} must be a string"}
        fields[key] = value
    if "summary" in fields and not fields["summary"].strip():
        return {"error": "summary cannot be empty"}
    times: dict[str, str | None] = {}
    for key in ("start", "end"):
        value = args.get(key)
        if value is None or value == "":
            times[key] = None
        elif not isinstance(value, str):
            return {"error": f"{key} must be an RFC3339 date-time string"}
        else:
            times[key] = value.strip()
    if not (add or remove or fields or times["start"] or times["end"]):
        return {
            "error": (
                "Nothing to change: pass add_attendees, remove_attendees, start, end, "
                "summary, description or location"
            )
        }
    refusal = _no_auto_refusal(add)
    if refusal is not None:
        return refusal
    # Before the organizer probe: a request no calendar could apply reads nothing.
    invalid = invalid_update(add=add, remove=remove, start=times["start"], end=times["end"])
    if invalid is not None:
        return invalid
    try:
        ref = _resolve_existing_event_ref(args, event_id.strip())
    except _InvalidCalendarError as bad_calendar:
        return bad_calendar.as_result()
    result = update_event(
        ref,
        event_id.strip(),
        add=add,
        remove=remove,
        start=times["start"],
        end=times["end"],
        fields=fields,
        send_updates=_send_updates(),
        cancelled=cancelled,
        screen=lambda *recipients: _dnc_refusal(
            tool_name, *recipients, run_id=run_id, tenant_id=tenant_id
        ),
        provider=_calendar_provider(),
    )
    return {**result, "calendar": _calendar_block(ref.calendar_id, ref.kind)}


def _calendar_add_attendees(
    args: dict[str, Any],
    *,
    run_id: str = "",
    tenant_id: str | None = None,
    cancelled: Any = None,
) -> dict[str, Any]:
    """``gws_calendar_update`` with only ``add_attendees``. Kept for manifests."""
    emails = args.get("attendees")
    if not isinstance(emails, list) or not emails:
        return {"error": "attendees must be a nonempty list of email addresses"}
    _, bad = _email_list(emails, "attendees")
    if bad:
        return bad
    return _calendar_update(
        {
            "event_id": args.get("event_id"),
            "add_attendees": emails,
            "calendar": args.get("calendar"),
            "calendar_id": args.get("calendar_id"),
        },
        run_id=run_id,
        tenant_id=tenant_id,
        cancelled=cancelled,
        tool_name="gws_calendar_add_attendees",
    )


def _calendar_respond(
    args: dict[str, Any],
    *,
    run_id: str = "",
    tenant_id: str | None = None,
    cancelled: Any = None,
) -> dict[str, Any]:
    """Accept, decline or tentatively accept an invitation on the calendar's behalf."""
    from robothor.engine.calendar_attendees import RESPONSES, respond

    event_id = args.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        return {"error": "event_id is required — find it with gws_calendar_list"}
    response = args.get("response")
    if response not in RESPONSES:
        return {"error": f"response must be one of {', '.join(RESPONSES)}"}
    comment = args.get("comment")
    if comment is not None and not isinstance(comment, str):
        return {"error": "comment must be a string"}
    try:
        ref = _resolve_calendar_ref(args)
    except _InvalidCalendarError as bad_calendar:
        return bad_calendar.as_result()
    result = respond(
        ref,
        event_id.strip(),
        str(response),
        comment=comment,
        send_updates=_send_updates(),
        cancelled=cancelled,
        screen=lambda *recipients: _dnc_refusal(
            "gws_calendar_respond", *recipients, run_id=run_id, tenant_id=tenant_id
        ),
        provider=_calendar_provider(),
    )
    return {**result, "calendar": _calendar_block(ref.calendar_id, ref.kind)}


def _with_evidence_reference(result: dict[str, Any]) -> dict[str, Any]:
    """Name the durable record a goal can cite for a verified edit.

    The edit is journalled in the runtime effect ledger (``effect_dispatch``);
    ``calendar-effect:<id>`` is the reference ``robothor.goals.evidence``
    checks independently. Only a verified change offers one.
    """
    from robothor.engine.runtime import effects

    record = effects.active_effect.get()
    if (
        record
        and record.get("id")
        and isinstance(result, dict)
        and not result.get("error")
        and result.get("verification") == "verified"
        and result.get("status") == "updated"
    ):
        result["evidence_reference"] = f"calendar-effect:{record['id']}"
    return result


#: Calendar edits that take a cancellation flag, checked just before the write.
_CALENDAR_EDITS: dict[str, Callable[..., dict[str, Any]]] = {
    CALENDAR_UPDATE_TOOL: _calendar_update,
    CALENDAR_ADD_ATTENDEES_TOOL: _calendar_add_attendees,
    CALENDAR_RESPOND_TOOL: _calendar_respond,
}


def _preference_refusal(
    name: str,
    *,
    subject: str,
    body: str,
    recipients: list[str],
    run_id: str = "",
    tenant_id: str | None = None,
    override: str = "",
) -> dict[str, Any] | None:
    """Refuse an outbound mail that performs an act a stored preference forbids.

    The mail counterpart of ``_no_auto_refusal``, which reads
    ``crm_people.scheduling_policy`` before an invite goes out. The email path
    only ever had the operator's *memory* of the rule as a guard — WORKER.md
    says "check memory before anything leaves the building", and a
    0.95-confidence preference saying the operator takes no vendor check-in
    meetings sat in the store while a task's ``next_action`` ("send the meeting
    times") drove an offer out to a vendor. The retraction went three minutes
    later. A prompt instruction lost to a longer prompt is not a guardrail.

    Falls open when the store is unreadable: a memory outage must not stop the
    fleet answering anybody. See robothor/engine/mail_preference_guard.py for the
    five conditions that have to hold before this fires.
    """
    try:
        from robothor.engine.mail_preference_guard import refusal as _pref_refusal

        blocked = _pref_refusal(
            subject=subject,
            body=body,
            recipients=[r for r in recipients if r],
            override=override,
            tenant_id=tenant_id,
        )
    except Exception:
        logger.warning("outbound-mail preference guard errored; allowing send", exc_info=True)
        return None
    if blocked:
        logger.warning(
            "OUTBOUND MAIL REFUSED by preference guard tool=%s run=%s to=%s preference=%r",
            name,
            run_id,
            ", ".join(recipients)[:300],
            str(blocked.get("matched_preference", ""))[:200],
        )
    return blocked


_CONTINUATION_RE = re.compile(r"^\s*(re|fwd|fw)\s*:\s*", re.IGNORECASE)


def _answered_continuation(subject: str) -> str | None:
    """Thread id when a "Re:" send re-opens a conversation we already answered.

    The duplicate guard keys on the last message of a ``thread_id``. Correct, and
    evadable: an agent holding a task that says "send it" against an instruction
    that says "do not reply again" opens a NEW thread titled "Re: <same subject>"
    and the guard, which only ever looks at thread_id, cannot see the
    duplication. That is exactly what happened after the Plaid send — the
    retraction went out as a fresh thread. Keying the same check on the
    normalised subject closes the round-about and names the thread it found, so
    the caller decides rather than routing round the guard.
    """
    import json as _json

    if not _CONTINUATION_RE.match(subject or ""):
        return None
    norm = _CONTINUATION_RE.sub("", subject).strip()
    if not norm:
        return None
    try:
        listed = _mail().search(parse_query(f'subject:"{norm}" in:sent'), max_results=8)
    except Exception:
        logger.debug("continuation dedup search failed", exc_info=True)
        return None
    if not isinstance(listed, dict):
        return None
    for stub in [m for m in (listed.get("messages") or []) if isinstance(m, dict)][:3]:
        tid = str(stub.get("threadId") or "")
        if not tid:
            continue
        try:
            data = _mail().get_thread(tid, fmt="metadata")
            if isinstance(data, str):
                data = _json.loads(data)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        msgs = data.get("messages") or []
        if not msgs:
            continue
        last_from = ""
        for h in msgs[-1].get("payload", {}).get("headers", []):
            if h.get("name") == "From":
                last_from = h.get("value", "")
        if ROBOTHOR_EMAIL and ROBOTHOR_EMAIL in last_from.lower():
            return tid
    return None


def _we_have_last_word(last_from: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The duplicate guard, shared by both send paths.

    MUST truthiness-check ROBOTHOR_EMAIL: an empty value is a substring of every
    string, so a bare ``in`` would silently drop every reply the fleet ever sent.

    ``force`` is the same escape hatch gws_calendar_create already honours, so an
    operator-approved follow-up has one spelling rather than two.
    """
    if not (ROBOTHOR_EMAIL and ROBOTHOR_EMAIL in (last_from or "").lower()):
        return None
    if args.get("force"):
        logger.warning("duplicate-reply guard overridden by force=true")
        return None
    return {
        "status": "skipped",
        "reason": "Already replied to this thread — last message is from robothor",
        "hint": (
            "We already have the last word here. If a second message is genuinely "
            "owed — they asked something new, or the operator asked for a "
            "follow-up — re-send with force=true. Do NOT open a new thread "
            "titled 'Re: ...' to get round this; that is refused too."
        ),
    }


def _thread_dedup(thread_id: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """Fetch a thread and apply the shared duplicate check to it."""
    import json as _json

    try:
        data = _mail().get_thread(thread_id, fmt="metadata")
        if isinstance(data, str):
            data = _json.loads(data)
        messages = (data or {}).get("messages") or []
        if not messages:
            return None
        last_from = next(
            (
                h.get("value", "")
                for h in messages[-1].get("payload", {}).get("headers", [])
                if h.get("name") == "From"
            ),
            "",
        )
    except Exception:
        logger.debug("Gmail send duplicate guard failed", exc_info=True)
        return None
    return _we_have_last_word(last_from, args)


def _outbound_gate(
    name: str,
    args: dict[str, Any],
    *,
    subject: str,
    body: str,
    recipients: list[str],
    last_from: str | None = None,
    run_id: str = "",
    tenant_id: str | None = None,
) -> dict[str, Any] | None:
    """What must be true before an outbound mail leaves: the preference the agent
    may not have remembered, and the conversation this mail would repeat.

    Ordered cheapest first — an in-memory dedup, then the preference store,
    then a subject search that costs a Gmail round trip.
    """
    if last_from is not None:
        dup = _we_have_last_word(last_from, args)
        if dup is not None:
            return dup

    blocked = _preference_refusal(
        name,
        subject=subject,
        body=body,
        recipients=recipients,
        run_id=run_id,
        tenant_id=tenant_id,
        override=str(args.get("preference_override") or ""),
    )
    if blocked is not None:
        return blocked

    # A "Re:" subject with no thread_id is a new thread wearing an old one. This
    # was logged as a warning until 2026-12-12, when it became the documented way
    # round the duplicate guard rather than an accident worth noting.
    if not args.get("thread_id") and not args.get("force"):
        reopened = _answered_continuation(subject)
        if reopened:
            logger.warning(
                "gws_gmail_send blocked: 'Re:' subject re-opens answered thread %s",
                reopened,
            )
            return {
                "status": "skipped",
                "reason": (
                    "This would start a NEW thread repeating a conversation "
                    f"already answered in thread {reopened}."
                ),
                "existing_thread_id": reopened,
                "hint": (
                    f"Reply inside thread {reopened} with gws_gmail_reply, or pass "
                    "force=true when this really is a new message that only shares "
                    "a subject line."
                ),
            }
    return None


def _handle_gws_tool(
    name: str, args: dict[str, Any], *, run_id: str = "", tenant_id: str | None = None
) -> dict[str, Any]:
    """Handle all gws_* tool calls by mapping to gws CLI commands."""
    import json as _json

    if name == "gws_gmail_search":
        return _gmail_search(args)

    if name == "gws_gmail_get":
        return _gmail_get(args)

    if name == "gws_gmail_reply":
        import base64
        from email.mime.text import MIMEText

        thread_id = args.get("thread_id", "")
        body = args.get("body", "")
        extra_cc = args.get("cc", "")

        if not thread_id:
            return {"error": "thread_id is required — get it from the task body"}
        if not body:
            return {"error": "body is required"}

        # Fetch thread to extract headers, recipients, and Message-ID.
        # NOTE: Do NOT include metadataHeaders here — gws CLI v0.8.0 does not
        # correctly serialize array query params, causing the API to return 0
        # headers per message.  Fetching all headers (format=metadata only) works.
        thread_data = _mail().get_thread(thread_id, fmt="metadata")
        if isinstance(thread_data, str):
            try:
                thread_data = _json.loads(thread_data)
            except _json.JSONDecodeError:
                return {"error": f"Failed to parse thread data: {thread_data[:200]}"}
        if isinstance(thread_data, dict) and "error" in thread_data:
            return thread_data

        messages = thread_data.get("messages", []) if isinstance(thread_data, dict) else []
        if not messages:
            return {"error": f"Thread {thread_id} has no messages"}

        last_msg = messages[-1]
        last_headers: dict[str, str] = {}
        for h in last_msg.get("payload", {}).get("headers", []):
            last_headers[h["name"]] = h["value"]

        # Duplicate guard: skip if last message is already from us.
        # Runs BEFORE recipient resolution on purpose. Recipient collection
        # discards our own address, so on a thread where we hold the last word
        # it can come back empty and return "No recipients found in thread" —
        # an error that reads like a malformed thread and hides the real answer,
        # which is "we already answered this". The guard must win that race.
        last_from = last_headers.get("From", "")
        dup = _we_have_last_word(last_from, args)
        if dup is not None:
            return dup

        # Extract Message-ID for In-Reply-To / References
        message_id_header = last_headers.get("Message-ID", "")

        # Extract subject (auto-prefix Re: if needed)
        subject = last_headers.get("Subject", "")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"

        # Collect all recipients from entire thread (reply-all)
        all_addresses: set[str] = set()
        for m in messages:
            for h in m.get("payload", {}).get("headers", []):
                if h["name"] in ("From", "To", "Cc"):
                    all_addresses.update(a.lower() for a in _EMAIL_RE.findall(h["value"]))

        # Remove our own address from recipients
        all_addresses.discard(ROBOTHOR_EMAIL)

        # Add any extra CC from args
        extra_addrs: set[str] = set()
        if extra_cc:
            extra_addrs.update(a.lower() for a in _EMAIL_RE.findall(extra_cc))
            extra_addrs.discard(ROBOTHOR_EMAIL)

        to_addresses = sorted(all_addresses)
        cc_addresses = sorted(extra_addrs - all_addresses)

        if not to_addresses and not cc_addresses:
            return {"error": "No recipients found in thread"}

        refusal = _dnc_refusal(
            name, *to_addresses, *cc_addresses, run_id=run_id, tenant_id=tenant_id
        )
        if refusal is not None:
            return refusal
        blocked = _outbound_gate(
            name,
            args,
            subject=subject,
            body=body,
            recipients=[*to_addresses, *cc_addresses],
            last_from=last_from,
            run_id=run_id,
            tenant_id=tenant_id,
        )
        if blocked is not None:
            return blocked

        # Build MIME message with proper threading headers
        msg = MIMEText(body)
        msg["To"] = ", ".join(to_addresses)
        msg["Subject"] = subject
        if cc_addresses:
            msg["Cc"] = ", ".join(cc_addresses)
        if message_id_header:
            msg["In-Reply-To"] = message_id_header
            msg["References"] = message_id_header

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        reply_result = _mail().reply(raw, thread_id=thread_id)
        _record_sent_email(
            result=reply_result if isinstance(reply_result, dict) else {},
            to=", ".join(to_addresses),
            cc=", ".join(cc_addresses),
            subject=subject,
            body=body,
            tenant_id=tenant_id,
        )
        return reply_result

    if name == "gws_gmail_send":
        import base64
        from email.mime.text import MIMEText

        to = args.get("to", "")
        subject = args.get("subject", "")
        body = args.get("body", "")
        cc = args.get("cc", "")
        thread_id = args.get("thread_id")
        in_reply_to = args.get("in_reply_to", "")

        refusal = _dnc_refusal(name, to, cc, run_id=run_id, tenant_id=tenant_id)
        if refusal is not None:
            return refusal

        blocked = _outbound_gate(
            name,
            args,
            subject=subject,
            body=body,
            recipients=_EMAIL_RE.findall(f"{to} {cc}"),
            run_id=run_id,
            tenant_id=tenant_id,
        )
        if blocked is not None:
            return blocked

        # Guard: prevent duplicate replies to the same thread. Same check the
        # reply path uses, so one rule governs both.
        if thread_id:
            dup = _thread_dedup(thread_id, args)
            if dup is not None:
                return dup

        content_type = args.get("content_type", "text")
        # Defensive: if the caller forgot content_type but the body is clearly HTML
        # (starts with <!DOCTYPE or <html), treat it as HTML. Prevents agents from
        # silently sending rendered HTML as plaintext and showing raw tags.
        if content_type != "html":
            body_head = body.lstrip()[:15].lower()
            if body_head.startswith("<!doctype html") or body_head.startswith("<html"):
                logger.warning(
                    "gws_gmail_send: body looks like HTML but content_type=%r; "
                    "auto-upgrading to html. to=%s",
                    content_type,
                    to,
                )
                content_type = "html"
        subtype = "html" if content_type == "html" else "plain"
        msg = MIMEText(body, _subtype=subtype)
        msg["To"] = to
        msg["Subject"] = subject
        if cc:
            msg["Cc"] = cc
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        result = _mail().send(raw, thread_id=thread_id)

        # Add warning to result if threading was likely intended but missing
        if (
            not thread_id
            and subject.lower().startswith("re:")
            and isinstance(result, dict)
            and "error" not in result
        ):
            result["_warning"] = (
                "No thread_id was provided but subject starts with 'Re:'. "
                "This message was sent as a new thread, not a reply. "
                "Use gws_gmail_reply to reply within existing conversations."
            )

        _record_sent_email(
            result=result if isinstance(result, dict) else {},
            to=to,
            cc=cc,
            subject=subject,
            body=body,
            tenant_id=tenant_id,
        )
        return result

    if name == "gws_gmail_modify":
        message_id = args.get("message_id", "")
        if not message_id:
            return {"error": "message_id is required"}
        add_labels = args.get("add_labels", [])
        remove_labels = args.get("remove_labels", [])
        if not add_labels and not remove_labels:
            return {"error": "At least one of add_labels or remove_labels is required"}
        return _mail().modify(message_id, add_labels=add_labels, remove_labels=remove_labels)

    if name == "gws_calendar_list":
        return _calendar_list(args)

    if name == "gws_calendar_create":
        return _calendar_create(args, run_id=run_id, tenant_id=tenant_id)

    if name in _CALENDAR_EDITS:
        return _CALENDAR_EDITS[name](args, run_id=run_id, tenant_id=tenant_id)

    if name == "gws_calendar_delete":
        return _calendar_delete(args)

    if name == "gws_chat_send":
        space = args.get("space", "")
        text = args.get("text", "")
        if not space or not text:
            return {"error": "space and text are required"}
        return _run_gws(
            [
                "chat",
                "spaces",
                "messages",
                "create",
                "--params",
                _json.dumps({"parent": space}),
                "--json",
                _json.dumps({"text": text}),
            ]
        )

    if name == "gws_chat_list_spaces":
        page_size = min(args.get("page_size", 50), 1000)
        return _run_gws(
            [
                "chat",
                "spaces",
                "list",
                "--params",
                _json.dumps({"pageSize": page_size}),
            ]
        )

    if name == "gws_chat_list_messages":
        space = args.get("space", "")
        if not space:
            return {"error": "space is required"}
        page_size = min(args.get("page_size", 25), 100)
        return _run_gws(
            [
                "chat",
                "spaces",
                "messages",
                "list",
                "--params",
                _json.dumps({"parent": space, "pageSize": page_size}),
            ]
        )

    return {"error": f"Unknown gws tool: {name}"}


# Mutating gws tools. Kept as its own set because the guardrail engine and the
# benchmark deny-list both ask "does this tool change anything at Google", and
# the answer differs from "may a benchmark call it" — which is now no, for
# every gws tool.
_GWS_MUTATING_TOOLS: frozenset[str] = MAIL_WRITE_TOOLS | CALENDAR_WRITE_TOOLS | CHAT_SEND_TOOLS


def _benchmark_refusal(tool_name: str) -> dict[str, Any]:
    """Every gws tool is refused under ``ctx.is_benchmark`` — reads included.

    These shell out to the `gws` CLI, which carries real Workspace credentials
    and is opaque to the runner's allow-list guard. Reads used to be allowed
    through on the reasoning that inspecting state is harmless; it is not. A
    benchmark prompt that says "reply to thread thread_def456" produced a real
    Gmail lookup against the operator's real mailbox on this instance, and a
    graded run that can read the operator's mail is a graded run that can put
    the operator's mail in its answer. A benchmark must not touch the real
    account at all, in either direction.
    """
    return {
        "error": (
            f"Tool '{tool_name}' is disabled in benchmark mode — a benchmark never "
            "touches the real Google account, not even to read."
        ),
        "guard": "is_benchmark",
    }


# Register all GWS tools as async handlers that delegate to sync
# _handle_gws_tool. `_make_handler` below is the only producer: a second
# module-level `_gws_handler` used to sit here, referenced by nothing, carrying
# its own copy of the benchmark gate — two copies of a safety check, one of
# them unreachable, which is the shape that makes one of them go stale.
for _tool_name in sorted(WORKSPACE_TOOLS):

    def _make_handler(tn: str) -> Callable[..., Any]:
        async def handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            if ctx.is_benchmark:
                return _benchmark_refusal(tn)
            # A provider that cannot serve this tool's family refuses here,
            # before any guard or transport runs.
            if tn in CHAT_TOOLS:
                unavailable = _chat_unavailable(ctx.tenant_id)
            else:
                unavailable = _workspace_unavailable(tn, ctx.tenant_id)
            if unavailable is not None:
                return unavailable
            with bind_engine_loop(asyncio.get_running_loop()), _bind_tenant(ctx.tenant_id):
                return await _run_in_thread(tn, args, ctx)

        return handler

    HANDLERS[_tool_name] = _make_handler(_tool_name)


async def _run_in_thread(tn: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Run one gws tool in a worker thread (the CLI is a subprocess)."""
    if tn == MAIL_ATTACHMENT_TOOL:
        # The one mail read that writes a local file: it needs the workspace
        # the inbox hangs off, which only the context carries.
        from robothor.engine.mail_attachments import fetch_attachment

        def _fetch() -> dict[str, Any]:
            return fetch_attachment(
                _mail(), args, provider=_workspace_provider_name(), workspace=ctx.workspace
            )

        return await asyncio.to_thread(_fetch)
    if tn in _CALENDAR_EDITS:
        from robothor.engine.calendar_attendees import OperationCancellation

        # The write runs in a worker thread that outlives a cancelled
        # task; the flag is checked immediately before the PATCH.
        cancelled = OperationCancellation(ctx.run_id)
        try:
            result = await asyncio.to_thread(
                _CALENDAR_EDITS[tn],
                args,
                run_id=ctx.run_id,
                tenant_id=ctx.tenant_id,
                cancelled=cancelled,
            )
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return _with_evidence_reference(result)
    return await asyncio.to_thread(
        _handle_gws_tool, tn, args, run_id=ctx.run_id, tenant_id=ctx.tenant_id
    )
