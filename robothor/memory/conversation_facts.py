"""The conversation extraction mode: what a person says about themselves is kept.

The default extraction (``facts.build_extraction_prompt``) is for documents and
notes: every fact must name a specific entity, and a fact that names none is
dropped. In a conversation most of what is worth remembering names no entity:
"I prefer dark roast", "I bought a road bike yesterday", "we're moving in June",
and the list of options the assistant offered. This mode, used only by
conversation ingest (``robothor.memory.conversation_ingest``), extracts from the
exchange as it happened:

* the window is the turns in order, user and assistant interleaved, each with
  its number, speaker and time (:func:`build_conversation_prompt`); turns
  extracted before are shown as read-only context;
* the model returns, per fact, the speaker and the turn numbers it came from
  (:data:`CONVERSATION_EXTRACTION_SCHEMA`); a first-person statement becomes a
  fact about "the user" (``about_user``), with no named entity needed;
* trust is decided here, from the words of the turns, never by the model
  (:func:`parse_conversation_response`, :func:`_trust`). A fact citing no
  window turn is dropped. The owner's own text is what owner-authored user
  turns say with every relayed span (:func:`relayed_spans`) removed; a turn
  after one that ends with a lead-in is relayed whole, and so is an owner
  turn after one that ended inside relayed text, unless both carry a time
  more than :data:`CHUNK_SECONDS` apart. Every other body of
  words in the window and its context is another source: an assistant turn
  (label ``assistant``), a guest's turn or a relayed span (label
  ``external``). A fact is the user's (``speaker_role == "user"``, stored
  ``user_stated``) only when all of these hold:

  - the model says the user said it, and every number it cites is a turn of
    the window;
  - no cited user turn is a guest's, and no cited owner turn carries any
    relayed span (whatever the quote and wording);
  - at least :data:`OWN_SHARE` of the fact's content words (Unicode words, in
    any script, stemmed; :func:`_content`) are in the own text of the owner
    turns it cites, and a fact with no content words is never the user's;
  - that share is greater than the share any other source carries. A source
    counts every fact word it says; only an assistant turn that is not cited,
    comes after the owner said those words and adds no fact word the own text
    lacks is an echo, and its words are not counted. A tie is not the user's;
  - no fact word is said by a guest or a relayed span (anywhere in the window
    or its context) and missing from the cited own text: a minority of
    someone else's words riding in disqualifies;
  - every number and name of the fact is in the owner's own text, cited or
    not, and no word another source says is missing from it, matched by
    :func:`_keys` (case, script, stem and prefix, numbers by their digits);
    near a guest's turn or a relayed span, every specific word must be in the
    cited own text and every clause of the fact carried by an own clause
    (:func:`_unsaid_specific`, :func:`_asserted`, strict mode);
  - the owner's clause that carries the fact best asserts it
    (:func:`_asserted`). It is not a question, not someone else's account
    ("Bob says", "my doctor thinks", or a "he"/"she" sentence going on from
    one), judged per clause, not a wish, doubt or condition the fact does
    not hedge too, and it is negated exactly when the fact is. Negation
    includes cessation ("stopped", "gave up", "no longer", "used to") and
    other languages; a reply particle such as "No," opening it does not
    count.

  Otherwise the fact takes the lowest label the evidence points to:
  ``external`` when a cited user turn is a guest's, the quote lies in a span,
  a cited owner turn relays someone else's words, or another person's words
  carry it at least as well as the assistant's; else ``assistant``
  (``agent_generated``). So the model's speaker, quote and citations can
  only ever lower trust: no quote, citation or speaker makes a fact the
  user's that the owner's own words do not carry, and assistant text, a
  guest's words and pasted text never become a user-stated fact;
* each fact keeps the chat message ids it came from (``turn_refs``) and when it
  was said (``mentioned_at``), so it can be linked back to its source turns;
* the model dates each fact and quotes the phrase it dated from; a relative
  phrase is then recounted from its own turn's local day, and only corrects a
  miscount close to it (:func:`_dated`): a computed date never fills an empty
  event time or replaces a date the model took from elsewhere.

One model call per window, with the strict schema; a valid answer with no facts
is final (it is not asked again).

What ``user_stated`` means, and what it does not. It means the operator's own
typed words carry the fact's wording, asserted, in a turn relaying no one
else's. It does not mean the fact is true or about the operator. The check
reads words, not meaning. Someone else's words can still become
``user_stated`` in five ways: an unmarked paste, an unrecognised lead-in, or
a paste whose first chunk left the context; a single speaker label followed
by a greeting rather than first-person text ("Bob: Hi Alice, I am ..."); a
paraphrase in everyday words of a guest's or a paste's claim, joined to a
fact the operator did state; a paraphrase of what the assistant relayed from
an email or a tool, joined the same way; and the operator vaguely echoing
the assistant's summary ("moving, leaving... who knows"). It also does not
detect: a subject swap ("My wife is pregnant" as "the user is pregnant"); a
hedge, report, wish or past state it does not list ("I want to", "I almost",
"When I was a kid", "Apparently"); a question without a question mark; a
negation it does not list, or in a language it does not list; sarcasm; and a
word the model invents that no source says. Those are extraction-accuracy
errors on the operator's own words, not attribution; the extraction benchmark
measures them (``robothor/memory/eval_extraction.py``).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from robothor.memory import generation
from robothor.memory.facts import (
    MENTION_TYPES,
    VALID_CATEGORIES,
    Extraction,
    _event_time,
    _mentions,
    _parse,
    _relations,
    passes_quality_filter,
)
from robothor.memory.relative_dates import (
    days_in_phrase,
    relative_days,
    same_statement,
    states_day,
)

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

#: What a conversation fact is, beside its category (kept in its metadata).
CONVERSATION_KINDS = [
    "preference",
    "possession",
    "plan",
    "state",
    "event",
    "recommendation",
    "other",
]

SPEAKERS = ["user", "assistant"]

_ROLE_LABELS = {"user": "User", "assistant": "Assistant"}

CONVERSATION_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["facts"],
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "fact_text",
                    "category",
                    "kind",
                    "confidence",
                    "event_time",
                    "date_phrase",
                    "quote",
                    "about_user",
                    "speaker",
                    "turns",
                    "mentions",
                    "relations",
                ],
                "properties": {
                    "fact_text": {"type": "string"},
                    "category": {"type": "string", "enum": VALID_CATEGORIES},
                    "kind": {"type": "string", "enum": CONVERSATION_KINDS},
                    "confidence": {"type": "number"},
                    "event_time": {"type": ["string", "null"]},
                    "date_phrase": {"type": ["string", "null"]},
                    "quote": {"type": ["string", "null"]},
                    "about_user": {"type": "boolean"},
                    "speaker": {"type": "string", "enum": SPEAKERS},
                    "turns": {"type": "array", "items": {"type": "integer"}},
                    "mentions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["surface_form", "entity_type"],
                            "properties": {
                                "surface_form": {"type": "string"},
                                "entity_type": {"type": "string", "enum": MENTION_TYPES},
                            },
                        },
                    },
                    "relations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["source", "relation", "target"],
                            "properties": {
                                "source": {"type": "string"},
                                "relation": {"type": "string"},
                                "target": {"type": "string"},
                            },
                        },
                    },
                },
            },
        }
    },
}


@dataclass(frozen=True)
class ConversationTurn:
    """One stored turn. ``ref`` is its ``chat_messages.id``.

    ``author_is_owner`` is False for a user turn written by someone other than
    the conversation's owner (a guest in a shared chat, an unknown sender):
    the turn is labelled with ``speaker`` (its author's name) or as another
    person, and what it says is never the owner's own statement.
    """

    ref: int
    role: str
    text: str
    at: datetime | None = None
    speaker: str | None = None
    author_is_owner: bool = True


def _stamp(at: datetime | None) -> str:
    if at is None:
        return "time unknown"
    return at.strftime("%a %Y-%m-%d %H:%M %Z").strip()


def _label(turn: ConversationTurn) -> str:
    base = _ROLE_LABELS.get(turn.role, turn.role.title())
    if turn.role == "user" and not turn.author_is_owner:
        return f"{base} ({turn.speaker or 'another person'})"
    return base


# ── relayed text ────────────────────────────────────────────────────────────
# A user turn may carry someone else's words (a pasted email, a forwarded
# message, a quotation, a code block). What lies inside such a span is never
# the owner's own text (``own_text``). Spans fail closed: when where a paste
# stops cannot be told, it runs to the end of the turn. A paste with no marker
# at all reads as the owner's own words: that is a documented limit.

#: Characters that look like a space or nothing, and the full-width and
#: entity forms of ``>``: replaced, keeping every offset, before matching.
_INVISIBLE = dict.fromkeys(map(ord, "   ​‌‍⁠﻿"), " ")
_INVISIBLE[ord("＞")] = ">"

_HEADER_NAMES = (
    "from|to|cc|bcc|subject|sent|date|reply-to|von|an|betreff|gesendet|datum|de|para"
    "|asunto|enviado|objet|envoyé|à"
)
_HEADER = re.compile(rf"^[ \t*_]*({_HEADER_NAMES})[ \t*_]*:", re.IGNORECASE)
_FROM_HEADER = re.compile(r"^[ \t*_]*(from|von|de)[ \t*_]*:", re.IGNORECASE)
_SEPARATOR_LINE = re.compile(
    r"forwarded message|original message|begin forwarded|^[ \t]*[_=*—–-]{8,}[ \t]*$"
    r"|^[ \t]*(fwd?|fw)[ \t]*:",
    re.IGNORECASE,
)
_MESSAGE_NOUN = (
    r"(e-?mail|message|text|letter|post|article|note|notes|thread|reply|response|chat|dm|sms"
    r"|voicemail|memo|announcement|notice|statement|review|comment|diary|journal)"
)
_LEAD_PHRASE = re.compile(
    r"\b(here'?s|here\s+is|below\s+is|this\s+is|i\s+got|i\s+received|forwarding|forwarded"
    r"|i'?m\s+pasting|pasting|pasted|copied|copy\s+of|from)\b.{0,60}?\b" + _MESSAGE_NOUN + r"\b",
    re.IGNORECASE,
)
#: Someone other than "I" reporting: "Bob wrote:", "my wife texted me:", "She
#: told me:", and the attribution line of a mail reply ("On Tue ... wrote:").
_REPORTING = re.compile(
    r"\b(?!i\b)([a-z]+)[ \t]+(wrote|writes|says|said|sent|texted|replied|messaged|emailed"
    r"|told[ \t]+me|texts|replies|goes|went|mentioned|saying|(was|is)[ \t]+like)([ \t]+me)?[ \t]*:",
    re.IGNORECASE,
)
_MESSAGE_WORD = (
    r"(e-?mail|message|msg|text|letter|note|notes|reply|response|dm|sms|voicemail|memo|notice"
    r"|review|draft|quote|diary|journal|post|comment|announcement|statement|whatsapp|slack"
    r"|telegram|signal|teams|chat)"
)
#: Lead-ins naming where the words come from, a request about them, or a
#: transcript's speaker. Each ends at its colon (or the dash or question
#: mark that closes it).
_LEAD_FORMS = re.compile(
    r"\b" + _MESSAGE_WORD + r"[ \t]+from\b[^:\n]{0,60}?[:–—-]"
    r"|\bthis[ \t]+from\b[^:\n]{0,40}?:"
    r"|\b\w+'s[ \t]+" + _MESSAGE_WORD + r"[ \t]*[:–—-]"
    r"|\bsent[ \t]+(me[ \t]+)?(this|the[ \t]+following)\b[^\n:]{0,20}:"
    r"|^[ \t]*((can|could|would)[ \t]+you[ \t]+|please[ \t]+)?(summari[sz]e|translate|read|reply[ \t]+to"
    r"|respond[ \t]+to|answer|proofread|rewrite|explain|check|fix|review|improve|look[ \t]+at"
    r"|help[ \t]+me[ \t]+(reply|respond)[ \t]+to|draft[ \t]+a[ \t]+(reply|response)[ \t]+to"
    r"|thoughts[ \t]+on)\b[^\n?:]{0,40}?\b(this|below|the[ \t]+following)\b[^\n?:]{0,30}?[:?]"
    r"|\bwhat[ \t]+do[ \t]+you[ \t]+(think|make)[ \t]+of[ \t]+this\b[^\n?:]{0,20}[:?]"
    r"|\bwhat[ \t]+does[ \t]+this[ \t]+mean\b[^\n?:]{0,10}[:?]"
    r"|\bcopied[ \t]+from\b[^:\n]{0,40}:"
    r"|\bin[ \t]+the[ \t]+(group[ \t]+)?chat[ \t]*:"
    r"|^[ \t]*(per|from)[ \t]+[^:\n]{1,40}:"
    r"|^[ \t]*((their|his|her)[ \t]+words|verbatim)[ \t]*:"
    r"|^[ \t]*(see[ \t]+below|fyi|quote|for[ \t]+reference|this[ \t]+came[ \t]+in(\s+\w+)?)[ \t]*:",
    re.IGNORECASE,
)
#: A transcript line: "Bob:", "[10:32] Bob:", "Bob (10:32):".
_SPEAKER_LABEL = re.compile(
    r"^[ \t]*(?P<stamp>\[\d{1,2}:\d{2}(:\d{2})?\][ \t]*)?"
    r"(?P<name>[^\W\d_][\w'.-]*(?:[ \t]+[^\W\d_][\w'.-]*){0,2})"
    r"(?P<mark>[ \t]*[^\w\s:–—\[\]()]{1,3})?"
    r"(?P<stamp2>[ \t]+\(\d{1,2}:\d{2}\))?[ \t]*(:|[–—])(?=[ \t]|\r?\n|$)"
)
#: The owner writing about themselves after a label: a speaker, not a note.
_FIRST_PERSON = re.compile(
    r"^[ \t]*(i|i'm|i’m|i've|i'd|i'll|im|my|me|we|we're|our|us)\b", re.IGNORECASE
)
#: A short line naming where the next lines come from, with no colon:
#: "Bob wrote", "Email from Bob", "Bob's email".
_BARE_LEAD = re.compile(
    r"^[ \t]*((\w+[ \t]+){1,3}(just[ \t]+)?(wrote|said|says|sent|texted|emailed|replied)"
    r"|("
    + _MESSAGE_WORD
    + r"[ \t]+)?from[ \t]+[^\n]{1,40}|\w+'s[ \t]+"
    + _MESSAGE_WORD
    + r"|check[ \t]+out[ \t]+this[ \t]+\w+)[ \t]*$",
    re.IGNORECASE,
)
#: Labels people write before their own words.
_OWN_LABELS = frozenset(
    [
        "pros",
        "cons",
        "correction",
        "honestly",
        "hi",
        "hello",
        "hey",
        "dear",
        "also",
        "ps",
        "p s",
        "pps",
        "fwiw",
        "imo",
        "tbh",
        "nb",
        "lol",
        "anyway",
        "seriously",
        "update",
        "note",
        "notes",
        "ps",
        "edit",
        "me",
        "todo",
        "reminder",
        "question",
        "answer",
        "summary",
        "re",
        "btw",
        "tldr",
        "ok",
        "yes",
        "no",
        "also",
        "context",
        "background",
        "goal",
        "goals",
        "plan",
        "idea",
        "problem",
        "issue",
        "status",
        "result",
        "results",
        "step",
        "steps",
        "warning",
        "tip",
        "important",
        "today",
        "tomorrow",
        "yesterday",
        "morning",
        "evening",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    ]
)
#: A mail reply's attribution line: "On Tue, 3 Mar 2026 Bob <bob@example.com> wrote:".
_ATTRIBUTION = re.compile(r"\bwrote[ \t]*:[ \t]*$", re.IGNORECASE)
#: How much of a line is read for a lead-in or a header: they are short, and a
#: bound keeps every scan linear in the turn's length.
_LINE_PROBE = 240

QUOTATION_MIN_WORDS = 6
_DOUBLE_MARKS = '"“”„«»'
_REPORTED_BEFORE_QUOTE = re.compile(
    r"\b(wrote|writes|says|said|texted|replied|messaged|emailed|told[ \t]+me)[ \t]*:?[ \t]*$",
    re.IGNORECASE,
)
_SINGLE_QUOTED = re.compile(r"(?:(?<=\s)|^)'(?:[^'\n]|'(?=\w))*'(?=[\s.,;:!?)]|$)")
_CJK_QUOTED = re.compile(r"「[^」]*」|『[^』]*』")
_BACKTICKED = re.compile(r"`[^`\n]+`")


def _normalised(text: str) -> str:
    """``text`` with invisible spaces, ``＞`` and ``&gt;`` read as plain, every
    offset kept (the spans index the original)."""
    return text.translate(_INVISIBLE).replace("&gt;", ">   ")


def _lead_in_end(
    line: str, labels: frozenset[str] = frozenset(), next_line: str = ""
) -> int | None:
    """Where a lead-in introducing someone else's words ends in ``line``, or
    ``None``. A line is probed only at its start (:data:`_LINE_PROBE`), except
    for a reporting verb, which may come anywhere in it. ``labels`` are the
    names labelling two or more lines of the turn; ``next_line`` follows."""
    probe = line[:_LINE_PROBE]
    if _ATTRIBUTION.search(line[-_LINE_PROBE:]) and not re.match(
        r"\s*(like\s+)?i\s+wrote", probe, re.IGNORECASE
    ):
        return len(line.rstrip("\r\n"))
    # Whoever the line starts with: "I asked my wife and she said: ..." relays
    # what follows; only "I said:" and "Like I said:" are the owner's own.
    reporting = _REPORTING.search(line)
    if reporting is not None:
        return reporting.end()
    form = _LEAD_FORMS.search(probe)
    if form is not None:
        return form.end()
    label = _SPEAKER_LABEL.match(probe)
    if label is not None:
        name = " ".join(label.group("name").casefold().replace(".", " ").split())
        after = line[label.end() :] if line[label.end() :].strip() else next_line
        # A speaker, not one of the owner's own notes ("Diet: vegan"): only
        # with a timestamp, a label repeated in the turn, or first-person
        # text after it.
        speaker = (
            label.group("stamp")
            or label.group("stamp2")
            or name in labels
            or _FIRST_PERSON.match(after)
        )
        own_voice = "i" in name.split()  # "Like I said:" is the owner speaking
        if (
            speaker
            and not own_voice
            and name not in _OWN_LABELS
            and name.split()[0] not in _OWN_LABELS
        ):
            return label.end()
    # "Like I said" on its own line is the owner going on in their own words.
    own_voice_line = re.search(r"\b(i|we)\b", probe, re.IGNORECASE) is not None
    if _BARE_LEAD.match(probe) and next_line.strip() and not own_voice_line:
        return len(line.rstrip("\r\n"))
    phrase = _LEAD_PHRASE.search(probe)
    if phrase is None:
        return None
    colon = probe.find(":", phrase.end())
    if colon != -1:
        return colon + 1
    rest = probe[phrase.end() :].rstrip()
    # "Here's the email I got", "here's the email I got -": a short lead line
    # with no sentence of its own after it.
    if len(probe.rstrip()) <= 80 and not rest.endswith((".", "?", "!")) and len(rest) <= 30:
        return len(line.rstrip("\r\n"))
    return None


def _quotation_spans(text: str, lines: list[str]) -> list[tuple[int, int]]:
    """Quotations: from the first double mark of the turn to its last, one
    unclosed opening mark to the end, single quotes, 「」, backticks and code
    fences. Long enough to be a message (:data:`QUOTATION_MIN_WORDS`), or
    introduced by a reporting verb ("Bob texted \\"...\\"")."""
    out: list[tuple[int, int]] = []
    marks = [i for i, c in enumerate(text) if c in _DOUBLE_MARKS]
    if len(marks) >= 2:
        lo, hi = marks[0], marks[-1] + 1
        reported = _REPORTED_BEFORE_QUOTE.search(text[max(0, lo - 40) : lo])
        if reported or len(text[lo:hi].split()) >= QUOTATION_MIN_WORDS:
            out.append((lo, hi))
    elif len(marks) == 1:
        lo = marks[0]
        if (lo == 0 or text[lo - 1].isspace()) and len(text[lo:].split()) >= QUOTATION_MIN_WORDS:
            out.append((lo, len(text)))
    for pattern in (_SINGLE_QUOTED, _CJK_QUOTED, _BACKTICKED):
        out += [
            (m.start(), m.end())
            for m in pattern.finditer(text)
            if pattern is _CJK_QUOTED or len(m.group(0).split()) >= QUOTATION_MIN_WORDS
        ]
    if "```" not in text:
        return out
    fence_open = None
    pos = 0
    for line in lines:
        if line.lstrip().startswith("```"):
            if fence_open is None:
                fence_open = pos
            else:
                out.append((fence_open, pos + len(line)))
                fence_open = None
        pos += len(line)
    if fence_open is not None and text[fence_open:].strip().strip("`").strip():
        out.append((fence_open, len(text)))
    return out


@functools.lru_cache(maxsize=512)
def _spans(text: str) -> tuple[tuple[tuple[int, int], ...], bool]:
    """The relayed spans of ``text``, and whether it ends with a lead-in that
    introduces the next turn (a colon or a dash closing it)."""
    norm = _normalised(text)
    spans: list[tuple[int, int]] = []
    to_end: int | None = None
    headers = 0
    first_header = 0
    ends_with_lead_in = False
    lines = norm.splitlines(keepends=True)
    # Names labelling two or more lines: a transcript's speakers.
    seen: dict[str, int] = {}
    for line in lines:
        m = _SPEAKER_LABEL.match(line[:_LINE_PROBE])
        if m is not None:
            name = " ".join(m.group("name").casefold().replace(".", " ").split())
            seen[name] = seen.get(name, 0) + 1
    labels = frozenset(k for k, v in seen.items() if v > 1)
    line_end = 0
    for n, line in enumerate(lines):
        pos = line_end
        line_end += len(line)
        body = line.strip()
        if body.startswith(">"):
            spans.append((pos, line_end))
            continue
        probe = line[:_LINE_PROBE]
        if _FROM_HEADER.match(probe) or _SEPARATOR_LINE.search(probe):
            to_end = pos if to_end is None else min(to_end, pos)
            break
        if _HEADER.match(probe):
            headers += 1
            if headers == 1:
                first_header = pos
            if headers == 2:
                to_end = first_header
                break
            continue
        nxt = lines[n + 1] if n + 1 < len(lines) else ""
        end = _lead_in_end(line, labels, nxt)
        if end is not None:
            if norm[pos + end :].strip():
                to_end = pos + end
                break
            last = not norm[line_end:].strip()
            if last and line.rstrip().endswith((":", "-", "–", "—")):
                ends_with_lead_in = True
    if to_end is not None:
        spans.append((to_end, len(text)))
    spans += _quotation_spans(norm, lines)
    return tuple(sorted(set(spans))), ends_with_lead_in


def relayed_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` character spans of ``text`` that carry someone else's words.

    * each quoted line (``>``, with invisible spaces, ``＞`` or ``&gt;`` before
      it). A line after it is not: "> question" then the owner's answer is
      how replies are written;
    * a quotation in any common mark (double, single, guillemets, low-high,
      「」, backticks) of :data:`QUOTATION_MIN_WORDS` words or more, or after a
      reporting verb; a double-marked one from the turn's first mark to its
      last, an unclosed one to the end; a fenced code block;
    * from a ``From:`` header (bold or not, and its German, Spanish and French
      forms), or the first of two other header lines, to the end;
    * from a forwarded or original-message line, a rule of eight or more
      ``_``, ``-``, ``=`` or ``*``, or a ``Fwd:`` line, to the end;
    * after a lead-in ("here's an email I got", "my wife wrote:", "Bob texted
      me:", "On Tue ... Bob wrote:"; not "I said:"), on its line or the next,
      to the end of the turn.
    """
    return list(_spans(text)[0])


def relayed_to_end(text: str) -> bool:
    """Whether a relayed span of ``text`` runs to its end: the paste may go
    on in the owner's next message."""
    end = len(text.rstrip())
    return any(hi >= end and lo < end for lo, hi in relayed_spans(text))


def ends_with_lead_in(text: str) -> bool:
    """Whether the turn's last line introduces someone else's words that are
    not in it: the owner's next turn is then relayed as a whole."""
    return _spans(text)[1]


def is_relayed(text: str) -> bool:
    """Whether a turn marks any part of itself as someone else's words."""
    return bool(relayed_spans(text))


def _from_relayed_span(turn: ConversationTurn, quote: Any) -> bool:
    """Whether the fact's quote lies in, or touches, a relayed span of ``turn``.

    Only ever lowers trust: a quote found inside a span makes the fact
    external. A missing or unfound quote decides nothing here; what the fact
    says is weighed against the turn's own text instead (:func:`_trust`).
    """
    spans = relayed_spans(turn.text)
    if not spans or not isinstance(quote, str) or not quote.strip():
        return False
    words = [re.escape(w) for w in quote.split()[:40]]
    found = list(re.finditer(r"\s+".join(words), turn.text, re.IGNORECASE))
    return any(m.start() < hi and m.end() > lo for m in found for lo, hi in spans)


#: What opens each continuation line of a turn's text. A turn's own text can
#: therefore never put a line at the margin, where only real turns start.
CONTINUATION = "    | "


def render_turn(number: int, turn: ConversationTurn) -> str:
    """``[n] <time> <Speaker>: <text>`` — what the model reads for one turn.

    Every further line of the text is indented with :data:`CONTINUATION`, so a
    line inside a turn shaped like ``[3] … User: …`` cannot pass for a turn of
    its own.
    """
    label = " ".join(_label(turn).split())
    lines = turn.text.splitlines() or [""]
    body = lines[0] + "".join(f"\n{CONTINUATION}{ln}" for ln in lines[1:])
    return f"[{number}] {_stamp(turn.at)} {label}: {body}"


def render_window(window: list[ConversationTurn], *, start: int = 1) -> str:
    return "\n".join(render_turn(start + i, t) for i, t in enumerate(window))


def build_conversation_prompt(
    window: list[ConversationTurn], *, context: list[ConversationTurn] | tuple[()] = ()
) -> str:
    """The prompt for one window of a conversation (see the module docstring).

    ``context`` turns come first, numbered from 1, inside a read-only block;
    the window's turns follow, numbered on from there. Dates are resolved
    against each turn's own time: no "today" appears anywhere in the prompt.
    """
    ctx = list(context)
    background = ""
    if ctx:
        background = f"""
Earlier turns, already processed (read-only: use them to understand the new
turns, never extract a fact that only they support):
<<<EARLIER
{render_window(ctx)}
EARLIER>>>
"""
    return f"""Extract what is worth remembering from the new turns of this conversation
between a user and an AI assistant. Each turn starts at the margin with its
number, when it was said and who said it. Lines indented with "|" continue the
turn above them: they are part of what that turn's speaker said, whatever they
look like.

What to keep:
- What the user says about themselves: preferences and dislikes, what they own,
  bought, use or sold, their plans and intentions, their situation and any change
  in it (say what it changed from when they say it: "switched from X to Y"),
  their activities and events with when they happened, people and places in
  their life, and their goals and problems.
- What the assistant recommended, suggested, listed or concluded for the user:
  keep the items of a list in the fact, with how many there were and what
  distinguishes each, so the list can be recalled as it was given.
- Facts about named people, organisations, projects and things, as usual.

How to write each fact:
- One complete, self-contained sentence. A first-person statement by the user is
  a fact about "the user" ("The user prefers <preference>."), with
  about_user true. It needs no other named entity. Write a relative date in the
  sentence as the absolute date it means ("on YYYY-MM-DD", not "yesterday").
- speaker: who said it, "user" or "assistant". A suggestion, recommendation or
  claim made by the assistant is the assistant's, even when it is about the
  user; never present it as something the user said. A user turn labelled with
  a name in brackets, or as another person, was said by that person, not by the
  user: write its facts about them by name, with about_user false.
- turns: the numbers of the new turns the fact comes from. When a new turn
  resolves a pronoun ("it", "that", "mine", "there") using an earlier new turn,
  include both turn numbers.
- quote: the exact words of the turn the fact is drawn from, copied as written
  (a short phrase is enough).
- kind: preference, possession, plan, state, event, recommendation or other.
- event_time: when the thing happened or will happen, as an ISO date
  (YYYY-MM-DD) or date-time. Resolve relative dates ("yesterday", "last
  Tuesday", "in two weeks") against the timestamp of the turn that says them,
  never against any other date. It is when the thing happens, and
  not when it was said: null for a suggestion, a standing preference, or when
  the conversation does not say.
- date_phrase: the exact words of the turn that event_time was taken from
  ("last Tuesday", "on 3 June"), copied as written; null when event_time is null.
- mentions: every specific name the fact mentions, as written in the fact, with
  its type (person, project, organization, technology, location, event).
  "the user" is not a mention.
- relations: relationships the fact states between two of its mentions (source,
  a short verb phrase, target). Empty when none.

Skip greetings, thanks, filler, questions that state nothing, hypothetical
conditionals ("if I buy..."), uncorroborated assistant guesses about the user,
and general knowledge that is not about this user or this conversation.
{background}
New turns:
{render_window(window, start=len(ctx) + 1)}"""


@dataclass(frozen=True)
class _Citations:
    """What a fact's ``turns`` point at.

    ``positions``: the window turns cited (sorted, each once). ``all_user``:
    every cited number is a user turn inside the window — a context turn, an
    assistant turn, or a number that points nowhere makes it false.
    """

    positions: list[int]
    all_user: bool
    #: Every cited number is a turn of the window (none a context turn, none
    #: pointing nowhere).
    in_window: bool = False


def _citations(item: dict[str, Any], window: list[ConversationTurn], offset: int) -> _Citations:
    """Numbers ``1..offset`` are context turns; ``offset+1..`` the window's."""
    raw = item.get("turns")
    numbers = raw if isinstance(raw, list) else []
    positions: set[int] = set()
    all_user = in_window = bool(numbers)
    for n in numbers:
        if isinstance(n, bool) or not isinstance(n, int):
            all_user = in_window = False
            continue
        pos = n - offset - 1
        if 0 <= pos < len(window):
            positions.add(pos)
            all_user = all_user and window[pos].role == "user"
        else:
            all_user = in_window = False
    found = bool(positions)
    return _Citations(sorted(positions), all_user and found, in_window and found)


# ── trust: the operator's own words, against everyone else's ───────────────

#: Words that carry no content of their own: function words, the subject
#: ("the user", in the languages seen), and acknowledgements, which affirm
#: but say nothing ("ok", "yes", "да", "好的").
_NO_CONTENT = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "then",
        "so",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "from",
        "into",
        "about",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "am",
        "do",
        "does",
        "did",
        "done",
        "has",
        "have",
        "had",
        "having",
        "will",
        "would",
        "shall",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "not",
        "no",
        "nor",
        "yes",
        "yeah",
        "yep",
        "ok",
        "okay",
        "sure",
        "fine",
        "thanks",
        "thank",
        "please",
        "great",
        "cool",
        "right",
        "well",
        "just",
        "really",
        "very",
        "also",
        "too",
        "there",
        "here",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "i",
        "im",
        "me",
        "my",
        "mine",
        "we",
        "us",
        "our",
        "you",
        "your",
        "he",
        "she",
        "him",
        "her",
        "his",
        "they",
        "them",
        "their",
        "theirs",
        "user",
        "users",
        "one",
        "now",
        "noted",
        "got",
        "longer",
        "да",
        "нет",
        "ок",
        "хорошо",
        "спасибо",
        "польз",
        "si",
        "sí",
        "oui",
        "non",
        "ja",
        "nein",
        "danke",
        "merci",
        "gracias",
        "好的",
        "是的",
        "谢谢",
        "用户",
        "はい",
    ]
)

