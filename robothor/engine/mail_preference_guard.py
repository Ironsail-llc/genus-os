"""Refuse an outbound mail that performs an act a stored preference forbids.

Why this exists (Plaid, 2026-12-10): a 0.95-confidence stored preference said
Philip does not take vendor check-in or sales-warming meetings. A task's
``next_action`` said "send the meeting times". The task text won, an offer went
to msheppard@plaid.com at 16:34:22 ET, and a retraction followed at 16:37:39 ET.
Nothing between the two looked at the preference store — the answer was already
in memory and the send needed no new information.

``brain/WORKER.md`` tells every agent to recall the counterparty before anything
leaves the building. That is a prompt-level instruction, and it is the first
thing lost when a run is long and the task says "send". The calendar path
already had the engine counterpart: ``_no_auto_refusal`` reads
``crm_people.scheduling_policy`` rather than trusting what the agent remembers of
the operator's wishes. The mail path never got one. This is that counterpart —
the engine reads the stored rule itself.

Deliberately narrow, because a guard that blocks legitimate mail is worse than
no guard: agents start routing round it, which is exactly how the Plaid
retraction ended up in a second, unguardable thread. It fires only when ALL of:

1. the preference is a **negation** — a positive preference ("meets vendors
   quarterly") is a habit, not a rule, and cannot be contradicted by sending;
2. its confidence is at or above ``_MIN_CONFIDENCE`` and it is not flagged
   ``stale`` by the drift pass — a stale preference is a question for the
   operator, not a veto;
3. the preference and this mail are about the **same act** (a meeting, a
   payment, a signature). "Never approve vendor paperwork unreviewed" cannot
   block a phone call;
4. the mail actually **performs** that act — it offers, requests or commits.
   A status report that merely contains the word "meeting" performs nothing, so
   each act also needs a proposal signal (see ``_PERFORMS``);
5. the two share **subject matter** — a token of the preference appears in the
   mail, or vice versa. This is what stops one operator's "no sales calls" from
   silencing mail about an unrelated topic.

Falls OPEN when the preference store cannot be read, and says so in the log. A
memory outage must not take outbound mail down with it; the alternative is an
agent fleet that cannot answer anybody until a database is restored. The choice
is recorded here rather than discovered in an incident.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

#: Below this a stored preference is an observation, not an instruction. 0.85
#: sits above the 0.6 the drift pass uses to call a preference contradicted, so
#: a preference can never be simultaneously "stale enough to re-confirm" and
#: "strong enough to veto a send".
_MIN_CONFIDENCE = 0.85

#: A preference only constrains sending when it says the operator does NOT do
#: something. Phrased affirmatively the same wish is a habit and habits change.
_NEGATION_RE = re.compile(
    r"\b(never|does not|doesn't|do not|don't|will not|won't|cannot can't|can't|"
    r"not take|not approve|not sign|not accept|no vendor|no cold|no unsolicited|"
    r"no meeting|declines?|avoids?|refuses?|prefers not|without)\b",
    re.IGNORECASE,
)

#: The acts a mail can *perform*, and the wording that says this mail performs
#: one. Checked on both sides: the preference must name the act and the mail
#: must do it.
_ACTS: dict[str, re.Pattern[str]] = {
    "meeting": re.compile(
        r"\b(meeting|meet|meetings|schedule|scheduling|scheduled|calendar|"
        r"availability|zoom|webex|goto|dial[- ]?in|call at|let'?s talk|"
        r"book(?:ing)? a (?:time|call|slot)|calendar\.app\.google)\b",
        re.IGNORECASE,
    ),
    "payment": re.compile(
        r"\b(payment|pay(ment)?s?|wire|invoice|reimburse|refund|purchase order|"
        r"bank transfer|t/t|ach transfer|approve the (?:payment|invoice|charge))\b",
        re.IGNORECASE,
    ),
    "signature": re.compile(
        r"\b(sign(ature|ing)?|countersign|contract|agreement|nda|msa|sovw|"
        r"terms of service|letter of intent)\b",
        re.IGNORECASE,
    ),
}

#: The second half of condition 4: naming an act is not doing it. Each act needs
#: a signal that THIS mail performs it — an offer, a request, a commitment. The
#: first version of this guard matched on the act word alone and would have
#: refused a weekly report that said "the standup meeting ran long", which is
#: precisely the false positive that teaches agents to route round a guard.
_PERFORMS: dict[str, re.Pattern[str]] = {
    "meeting": re.compile(
        r"\b(would .{0,40}(?:work|suit|be possible)|are you (?:free|available)|"
        r"do you (?:want|have)|let'?s (?:meet|schedule|set up|book|talk)|"
        r"scheduler|booking|calendar\.app\.google|book (?:a|some|a\s)|"
        r"schedule (?:a|some)|set up a|pencil|hold (?:the|that)|"
        r"how does .{0,25} (?:sound|work)|please (?:pick|choose|confirm)|"
        r"confirm (?:a|the) (?:time|call|meeting)|join|invite|"
        r"available (?:on|at|from)|free (?:on|at|from))\b",
        re.IGNORECASE,
    ),
    "payment": re.compile(
        r"\b(approve|authoriz|authoris|release (?:the )?payment|send (?:the )?(?:payment|wire|transfer)|"
        r"process (?:the )?(?:payment|invoice|refund)|pay the|remit|initiate)\b",
        re.IGNORECASE,
    ),
    "signature": re.compile(
        r"\b(sign(?:ing|ed)?|countersign|execute (?:the|this)|agree to|accept (?:the|this)|"
        r"return (?:the )?(?:signed|executed)|counterpart)\b",
        re.IGNORECASE,
    ),
}


def _performed(text: str, act: str) -> bool:
    """Does this text actually perform ``act``, or merely talk about it?"""
    pattern = _PERFORMS.get(act)
    return bool(pattern and pattern.search(text))


#: Words too common to carry subject matter. "meeting" is deliberately NOT here
#: — it is the token that matched the Plaid send, and dropping it would drop
#: that case.
_STOPWORDS = frozenset(
    {
        "philip",
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "they",
        "their",
        "them",
        "have",
        "will",
        "would",
        "could",
        "should",
        "about",
        "which",
        "when",
        "what",
        "whoever",
        "does",
        "doesn't",
        "don't",
        "not",
        "never",
        "take",
        "takes",
        "accept",
        "prefers",
        "usually",
        "generally",
        "always",
        "operator",
        "account",
        "people",
        "person",
        "others",
        "things",
        "stuff",
        "instead",
        "rather",
        "other",
        "some",
        "such",
        "than",
        "into",
        "over",
        "your",
        "our",
        "his",
        "her",
        "its",
        "are",
        "been",
        "being",
    }
)


def _acts_in(text: str) -> set[str]:
    """Which of the constrained acts this text names or performs."""
    return {name for name, pattern in _ACTS.items() if pattern.search(text)}


def _subject_tokens(text: str) -> set[str]:
    """Tokens that carry subject matter, long enough to be meaningful."""
    return {w for w in re.findall(r"[a-z][a-z'-]{4,}", text.lower()) if w not in _STOPWORDS}


def _shares_subjectmatter(preference: str, blob: str) -> bool:
    """True when the preference and the mail are about the same thing.

    Both directions, because morphology is one letter deep: the preference says
    "meetings" and the mail says "meeting". Substring either way catches the
    plural, the gerund and the compound without a stemmer guessing wrong.
    """
    mail_tokens = _subject_tokens(blob)
    pref_tokens = _subject_tokens(preference)
    for token in pref_tokens:
        if token in blob:
            return True
    for token in mail_tokens:
        if token in preference.lower():
            return True
    return False


def load_preferences(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """The operator's stored preferences, or [] when the store is unreachable."""
    try:
        from robothor.constants import DEFAULT_TENANT
        from robothor.memory.preferences import _load_preferences

        return list(_load_preferences(tenant_id or DEFAULT_TENANT))
    except Exception as e:  # noqa: BLE001 - documented above: fail open, loudly
        logger.warning("outbound-mail preference guard: store unreadable (%s); allowing", e)
        return []