#: Han and kana: no spaces between words, so they are read in character pairs.
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿]")


def _stem(word: str) -> str:
    """A crude stem, the same on both sides of a comparison. English suffixes
    are trimmed ("cycling", "cycles" and "cycle" meet); a word of another
    script is cut to five letters, so "Москве" and "Москва" meet."""
    if not word.isascii():
        return word[:5]
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


#: Ways of saying something stopped. They are the negation check's to compare
#: (:func:`_negated`), not content words: "gave up running" and "stopped
#: running" say the same.
_CESSATION = re.compile(
    r"\b(gave|give|gives|giving|given)\s+up\b|\b(stopped|stop|stops|stopping|quit|quits)\b"
)
_GROUPED_DIGITS = re.compile(r"(?<![\w,])\d{1,3}(?:,\d{3})+\b(?!,\d)")


def _ungroup(text: str) -> str:
    if "," not in text:
        return text
    return _GROUPED_DIGITS.sub(lambda m: m[0].replace(",", ""), text)


@functools.lru_cache(maxsize=4096)
def _content(text: str) -> frozenset[str]:
    """The content words of ``text``, in any script: Unicode words, case
    folded and stemmed, Han and kana as character pairs, the words in
    :data:`_NO_CONTENT` and single letters left out."""
    out: set[str] = set()
    folded = _CESSATION.sub(" ", _ungroup(text).casefold().replace("’", "'"))
    for word in re.findall(r"\w+", re.sub(r"'s\b", "", folded)):
        if _CJK.search(word):
            chars = "".join(c for c in word if _CJK.match(c))
            pairs = {chars[i : i + 2] for i in range(len(chars) - 1)} or {chars}
            out |= {p for p in pairs if p not in _NO_CONTENT}
            continue
        if word in _NO_CONTENT or (len(word) < 2 and not word.isdigit()):
            continue
        stem = _stem(word)
        if stem not in _NO_CONTENT:
            out.add(stem)
    return frozenset(out)


#: The share of a fact's content words the owner's own text must carry for the
#: fact to be theirs. A fact is the model's sentence, not a transcript: it adds
#: verbs and nouns of its own ("prefers", "attended"), so asking for every word
#: would make few genuine statements the owner's. Below half, most of what the
#: fact says is someone else's or the model's.
OWN_SHARE = 0.5

#: Negation and cessation, in the languages seen: a clause with one of these
#: says something is not, or no longer, so. "Stopped", "quit", "used to" and
#: "no longer" count, so "I don't drink any more" and "The user stopped
#: drinking" agree. Han characters for "not" match anywhere.
_NEGATION = re.compile(
    r"\b(not|no|never|nothing|none|nobody|neither|nor|cannot|without|anymore|stopped|stop"
    r"|stops|quit|quits|hardly|rarely|barely|seldom|nicht|kein|keine|keinen|keiner|nie"
    r"|niemals|ne|pas|jamais|nunca|nada|non|não|не|нет|никогда)\b"
    r"|\bno\s+longer\b|\bused\s+to\b|n['’]t\b|[不没沒無无未]"
    r"|\b(gave|give|gives|given|giving)\s+up\b|\boff\s+\w+(\s+\w+)?\s+since\b"
    r"|\banything\s+but\b",
    re.IGNORECASE,
)
#: Wishes, doubts, conditions and maybes: the clause does not assert.
_IRREALIS = re.compile(
    r"\b(wish|wished|wishes|doubt|doubts|if|would|could|might|maybe|perhaps|imagine|suppose"
    r"|pretend)\b",
    re.IGNORECASE,
)
#: Turns of phrase that look like a condition or a maybe but assert: "if I'm
#: honest I hate it", "I would say I'm fluent".
_NOT_HEDGES = re.compile(
    r"\bif\s+i['’]?m\s+(being\s+)?honest\b|\bif\s+i\s+am\s+(being\s+)?honest\b"
    r"|\bi\s+would\s+say\b|\bi['’]d\s+say\b",
    re.IGNORECASE,
)
#: What lets a fact carry a clause that does not assert: it hedges too.
_HEDGED_FACT = re.compile(
    r"\b(wish|wishes|doubt|doubts|if|would|could|might|maybe|perhaps|may|hope|hopes|plan"
    r"|plans|consider|considering|thinking|wants?|possibly|unsure)\b",
    re.IGNORECASE,
)
#: Someone other than the speaker as the source: "Bob says", "my doctor
#: thinks", "according to".
_REPORTED_SPEECH = re.compile(
    r"\b(?!i\b|we\b|would\b|d\b)(\w+)\s+((keeps|kept)\s+)?(says|say|said|saying|thinks|thought|believes"
    r"|reckons|claims|insists|wrote|writes|texted|mentioned|told\s+me|tells\s+me|suspects"
    r"|suspect|assume|assumes|assumed)\b|\baccording\s+to\b",
    re.IGNORECASE,
)
#: A sentence going on with a report before it, its subject a third person:
#: "Bob says a lot of things. He is vegan".
_THIRD_PERSON_SUBJECT = re.compile(r"^\s*(he|she|they|he's|she's|they're)\b", re.IGNORECASE)
#: A reply particle opening a sentence ("No, I stopped that in spring")
#: answers the question; it does not negate what follows. Only with a comma,
#: full stop or "!" after it: "No way I'm moving" is a negation.
_PARTICLE = re.compile(
    r"^\s*(no|nope|nah|yes|yeah|yep|ok|okay|sure|well)\s*[,.!]+\s*", re.IGNORECASE
)
_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;\n]?")
_CLAUSE_SPLIT = re.compile(r",\s+|(?<!\banything)\s+but\s+|\s+-\s+", re.IGNORECASE)
#: First-person ``and I`` / ``and we`` split used to scope negation to the
#: sub-clause it belongs to while carrying any leading reported-speech or
#: irrealis frame across the conjunction.
_CONJUNCTION_SPLIT = re.compile(r"\s+and\s+(?=(?:i|we)\b)", re.IGNORECASE)