def find_contradiction(
    *,
    subject: str = "",
    body: str = "",
    recipients: list[str] | None = None,
    preferences: list[dict[str, Any]] | None = None,
    min_confidence: float = _MIN_CONFIDENCE,
) -> dict[str, Any] | None:
    """The preference this mail would violate, or None.

    ``preferences`` is injectable so the rule is testable without a database;
    production callers leave it None and the store is read.
    """
    blob = " ".join([subject, body, " ".join(recipients or [])]).strip()
    if not blob:
        return None
    mail_acts = _acts_in(blob)
    if not mail_acts:
        # Nothing is being proposed, so nothing can be forbidden. A status
        # update that mentions a meeting performs no act.
        return None

    prefs = load_preferences() if preferences is None else preferences
    best: dict[str, Any] | None = None
    for pref in prefs:
        text = str(pref.get("preference") or "")
        if not text or not _NEGATION_RE.search(text):
            continue
        try:
            confidence = float(pref.get("confidence") or 0.0)
        except (TypeError, ValueError):
            continue
        if confidence < min_confidence:
            continue
        if pref.get("stale"):
            continue
        shared_acts = _acts_in(text) & mail_acts
        if not shared_acts:
            continue
        # Condition 4: at least one shared act must be one THIS mail performs.
        performed = sorted(a for a in shared_acts if _performed(blob, a))
        if not performed:
            continue
        if not _shares_subjectmatter(text, blob):
            continue
        if best and confidence <= float(best.get("confidence") or 0.0):
            continue
        best = {
            "preference": text,
            "confidence": confidence,
            "last_confirmed": pref.get("last_confirmed"),
            "matched_acts": performed,
        }
    return best


def refusal(
    *,
    subject: str = "",
    body: str = "",
    recipients: list[str] | None = None,
    override: str = "",
    tenant_id: str | None = None,
    preferences: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The dict to return instead of sending, or None to let the mail through.

    ``override`` is the human-authorised escape. It must say who authorised the
    send and where, because a field that silences a stored preference is only
    honest if the record shows who granted it — the same reason calendar
    ``force=true`` is logged with the event it overrode.
    """
    matched = find_contradiction(
        subject=subject,
        body=body,
        recipients=recipients,
        preferences=preferences,
    )
    if not matched:
        return None
    if str(override or "").strip():
        logger.warning(
            "outbound-mail preference guard OVERRIDDEN: %r (conf %.2f) by override %r",
            matched["preference"],
            matched["confidence"],
            str(override)[:200],
        )
        return None
    addressees = ", ".join(recipients or []) or "the recipients of this mail"
    return {
        "status": "refused",
        "error": (
            f"Blocked before sending — a stored preference says: "
            f'"{matched["preference"]}" (confidence {matched["confidence"]:.2f}, '
            f"last confirmed {matched.get('last_confirmed') or 'unknown'}). "
            f"This mail to {addressees} would perform the act it rules out "
            f"({', '.join(matched['matched_acts'])}). Nothing was sent and no "
            "thread was created. Ask the operator, or re-send with "
            "preference_override naming who authorised it and where."
        ),
        "guardrail": "outbound_mail_preference",
        "matched_preference": matched["preference"],
        "confidence": matched["confidence"],
        "matched_acts": matched.get("matched_acts", []),
        "last_confirmed": matched.get("last_confirmed"),
        "sent": False,
    }