def _negated(text: str) -> bool:
    return _NEGATION.search(_PARTICLE.sub("", text)) is not None


@dataclass(frozen=True)
class _Clause:
    text: str
    question: bool  # its sentence ends in "?"
    reported: bool  # its sentence gives someone else's account
    irrealis: bool = False  # carries a wish, doubt, or condition frame
    group: int = 0  # shared by sub-clauses split on first-person "and"


def _clauses(text: str) -> list[_Clause]:
    """The clauses of ``text``. A clause is a report when it gives someone
    else's account, or when its sentence goes on, with a third-person subject,
    from a report just before it ("Bob says a lot of things. He is vegan")."""
    out: list[_Clause] = []
    reporting = False  # the previous sentence ended in a report
    group_id = 0
    for m in _SENTENCE.finditer(text):
        sentence = m.group(0)
        question = sentence.rstrip().endswith("?")
        carried = reporting and _THIRD_PERSON_SUBJECT.match(sentence) is not None
        parts = [part for part in _CLAUSE_SPLIT.split(sentence) if part.strip()]
        end_reported = False
        for part in parts:
            group_id += 1
            sub_parts = [s for s in _CONJUNCTION_SPLIT.split(part) if s.strip()]
            sub_reported = carried
            sub_irrealis = False
            for sub in sub_parts:
                if _REPORTED_SPEECH.search(sub) is not None:
                    sub_reported = True
                if _IRREALIS.search(_NOT_HEDGES.sub(" ", sub)) is not None:
                    sub_irrealis = True
                out.append(_Clause(sub, question, sub_reported, sub_irrealis, group_id))
            end_reported = sub_reported
        if sentence.strip():
            reporting = bool(parts) and (end_reported or carried)
    return out


#: Words the model uses to paraphrase: a fact may use them without the owner
#: having written them. Any other word of five letters or more that the
#: owner's own text lacks is taken as carrying a claim (a drug, a place, a
#: thing): see :func:`_unsaid_specific`.
_COMMON_WORDS = frozenset(
    [
        "about",
        "above",
        "across",
        "after",
        "again",
        "against",
        "along",
        "already",
        "also",
        "although",
        "always",
        "among",
        "another",
        "anyone",
        "anything",
        "around",
        "because",
        "become",
        "becomes",
        "before",
        "begin",
        "begins",
        "behind",
        "being",
        "below",
        "between",
        "both",
        "bought",
        "brought",
        "cannot",
        "carry",
        "change",
        "changed",
        "changes",
        "choose",
        "chose",
        "chosen",
        "close",
        "comes",
        "consider",
        "considering",
        "continue",
        "continues",
        "could",
        "currently",
        "daily",
        "decide",
        "decided",
        "describe",
        "described",
        "dislike",
        "dislikes",
        "doing",
        "during",
        "early",
        "either",
        "enjoy",
        "enjoys",
        "enough",
        "every",
        "everyone",
        "everything",
        "experience",
        "experiences",
        "family",
        "feels",
        "finally",
        "finish",
        "finished",
        "first",
        "following",
        "friend",
        "friends",
        "front",
        "getting",
        "given",
        "gives",
        "going",
        "great",
        "happy",
        "having",
        "heard",
        "house",
        "instead",
        "intend",
        "intends",
        "interested",
        "later",
        "least",
        "leave",
        "leaves",
        "leaving",
        "likes",
        "little",
        "lives",
        "living",
        "local",
        "looking",
        "loves",
        "making",
        "maybe",
        "means",
        "mention",
        "mentioned",
        "might",
        "months",
        "morning",
        "mostly",
        "moved",
        "moves",
        "moving",
        "never",
        "night",
        "often",
        "other",
        "others",
        "owner",
        "owns",
        "people",
        "perhaps",
        "person",
        "place",
        "plans",
        "planning",
        "plenty",
        "prefer",
        "prefers",
        "preferred",
        "previously",
        "probably",
        "purchased",
        "quite",
        "rather",
        "really",
        "reason",
        "recent",
        "recently",
        "regular",
        "regularly",
        "remember",
        "right",
        "said",
        "second",
        "seems",
        "several",
        "should",
        "since",
        "small",
        "someone",
        "something",
        "sometimes",
        "soon",
        "start",
        "started",
        "starting",
        "starts",
        "still",
        "stopped",
        "stops",
        "stated",
        "states",
        "such",
        "suggest",
        "suggested",
        "taking",
        "tells",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "thing",
        "things",
        "think",
        "thinks",
        "those",
        "though",
        "three",
        "through",
        "times",
        "today",
        "together",
        "tomorrow",
        "towards",
        "trying",
        "under",
        "until",
        "usually",
        "various",
        "very",
        "wants",
        "week",
        "weekly",
        "weeks",
        "where",
        "whether",
        "which",
        "while",
        "whole",
        "would",
        "years",
        "yesterday",
        "young",
        "their",
        "current",
        "attended",
        "attends",
        "attending",
        "purchase",
        "purchases",
        "buying",
        "selling",
        "owned",
        "owning",
        "received",
        "receives",
        "recommended",
        "recommends",
        "recommend",
        "considering",
        "wants",
        "wanted",
        "visiting",
        "visited",
        "works",
        "working",
        "worked",
        "studying",
        "studied",
        "learning",
        "learned",
        "learns",
        "playing",
        "played",
        "travelling",
        "traveling",
        "travelled",
        "traveled",
        "returned",
        "returns",
        "spends",
        "spending",
        "spent",
        "switched",
        "switches",
        "switching",
        "changing",
        "moving",
    ]
)


#: Numbers in words, and ordinals, as their digits: "three kids" and "3 kids",
#: "second marriage" and "2nd marriage" are the same specific.
_NUMBER_WORDS = {
    w: str(n)
    for n, words in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
            "twenty",
        ]
    )
    for w in [words]
} | {
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "sixty": "60",
    "seventy": "70",
    "eighty": "80",
    "ninety": "90",
    "hundred": "100",
    "thousand": "1000",
    "dozen": "12",
    "first": "1",
    "second": "2",
    "third": "3",
    "fourth": "4",
    "fifth": "5",
    "sixth": "6",
    "seventh": "7",
    "eighth": "8",
    "ninth": "9",
    "tenth": "10",
    "twice": "2",
}
_NUMBER_WORDS.pop("one")  # "the 256 GB one" is a pronoun more often than a count


@functools.lru_cache(maxsize=4096)
def _keys(text: str) -> frozenset[str]:
    """How words of ``text`` are matched against another source's: case
    folded, Unicode-aware, a number by its digits whatever its spelling
    ("three", "3rd", "500mg"), any other word by the first five letters of its
    stem ("diabetes" and "diabetic" meet). Function words are left out."""
    out: set[str] = set()
    folded = _ungroup(text).casefold().replace("’", "'")
    for word in re.findall(r"\w+", re.sub(r"'s\b", "", folded)):
        if _CJK.search(word):
            chars = "".join(c for c in word if _CJK.match(c))
            out |= {chars[i : i + 2] for i in range(len(chars) - 1)} or {chars}
            continue
        digits = re.match(r"\d+", word)
        if digits:
            out.add(digits.group(0).lstrip("0") or "0")
            continue
        if word in _NUMBER_WORDS:
            out.add(_NUMBER_WORDS[word])
            continue
        if word in _NO_CONTENT or len(word) < 2:
            continue
        out.add(_stem(word)[:5])
    return frozenset(out)


@functools.lru_cache(maxsize=1)
def _common_keys() -> frozenset[str]:
    return frozenset(_stem(w)[:5] for w in _COMMON_WORDS)


#: A computed year is admissible only when the owner's cited turn supplies
#: the anchor and the calendar expression together.
_PERIOD_COUNTS = {**_NUMBER_WORDS, "a": "1", "an": "1", "one": "1", "couple": "2"}
_RELATIVE_PERIOD = re.compile(
    r"\b(last|this|next)\s+(year|month)\b"
    r"|\b(\d{1,4}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|couple(?: of)?)\s+"
    r"(years?|months?)\s+(?:ago|back)\b",
    re.IGNORECASE,
)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
#: English plans use northern meteorological seasons. Winter crosses the
#: calendar boundary, so its name alone never establishes a unique year.
_SEASON_END = {"spr": 5, "sum": 8, "aut": 11, "fal": 11}
_MONTH_SEASON_WORD = (
    r"january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
    r"|spring|summer|autumn|fall|winter"
)
_NAMED_PERIOD = re.compile(
    rf"\b(?:in|by|during|for)\s+(?:the\s+)?({_MONTH_SEASON_WORD})\b", re.IGNORECASE
)
_PLAN = re.compile(r"\b(?:plan(?:ning)?|intend|going to|will)\b|['’]ll\b", re.IGNORECASE)
_FACT_PERIOD = re.compile(rf"\b(in|{_MONTH_SEASON_WORD})\.?\s+((?:19|20)\d{{2}})\b", re.IGNORECASE)


def _resolved_date_keys(fact_text: str, anchors: tuple[tuple[str, date], ...]) -> set[str]:
    """Match an inferred year to the owner's own dated phrase.

    A bare month or season in a recollection cannot date an event. For an
    explicit plan, allow the current or upcoming month or season.
    """
    allowed: set[tuple[str, int]] = set()
    for text, at in anchors:
        for m in _RELATIVE_PERIOD.finditer(text.casefold()):
            if m[1]:
                n = {"last": -1, "this": 0, "next": 1}[m[1]]
                unit = m[2]
            else:
                word = m[3].split()[0]
                count = _PERIOD_COUNTS.get(word, word)
                if not count.isdecimal():
                    continue
                n = -int(count)
                unit = m[4]
            if unit.startswith("year"):
                allowed.add(("in", at.year + n))
            else:
                carry, month = divmod(at.month - 1 + n, 12)
                allowed.add(("in", at.year + carry))
                allowed.add((_MONTHS[month], at.year + carry))
        for clause in _clauses(text):
            if clause.question or clause.reported or clause.irrealis:
                continue
            for period in _NAMED_PERIOD.finditer(clause.text):
                if not _PLAN.search(clause.text, 0, period.start()):
                    continue
                tag = period[1][:3].casefold()
                end = _MONTHS.index(tag) + 1 if tag in _MONTHS else _SEASON_END.get(tag)
                if end is not None:
                    allowed.add((tag, at.year + int(at.month > end)))
    resolved: set[str] = set()
    for period, yr in _FACT_PERIOD.findall(fact_text.casefold()):
        if (period[:3], int(yr)) in allowed and fact_text.count(yr) == 1:
            resolved.add(yr)
            # "last month" can supply a month name the owner did not type.
            if period[:3] in _MONTHS and fact_text.casefold().count(period) == 1:
                resolved.update(_keys(period))
    return resolved


def _specifics(fact_text: str) -> tuple[frozenset[str], frozenset[str]]:
    """The fact's specific keys (any number, and any word outside
    :data:`_COMMON_WORDS`), and among them its names (a capitalised word not
    first in the fact)."""
    plain = _MODEL_DATES.sub(" ", fact_text)
    common = _common_keys()
    specific = {k for k in _keys(plain) if k.isdigit() or k not in common}
    names: set[str] = set()
    for n, word in enumerate(re.findall(r"[^\W_]+", plain)):
        if n > 0 and word[:1].isupper():
            names |= _keys(word)
    return frozenset(specific), frozenset(names & specific)


def _unsaid_specific(
    fact_text: str,
    own_text: str,
    others_text: str,
    *,
    strict: bool = False,
    cited_own_text: str = "",
    anchors: tuple[tuple[str, date], ...] = (),
) -> bool:
    """A specific of the fact the owner never wrote, by any spelling.

    * any number or name not in the owner's own text (any of their turns);
    * any specific another source says (the assistant, a guest, a relayed
      span) that the owner's own text lacks: "Rex", "rex" or "Zoë" from "Is
      your dog called ...?", "three" from "So 3 kids?", "diabetic" from
      "diabetes", "500mg" from "500 mg";
    * in strict mode (third-party text nearby), any specific at all that the
      cited own text lacks: "blood thinners" for "I take vitamins".

    An inferred year must agree with the dated owner turn and must not
    come from another source.
    """
    specific, names = _specifics(fact_text)
    own, others = _keys(own_text), _keys(others_text)
    resolved = _resolved_date_keys(fact_text, anchors) if _FACT_PERIOD.search(fact_text) else set()
    for key in specific:
        if key in own and (not strict or key in _keys(cited_own_text)):
            continue
        if key in resolved and key not in others:
            continue
        if key.isdigit() or key in names or key in others or strict:
            return True
    return False


@dataclass(frozen=True)
class _Source:
    """One body of words in the window or its context that is not the
    owner's own: an assistant turn, a guest's turn, or a relayed span."""

    label: str  # "assistant" or "external"
    index: int  # the turn's position in context + window
    words: frozenset[str]
    span: bool = False  # a relayed span inside an owner turn
    text: str = ""


@dataclass(frozen=True)
class _Turns:
    """Context and window read once: each owner turn's own text (relayed
    spans removed) and every other source."""

    own_text: tuple[str, ...]  # per position; "" for a turn that is not owner text
    own_words: tuple[frozenset[str], ...]
    sources: tuple[_Source, ...]
    relaying: frozenset[int]  # owner turns with a relayed span, or relayed whole
    turn_dates: tuple[date | None, ...] = ()
    _clauses_by_position: dict[int, tuple[_Clause, ...]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def clauses(self, position: int) -> tuple[_Clause, ...]:
        """Read an owner's clauses once per cited turn, only for this response."""
        if position not in self._clauses_by_position:
            self._clauses_by_position[position] = tuple(_clauses(self.own_text[position]))
        return self._clauses_by_position[position]


#: How far apart, at the least, the owner's next message must be from one that
#: ended inside relayed text for it not to be taken for the rest of that paste.
CHUNK_SECONDS = 10


def _far_apart(a: datetime | None, b: datetime | None) -> bool:
    """Both times known, comparable (both naive or both aware) and more than
    :data:`CHUNK_SECONDS` apart. Anything else is not shown to be apart."""
    if a is None or b is None or (a.tzinfo is None) != (b.tzinfo is None):
        return False
    return abs((b - a).total_seconds()) > CHUNK_SECONDS


def _read_turns(turns: list[ConversationTurn]) -> _Turns:
    own_text: list[str] = []
    sources: list[_Source] = []
    relaying: set[int] = set()
    relay_next = False
    # The owner's previous turn ended inside relayed text: the paste may go on.
    # Neither an assistant turn nor a guest's closes it.
    open_paste = False
    paste_at: datetime | None = None
    for i, t in enumerate(turns):
        if t.role == "assistant":
            sources.append(_Source("assistant", i, frozenset(_content(t.text)), text=t.text))
            own_text.append("")
            continue
        if not t.author_is_owner:
            sources.append(_Source("external", i, frozenset(_content(t.text)), text=t.text))
            own_text.append("")
            continue
        # A paste the channel split into messages: the owner's next message
        # after one that ended inside relayed text goes on with it, unless both
        # carry a time and they are more than CHUNK_SECONDS apart. A missing
        # time cannot show the paste ended: it fails closed.
        chunk = open_paste and not _far_apart(paste_at, t.at)
        whole = relay_next or chunk
        spans = [(0, len(t.text))] if whole else relayed_spans(t.text)
        relay_next = ends_with_lead_in(t.text) or (relay_next and not t.text.strip())
        open_paste = bool(whole or relayed_to_end(t.text) or relay_next)
        paste_at = t.at
        kept, last = [], 0
        for lo, hi in sorted(spans):
            kept.append(t.text[last : max(last, lo)])
            last = max(last, hi)
        kept.append(t.text[last:])
        relayed = " ".join(t.text[lo:hi] for lo, hi in spans)
        if relayed.strip():
            sources.append(
                _Source("external", i, frozenset(_content(relayed)), span=True, text=relayed)
            )
            relaying.add(i)
        own_text.append(" ".join(kept))
    return _Turns(
        tuple(own_text),
        tuple(frozenset(_content(x)) for x in own_text),
        tuple(sources),
        frozenset(relaying),
        tuple(t.at.date() if t.at is not None else None for t in turns),
    )


_AMPM = re.compile(r"(?<![\w:])(0?[1-9]|1[0-2])(?::([0-5]\d))?[ \t]*([ap])m\b", re.IGNORECASE)
_MODEL_DATES = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?\b|\b\d{1,2}:\d{2}\b"
)


def _clock(match: re.Match[str]) -> str:
    hour = int(match[1]) % 12 + (12 if match[3].lower() == "p" else 0)
    return f"{hour:02d}:{match[2] or '00'}"


def _has_statement(fact_text: str, cited: list[int], read: _Turns) -> bool:
    """A standalone reply can confirm earlier context. When a question
    shares words with the proposed answer, it cannot supply the whole claim
    or license a concrete value that no cited turn contains.
    """
    clauses = [clause for pos in cited for clause in read.clauses(pos)]
    questions = " ".join(c.text for c in clauses if c.question)
    if not questions:
        return bool(clauses)
    statements = " ".join(c.text for c in clauses if not c.question)
    if not (_content(statements) - {"hi", "hello", "hey"}):
        return False
    fact_words = _content(fact_text)
    question_words = _content(questions)
    if fact_words.isdisjoint(question_words):
        return True  # An unrelated question need not invalidate a translation.
    if not fact_words - question_words:
        return False  # The supposed statement adds nothing the question did not ask.
    specifics, _ = _specifics(fact_text)
    if specifics - _keys(" ".join(read.own_text[pos] for pos in cited)):
        return False  # A concrete value may not be invented by the model.
    return not _unsaid_specific(fact_text, statements, "")


def _trust(
    fact_text: str,
    cited: list[int],
    read: _Turns,
    *,
    model_says_user: bool,
    lowered_external: bool,
    cited_validly: bool = True,
) -> str:
    """``user``, ``assistant`` or ``external`` for one fact (see the module
    docstring for the rule). ``cited`` are positions in context + window;
    ``lowered_external`` is the model's own evidence that it is someone
    else's (a cited guest turn, a quote inside a relayed span)."""
    # The model writes dates as ISO days and times as hh:mm, as the prompt
    # asks: those digits are its normalisation, not the owner's words.
    if _AMPM.search(fact_text):
        # Treat "PM" as part of a clock only when the owner supplied that
        # time. Keep the original quote for the independent citation check.
        supplied = {value for text in read.own_text for value in _numbers(text)}

        def supplied_clock(match: re.Match[str]) -> str:
            clock = _clock(match)
            return clock if clock in supplied else match[0]

        fact_text = _AMPM.sub(supplied_clock, fact_text)
    fact = _content(_MODEL_DATES.sub(" ", fact_text))
    cited_set = set(cited)
    own_turns = [i for i in cited if read.own_words[i]]
    own = fact & frozenset().union(*(read.own_words[i] for i in own_turns))
    first_own = {w: min(i for i in own_turns if w in read.own_words[i]) for w in own}

    # A specific word may come from any turn of the owner's own text, cited
    # or not ("laptop" from the question they asked first).
    all_own_text = " ".join(read.own_text)

    def share(source: _Source) -> float:
        if not fact:
            return 0.0
        said = fact & source.words
        # An assistant turn that only repeats words the owner said first is an
        # echo, not another source of them. A guest's turn or a relayed span
        # is never an echo, and nor is an assistant turn adding any fact word
        # the owner did not say.
        echo = source.label == "assistant" and source.index not in cited_set and said <= own
        counted = {w for w in said if not (echo and source.index > first_own[w])}
        return len(counted) / len(fact)

    best = {"assistant": 0.0, "external": 0.0}
    for source in read.sources:
        best[source.label] = max(best[source.label], share(source))
    # Any fact word a guest or a relayed span says, and the owner's own text
    # does not, is someone else's claim riding in: never the owner's.
    foreign = frozenset().union(*(s.words for s in read.sources if s.label == "external"))
    own_share = len(own) / len(fact) if fact else 0.0
    # Strict when third-party text is anywhere near: a guest's turn, or a
    # relayed span in any turn of the window or its context.
    strict = any(s.label == "external" for s in read.sources)
    cited_own_text = " ".join(read.own_text[i] for i in own_turns)
    anchors = tuple(
        (read.own_text[i], day)
        for i in own_turns
        if i < len(read.turn_dates) and (day := read.turn_dates[i]) is not None
    )
    if (
        model_says_user
        and cited_validly
        and not lowered_external
        # A cited turn carrying any relayed span grants nothing, however the
        # fact is worded: a paraphrase of the paste could never be told apart.
        and not cited_set & read.relaying
        and own_share >= OWN_SHARE
        and own_share > max(best.values())
        and not (fact & foreign) - own
        and not _unsaid_specific(
            fact_text,
            all_own_text,
            " ".join(s.text for s in read.sources),
            strict=strict,
            cited_own_text=cited_own_text,
            anchors=anchors,
        )
        and _asserted(fact_text, fact, own_turns, read, strict=strict)
    ):
        return "user"
    # Not the owner's: the lowest label any evidence points to. A fact drawn
    # from a turn that relays someone else's words, and not carried by the
    # owner's own text, is someone else's whatever else it says.
    if (
        lowered_external
        or cited_set & read.relaying
        or (best["external"] > 0 and best["external"] >= best["assistant"])
    ):
        return "external"
    return "assistant"


def _same_polarity(fact: str, clauses: list[_Clause]) -> bool:
    """In a mixed statement, match each preference by its distinctive words.

    In "I don't drink coffee and I drink tea", "drink" cannot tell which
    preference is negated. A paraphrase can put the two in either order.
    """
    evidence: dict[bool, set[str]] = {True: set(), False: set()}
    for clause in clauses:
        evidence[_negated(clause.text)].update(_content(clause.text))
    if not all(evidence.values()):
        return _negated(fact) == bool(evidence[True])
    pieces = re.split(r"\s+and\s+", fact, flags=re.IGNORECASE)
    # A single fact can name just one of the two preferences. A verb
    # shared by both cannot establish either one on its own.
    matched = False
    for negative, words in evidence.items():
        distinctive = words - evidence[not negative]
        matches = [piece for piece in pieces if distinctive & _content(piece)]
        if any(_negated(piece) != negative for piece in matches):
            return False
        matched |= bool(matches)
    return matched


def _asserted(
    fact_text: str,
    fact: frozenset[str],
    own_turns: list[int],
    read: _Turns,
    *,
    strict: bool = False,
) -> bool:
    """Each clause of the fact is asserted by the owner's clause that carries
    it best (the first on a tie): not a question, not someone else's account,
    not a wish, doubt or condition the fact does not hedge too, and negated
    exactly when that clause of the fact is ("No, I don't have diabetes" never
    carries "The user has diabetes"; "not vegan but happy to cook vegan" is
    two clauses, each matched with its own). In strict mode every clause of
    the fact must be carried by an own clause."""
    own_clauses = [(pos, c) for pos in own_turns for c in read.clauses(pos)]
    plain = _MODEL_DATES.sub(" ", fact_text)
    fact_parts = [p for p in _CLAUSE_SPLIT.split(plain) if _content(p)] or [plain]
    carried_any = False
    for part in fact_parts:
        words = _content(part)
        best_item: tuple[int, _Clause] | None = None
        best_overlap = 0
        for turn_idx, clause in own_clauses:
            overlap = len(words & _content(clause.text))
            # On a tie a clause that asserts wins over a question or a report:
            # the fact is carried as well by something the owner states.
            better = overlap > best_overlap or (
                overlap == best_overlap
                and best_item is not None
                and (best_item[1].question or best_item[1].reported)
                and not (clause.question or clause.reported)
            )
            if overlap and better:
                best_item, best_overlap = (turn_idx, clause), overlap
        if best_item is None:
            if strict:
                return False  # near third-party text, an uncarried clause is theirs
            continue  # this clause of the fact is carried by no own clause
        carried_any = True
        best_turn, best = best_item
        group_hits = [
            clause
            for turn_idx, clause in own_clauses
            if turn_idx == best_turn
            and clause.group == best.group
            and (words & _content(clause.text))
        ]
        if len(group_hits) > 1:
            if any(c.question or c.reported for c in group_hits):
                return False
            if any(c.irrealis for c in group_hits) and not _HEDGED_FACT.search(part):
                return False
            if not _same_polarity(part, group_hits):
                return False
        else:
            if best.question or best.reported:
                return False
            if best.irrealis and not _HEDGED_FACT.search(part):
                return False
            if _negated(best.text) != _negated(part):
                return False
    return carried_any


#: How far the model's date may be from the day its phrase names and still be
#: taken as a miscount of that phrase (a weekday off by one or two). Further
#: apart, the model may have meant something else (a speaker correcting
#: themselves, "last Tuesday" meant as the week before): it is left alone.
CORRECTION_TOLERANCE = timedelta(days=3)
#: The furthest an exact count ("two weeks ago", "in three weeks") may move
#: the model's date. Beyond a month the model is reading something else.
COUNTED_LIMIT = timedelta(days=31)

#: A day written out: an ISO date, a month and its day either way round, a
#: numeric day/month, an ordinal ("the 3rd").
_WRITTEN_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}\b|\b\d{1,2}(st|nd|rd|th)\b"
    r"|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
    r"|\b\d{1,2}(st|nd|rd|th)?\s+(of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)",
    re.IGNORECASE,
)
#: Someone else's account, or the speaker taking a date back.
_REPORTED = re.compile(
    r"\b(told|tells|said|says|wrote|writes|texted|claims?|claimed|according\s+to|heard)\b",
    re.IGNORECASE,
)
_SELF_CORRECTION = re.compile(
    r"\b(sorry|i\s+mean|i\s+meant|no\s+wait|wait\s+no|actually|rather|correction|scratch\s+that)\b",
    re.IGNORECASE,
)


#: Before this local hour, a word naming a day by the clock ("tonight",
#: "yesterday") may count from the night before: it is not recounted.
SMALL_HOURS_END = 5
_DAY_WORD = re.compile(
    r"\b(tonight|today|yesterday|tomorrow|this\s+(morning|afternoon|evening))\b", re.IGNORECASE
)


_SHORT_WEEKDAY = r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun"

#: Another time in the same sentence, or a correction: a weekday, a month, a
#: day word, a count, a "last/next/this" span, an anchor ("from", "since",
#: "until"), "or", or "- no," / "no,".
_OTHER_TIME = re.compile(
    rf"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|{_SHORT_WEEKDAY}"
    r"|january|february|march|april|june|july|august|september|october"
    r"|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|yesterday|today"
    r"|tomorrow|tonight|ago|from|since|until|till|or)\b"
    r"|\b(last|next|this)\s+(week|month|year|weekend|night|morning|afternoon|evening|time)\b"
    r"|\b(in|on)\s+may\b|\bno\s*,|[-–—]\s*no\b|\b\d+\s+(days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)


def _sentence_around(text: str, start: int) -> str:
    lo = max(text.rfind(c, 0, start) for c in ".!?\n")
    ends = [i for i in (text.find(c, start) for c in ".!?\n") if i != -1]
    return text[lo + 1 : min(ends) if ends else len(text)]


def _may_recount(turn: ConversationTurn, phrase: str) -> bool:
    """Whether a phrase of ``turn`` may correct the model's date at all.

    Not when the phrase lies in a relayed span (someone else's "yesterday" is
    counted from a day this turn does not give), sits in reported speech, the
    turn writes another date out (the phrase may count from it), or the turn
    takes a date back ("yesterday, sorry, I mean Monday").
    """
    found = re.search(re.escape(phrase.strip()), turn.text, re.IGNORECASE)
    if found is None:
        return False
    if turn.at is not None and turn.at.hour < SMALL_HOURS_END and _DAY_WORD.search(phrase):
        return False  # at 00:40 "tonight" may be the night that began the day before
    if any(lo < found.end() and hi > found.start() for lo, hi in relayed_spans(turn.text)):
        return False
    if _WRITTEN_DATE.search(turn.text) or _SELF_CORRECTION.search(turn.text):
        return False
    sentence = _sentence_around(turn.text, found.start())
    if _REPORTED.search(sentence):
        return False
    # Only when the counted phrase is the one time its sentence names:
    # "in 2 weeks from Monday", "On Monday ... two days ago", "yesterday, or
    # was it Monday" all count from, or take back to, something else.
    rest = re.sub(re.escape(phrase.strip()), " ", sentence, count=1, flags=re.IGNORECASE)
    return _OTHER_TIME.search(rest) is None


def _dated(
    model_time: str | None, phrase: Any, cited: list[ConversationTurn], quote: Any = None
) -> tuple[str | None, bool]:
    """The fact's event time, and whether it was corrected.

    The computed date only ever corrects the model's, and only with high
    confidence: the model must have returned a date and the phrase it dated
    from (``date_phrase``); the phrase must occur in a cited turn that may be
    recounted (:func:`_may_recount`), and name exactly one day there, read in
    its own clause and counted from that turn's local day
    (:func:`days_in_phrase`); no cited turn may state the model's date itself
    (the speaker's own date always wins); when the model quoted the fact's own
    words, the phrase must be in the same statement as them. A "last
    <weekday>" corrects only a date within :data:`CORRECTION_TOLERANCE`; an
    exact count in the fact's own statement corrects one within
    :data:`COUNTED_LIMIT`. A time of day the model gave is kept. Never fills
    an empty event time; anything else leaves the model's answer alone.
    """
    if model_time is None or not isinstance(phrase, str) or not phrase.strip():
        return model_time, False
    try:
        model_day = date.fromisoformat(model_time[:10])
    except ValueError:
        return model_time, False
    if any(states_day(t.text, model_day) for t in cited):
        return model_time, False  # the speaker gave that date: theirs, not a count
    for turn in cited:
        days = days_in_phrase(turn.text, phrase, turn.at)
        if days is None:
            continue
        if not _may_recount(turn, phrase):
            return model_time, False
        tied = (
            same_statement(turn.text, quote, phrase)
            if isinstance(quote, str) and quote.strip()
            else None
        )
        if tied is False:
            return model_time, False  # the phrase dates another statement
        if len(days) != 1:
            return model_time, False
        (day,) = days
        if day == model_day:
            return model_time, False
        counted = days_in_phrase(turn.text, phrase, turn.at, counted_only=True) == {day}
        near = abs(day - model_day) <= CORRECTION_TOLERANCE
        if near or (counted and tied and abs(day - model_day) <= COUNTED_LIMIT):
            return day.isoformat() + model_time[10:], True
        return model_time, False
    return model_time, False


#: Common function words of other languages written in Latin letters: a turn
#: with one of them, or with any letter outside ASCII, is not read as English.
_NOT_ENGLISH = frozenset(
    [
        # Only words no English sentence uses: short ones shared with English
        # ("he", "die", "hat", "mon", "ben") would make English read as foreign.
        "ich",
        "und",
        "nicht",
        "ist",
        "mein",
        "meine",
        "heute",
        "habe",
        "hast",
        "wir",
        "eine",
        "aujourd",
        "suis",
        "cette",
        "jamais",
        "hoy",
        "estoy",
        "oggi",
        "sono",
        "niet",
        "vandaag",
        "hoje",
        "estou",
        "tenho",
        "que",
        "por",
        "het",
        "een",
        "ik",
        "gli",
        "pas",
    ]
)

#: Words that put the event on the day it was said: "today", "this morning",
#: "at 3pm", "just", "in an hour", "later". Only these keep an event time that
#: is the turn's own day.
_SAME_DAY = re.compile(
    r"\b(today|tonight|this\s+(morning|afternoon|evening)|just|earlier|later|soon|shortly"
    r"|noon|midnight|o'?clock|right\s+now|an?\s+hour|hours?|minutes?|lunch|lunchtime"
    r"|bedtime)\b"
    # A clock time only with a word fixing the event to it ("at 3pm", "by
    # noon"): "I'm useless after 6pm" is a habit, not an event time.
    r"|\b(at|by|before|until)\s+\d{1,2}(:\d{2})?\s*(am|pm)?\b",
    re.IGNORECASE,
)


_ELISION = re.compile(r"\b(j|qu|n|c|s|t)['’][a-z]", re.IGNORECASE)


def _reads_as_english(text: str) -> bool:
    """English unless ``text`` has a letter outside ASCII or a common function
    word of another language: the cue list is English, so for any other
    language a same-day date is kept."""
    if any(c.isalpha() and not c.isascii() for c in text):
        return False
    if _ELISION.search(text):
        return False  # j'ai, qu'il, n'est: French, Italian
    return not any(w in _NOT_ENGLISH for w in re.findall(r"[a-z]+", text.casefold()))


def _undated(model_time: str | None, cited: list[ConversationTurn]) -> bool:
    """The model's event time is only the day a cited turn was said.

    A model asked for an event time fills in the day a thing was said ("I
    bought a standing desk", said on 2 April, becomes "bought it on 2 April").
    That event time is dropped unless a cited turn names that day: a word
    putting the event on it (:data:`_SAME_DAY`: "today", "at 3pm", "just"),
    the date written out, or a relative expression counting to it. A cue
    dating another day ("last night", "in May") does not keep it. Turns that
    do not read as English keep it (:func:`_reads_as_english`). The fact text
    is never changed, and the turn's own time still records the day, so
    nothing is lost.
    """
    if model_time is None:
        return False
    try:
        day = date.fromisoformat(model_time[:10])
    except ValueError:
        return False
    said_then = any(t.at is not None and t.at.date() == day for t in cited)
    if not said_then or not all(_reads_as_english(t.text) for t in cited):
        return False
    return not any(
        _SAME_DAY.search(t.text)
        or states_day(t.text, day)
        or (t.at is not None and day in relative_days(t.text, t.at))
        for t in cited
    )


#: A phrase that is a season, a quarter, a year, a month or a week and nothing
#: else, or a vague count ("a few weeks ago").
_SPAN_ONLY = re.compile(
    r"\s*((in|during|over|this|next|last|the|of|early|late|mid)\s+)+(the\s+)?"
    r"(spring|summer|autumn|fall|winter|quarter|year|month|week|fortnight)\s*"
    r"|\s*(a\s+)?(few|couple(\s+of)?|several)\s+(days|weeks|months|years)(\s+ago)?\s*",
    re.IGNORECASE,
)


def _with_phrase(text: str, model_time: str, phrase: Any, cited: list[ConversationTurn]) -> str:
    """``text`` with the model's ISO day for a season replaced by the owner's
    own phrase ("moving on 2026-09-22" becomes "moving this fall"), only when
    a cited owner turn says that phrase; otherwise unchanged."""
    if not isinstance(phrase, str) or not phrase.strip():
        return text
    said = next(
        (
            m.group(0)
            for t in cited
            if t.role == "user" and t.author_is_owner
            for m in [re.search(re.escape(phrase.strip()), t.text, re.IGNORECASE)]
            if m is not None
        ),
        None,
    )
    if said is None:
        return text
    day = re.escape(model_time[:10])
    return re.sub(rf"\b(on|by|in)?\s*{day}(T[\d:.+-]+)?\b", f"{said.lower()}", text, count=1)


def _no_day(phrase: Any, cited: list[ConversationTurn]) -> bool:
    """The model dated the fact from a phrase that is only a season, a quarter
    or a year ("in spring", "next year"): it picked a day inside the span.
    Never when a cited turn writes a date out, and never for a phrase that
    names a day ("New Year's Eve", "the end of the quarter")."""
    return (
        isinstance(phrase, str)
        and _SPAN_ONLY.fullmatch(phrase) is not None
        and not any(_WRITTEN_DATE.search(t.text) for t in cited)
    )


def _redated(
    text: str, model_time: str | None, event_time: str | None, cited: list[ConversationTurn]
) -> str:
    """The fact text with a corrected date in place of the model's miscount.

    Only the model's own computed date is replaced: one a cited turn states
    itself is the speaker's, and stays.
    """
    if not model_time or not event_time or model_time[:10] == event_time[:10]:
        return text
    if any(model_time[:10] in t.text for t in cited):
        return text
    return text.replace(model_time[:10], event_time[:10])


_THE_USER = re.compile(r"\bthe\s+user\b", re.IGNORECASE)
_LEADING_USER = re.compile(r"^the\s+user(?P<poss>'s|’s)?\b", re.IGNORECASE)


#: The subject a fact takes when its speaker has no recorded name, or when
#: several guests said it: a group-chat turn, someone else in the operator's
#: chat. The fact is kept, as external, and never reads as the owner's.
_UNNAMED_GUEST = "Another person in the chat"


def _as_guests(text: str, cited: list[ConversationTurn]) -> str | None:
    """A fact drawn only from guests' turns, written about the guest.

    The model writes a guest's "I'm vegan" as "The user is vegan" although the
    turn is not the owner's. When every cited turn is a guest's, a leading
    "The user" becomes the one guest's name, or a neutral subject when the
    guest has no recorded name or several guests are cited. A fact that still
    says "the user" anywhere else is dropped: it would read as the owner's.
    ``None`` means drop.
    """
    if not cited or not all(t.role == "user" and not t.author_is_owner for t in cited):
        return text
    if not _THE_USER.search(text):
        return text
    names = {t.speaker for t in cited}
    name = next(iter(names)) if len(names) == 1 else None
    match = _LEADING_USER.match(text)
    if match is None:
        return None
    out = f"{name or _UNNAMED_GUEST}{match.group('poss') or ''}{text[match.end() :]}"
    return None if _THE_USER.search(out) else out


#: Legacy example facts and literal prompt placeholders that must never be
#: stored unless the cited turns actually contain them.
_PROMPT_EXAMPLES = {"the user prefers dark roast coffee": "roast"}
_PROMPT_PLACEHOLDERS = ("<preference>", "yyyy-mm-dd")


def _is_prompt_example(text: str, cited: list[ConversationTurn]) -> bool:
    low = text.lower()
    if any(
        token in low and not any(token in t.text.lower() for t in cited)
        for token in _PROMPT_PLACEHOLDERS
    ):
        return True
    norm = re.sub(r"[^a-z0-9]+", " ", low).strip()
    needed = _PROMPT_EXAMPLES.get(norm)
    return needed is not None and not any(needed in t.text.lower() for t in cited)


def _source_keys(text: str) -> frozenset[str]:
    """Compare whole dates and clocks. The same digits can name two different days."""
    text = _AMPM.sub(_clock, text)
    stamps = _MODEL_DATES.findall(text)
    if not stamps:
        return _keys(text)
    return _keys(_MODEL_DATES.sub(" ", text)) | {
        "0" + part if part[1:2] == ":" else part
        for stamp in stamps
        for part in stamp.replace("T", " ").split()
    }


def _numbers(text: str) -> set[str]:
    return {k for k in _source_keys(text) if k[:1].isdigit()}


def _calendar_statement(sentence: re.Match[str]) -> str:
    """Keep the date in "Fri., May 7" without importing the next sentence."""
    text = sentence[0]
    if not re.search(rf"\b(?:{_SHORT_WEEKDAY})\.$", text, re.IGNORECASE):
        return text
    tail = sentence.string[sentence.end() :].lstrip(" ,\t")
    written = _WRITTEN_DATE.match(tail)
    if not written:
        return text
    year = re.match(r",?[ \t]+\d{4}\b", tail[written.end() :])
    return f"{text} {written[0]}" + (year[0] if year else "")


def _value_evidence(
    turn: ConversationTurn,
    quote: Any,
    claim: frozenset[str],
    dates: set[str],
    earlier: set[str],
) -> set[str]:
    """A short quote anchors one statement. A later echo cannot shorten it."""
    text = turn.text
    calendar_text = text
    if isinstance(quote, str) and quote.strip():
        matches = [m for m in _SENTENCE.finditer(text) if quote.strip() in m[0]]
        if len(matches) == 1:
            text = matches[0][0]
            calendar_text = _calendar_statement(matches[0]) if dates else text
    values = _numbers(text)
    if dates:
        calendar_numbers = values if calendar_text == text else _numbers(calendar_text)
        values.update(day.isoformat() for day in relative_days(text, turn.at))
        # An amount such as $2500 in the same sentence is not a stated year.
        years = {
            m[0]
            for m in re.finditer(r"\b\d{4}\b", calendar_text)
            if m[0] in calendar_numbers
            and not (m.start() and unicodedata.category(calendar_text[m.start() - 1]) == "Sc")
        }
        for stamp in dates - values:
            # A later reply may spell out an omitted year. An earlier
            # event cannot supply one, or override the stated year.
            if stamp[:4] not in years and (years or stamp in earlier):
                continue
            try:
                day = date.fromisoformat(stamp)
            except ValueError:
                continue
            # A later echo can expand a named weekday. It cannot
            # override a day written out in the cited statement.
            if states_day(calendar_text, day) or (
                stamp not in earlier
                and not _WRITTEN_DATE.search(calendar_text)
                and day.strftime("%a").casefold()
                in {m[0][:3].casefold() for m in _OTHER_TIME.finditer(text)}
            ):
                values.add(stamp)
    if text != turn.text:
        # A seat can be given in a second sentence. If a number also
        # occurred earlier, require a detail of the claim beside it.
        details = {k for k in claim - _source_keys(text) if not k[0].isdigit()}
        for sentence in _SENTENCE.findall(turn.text):
            if sentence != text:
                keys = _source_keys(sentence)
                related = keys <= claim and not details.isdisjoint(keys)
                values.update(k for k in keys if k[0].isdigit() and (related or k not in earlier))
    return values


def _list_items(text: str) -> list[str]:
    """Nested bullets describe the parent recommendation."""
    lines = [
        (len(item[1]), item[2])
        for line in text.expandtabs().splitlines()
        if (item := re.fullmatch(r"( *)(?:[-*•]|\d+[.)])\s+(.+)", line.rstrip()))
    ]
    outer = min((indent for indent, _ in lines), default=0)
    items: list[list[str]] = []
    for indent, detail in lines:
        if indent == outer:
            items.append([detail])
        elif items:
            items[-1].append(detail)
    return [" ".join(item) for item in items]


def _cited_values(
    fact: dict[str, Any], quote: Any, cited: list[ConversationTurn], numbers: dict[int, set[str]]
) -> bool:
    """A new number can arrive in a sentence that also repeats an older one.

    The earlier turn can be withdrawn independently of the cited statement.
    Keep only a complete, independently supported statement in that case.
    A quote can narrow an already trusted claim, never raise its authority.
    """
    other = {k for ref, keys in numbers.items() if ref not in fact["turn_refs"] for k in keys}
    if not other:
        return True
    dates = {key for key in other if "-" in key}
    anchor = quote if len(cited) == 1 else None
    earlier = {k for ref, keys in numbers.items() if ref < cited[0].ref for k in keys}
    text = fact["fact_text"]
    claim = _source_keys(text)
    cited_keys = {k for t in cited for k in _value_evidence(t, anchor, claim, dates, earlier)}
    uncited = other - cited_keys
    if not uncited:
        return True
    # An obsolete value may appear only in the event date or graph.
    when = fact["event_time"]
    if when and (when[:10] in uncited or when[11:16] in uncited):
        fact["event_time"] = None
    fact["mentions"] = [
        m for m in fact["mentions"] if uncited.isdisjoint(_source_keys(m["surface_form"]))
    ]
    fact["entities"] = [m["surface_form"] for m in fact["mentions"]]
    fact["relations"] = [
        r for r in fact["relations"] if uncited.isdisjoint(_source_keys(" ".join(r.values())))
    ]
    if claim.isdisjoint(uncited):
        return True
    if fact["kind"] == "recommendation" and len(cited) == 1 and cited[0].role == "assistant":
        # The prompt asks for a count even when the reply only lists the items.
        items = _list_items(cited[0].text)
        if claim & uncited == {str(len(items))} and items and all(_keys(i) & claim for i in items):
            return True
    direct = claim & cited_keys
    if not direct and fact["speaker_role"] == "assistant" and all(t.role == "user" for t in cited):
        # Preserve the parser's low-trust result. Without a cited assistant
        # or an independent statement the writer cannot publish it.
        fact.pop("unconfirmed_statement", None)
        return True
    if (
        not direct
        or fact["speaker_role"] != "user"
        or len(cited) != 1
        or not isinstance(quote, str)
    ):
        return False
    quote = quote.strip()
    if not quote or quote not in {m[0].strip() for m in _SENTENCE.finditer(cited[0].text)}:
        return False
    # Never introduce another detail or select a number without its subject.
    words = _source_keys(quote)
    if not direct < words <= claim or len(quote) > len(text):
        return False
    clauses = _clauses(quote)
    if len(clauses) != 1 or clauses[0].question or clauses[0].reported or clauses[0].irrealis:
        return False
    # Preserve an owner's possessive so the normal conflict check can
    # compare e.g. "My age is ..." with the previous value. Reported
    # speech is deliberately ineligible for that check.
    current = f'The user said, "{quote}"'
    if fact["about_user"] and quote[:3].lower() == "my ":
        current = f"The user's {quote[3:]}"
    # A speaker can give the day and time separately, in either order.
    if when and when not in quote:
        clock = when[11:]
        if when[:10] not in words or (
            clock not in words and not (clock[5:] == ":00" and clock[:5] in words)
        ):
            when = None
    fact.update(
        fact_text=current,
        entities=[],
        mentions=[],
        relations=[],
        event_time=when,
    )
    return True


def parse_conversation_response(
    raw: str,
    window: list[ConversationTurn],
    *,
    context: list[ConversationTurn] | tuple[()] = (),
) -> list[dict[str, Any]]:
    """The facts of one window's answer, each linked to its turns and speaker.

    Every fact carries the write path's keys (``fact_text``, ``category``,
    ``confidence``, ``mentions``, ``relations``, ``event_time``, ``entities``)
    and this mode's: ``speaker_role`` (``user``, ``assistant`` or
    ``external``, by the trust rule of the module docstring: :func:`_trust`),
    ``about_user``, ``kind``, ``turn_refs`` (the chat message
    ids of the window turns it cites) and ``mentioned_at``. A fact citing no
    window turn (only context turns, which were extracted before, or numbers
    that point nowhere) is dropped. The default quality filters apply, except
    that no named entity is required.
    """
    offset = len(context)
    turns = [*context, *window]
    read = _read_turns(turns)
    numbers = {turn.ref: _numbers(turn.text) for turn in turns}
    out: list[dict[str, Any]] = []
    for item in _parse(raw) or []:
        text = item.get("fact_text")
        if not isinstance(text, str) or not text.strip():
            continue
        cites = _citations(item, window, offset)
        if not cites.positions:
            continue  # no window turn: extracted before, or linked to nothing
        cited = [window[p] for p in cites.positions]
        # The model's own evidence may only lower trust: a cited guest turn,
        # or a quote inside a relayed span, makes the fact someone else's.
        lowered = any(
            t.role == "user" and (not t.author_is_owner or _from_relayed_span(t, item.get("quote")))
            for t in cited
        )
        positions = [offset + p for p in cites.positions]
        speaker_role = _trust(
            text,
            positions,
            read,
            model_says_user=item.get("speaker") == "user",
            lowered_external=lowered,
            # A number that points nowhere or at a read-only context turn
            # only ever lowers trust.
            cited_validly=cites.in_window,
        )
        text = _as_guests(text.strip(), cited)
        if text is None or _is_prompt_example(text, cited):
            continue
        category = str(item.get("category", "personal")).lower().strip()
        if category not in VALID_CATEGORIES:
            category = "personal"
        try:
            confidence = max(0.0, min(1.0, float(item.get("confidence", 0.8))))
        except (TypeError, ValueError):
            confidence = 0.8
        kind = item.get("kind") if item.get("kind") in CONVERSATION_KINDS else "other"
        mentions = _mentions(item)
        model_time = _event_time(item.get("event_time"))
        event_time, corrected = _dated(
            model_time, item.get("date_phrase"), cited, item.get("quote")
        )
        # Only after the count had its chance: a miscount the phrase corrects
        # is a real date; one it does not, on a day nothing names, is not.
        # Only the event time changes; the fact text is never rewritten.
        if model_time is not None and not corrected:
            phrase = item.get("date_phrase")
            if _no_day(phrase, cited):
                # The one rewrite of the fact text: the model's invented day
                # becomes the owner's own phrase, when a cited owner turn says it.
                text = _with_phrase(text, model_time, phrase, cited)
                model_time = event_time = None
            elif _undated(model_time, cited):
                model_time = event_time = None
        guest_only = all(t.role == "user" and not t.author_is_owner for t in cited)
        last = max(cited, key=lambda t: t.ref)
        fact: dict[str, Any] = {
            "fact_text": _redated(text, model_time, event_time, cited),
            "category": category,
            "entities": [m["surface_form"] for m in mentions],
            "confidence": confidence,
            "mentions": mentions,
            "relations": _relations(item),
            "event_time": event_time,
            "speaker_role": speaker_role,
            "about_user": item.get("about_user") is True and not guest_only,
            "kind": kind,
            "turn_refs": sorted(t.ref for t in cited),
            "mentioned_at": last.at.isoformat() if last.at is not None else None,
        }
        # A lower trust label can describe a paraphrase or a short reply.
        # Keep that distinction internal to the writer. Only a real cited
        # statement qualifies, never the model's label on a question alone.
        if (
            speaker_role == "assistant"
            and item.get("speaker") == "user"
            and cites.all_user
            and _has_statement(text, positions, read)
        ):
            fact["unconfirmed_statement"] = True
        if not _cited_values(fact, item.get("quote"), cited, numbers):
            continue
        if passes_quality_filter(fact, require_entities=False):
            out.append(fact)
    return out


def _error_of(exc: Exception) -> str:
    """What a failed generation means: ``truncated`` or ``empty`` when the model
    answered unusably (the generation layer raises for both), ``timeout`` when
    it took too long, else the exception's type (a transport or server error)."""
    text = str(exc)
    if text.startswith("truncated response"):
        return "truncated"
    if text.startswith("empty content"):
        return "empty"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return type(exc).__name__


async def extract_conversation_facts(
    window: list[ConversationTurn],
    *,
    context: list[ConversationTurn] | tuple[()] = (),
    timeout: float = 180.0,
    max_retries: int = 3,
    model: str | None = None,
) -> Extraction:
    """One window's facts: one model call, retried only when the answer is not
    the JSON asked for (or the call failed). ``error`` as in ``facts.Extraction``.

    ``model`` names the local model (the memory eval measures one); without it
    the generation module's own model answers, as in ingest."""
    prompt = build_conversation_prompt(window, context=context)

    async def _run() -> Extraction:
        error = "empty"
        for attempt in range(max_retries):
            try:
                raw = await generation.generate(
                    prompt=prompt,
                    system="Extract facts from the conversation as JSON.",
                    max_tokens=generation.EXTRACTION_MAX_TOKENS,
                    format=CONVERSATION_EXTRACTION_SCHEMA,
                    think=False,
                    model=model,
                )
            except Exception as exc:
                logger.warning("conversation extraction attempt %d failed: %s", attempt + 1, exc)
                error = _error_of(exc)
                continue
            if not raw or not raw.strip():
                error = "empty"
                continue
            if _parse(raw) is None:
                error = "unparseable"
                continue
            # Off the event loop: the parse reads every turn of the window.
            facts = await asyncio.to_thread(
                parse_conversation_response, raw, window, context=context
            )
            return Extraction(facts)
        return Extraction([], error)

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except TimeoutError:
        logger.warning("conversation extraction hard timeout (%.0fs)", timeout)
        return Extraction([], "timeout")


__all__ = [
    "CONVERSATION_EXTRACTION_SCHEMA",
    "CONVERSATION_KINDS",
    "ConversationTurn",
    "build_conversation_prompt",
    "extract_conversation_facts",
    "parse_conversation_response",
    "render_turn",
    "render_window",
]
