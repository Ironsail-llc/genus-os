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
* trust is decided here, not by the model (:func:`parse_conversation_response`).
  A fact citing no window turn at all is dropped. A fact citing a user turn
  written by someone other than the owner is ``external``, and so is one whose
  supporting quote lies inside a span relaying someone else's words (a paste,
  a quotation, a forwarded message: :func:`relayed_spans`); the user's own
  words beside such a span stay theirs. Otherwise a fact is the user's
  (``speaker_role == "user"``, stored ``user_stated``) only when all of these
  hold, and else the assistant's (``agent_generated``):

  - the model says the user said it;
  - the fact is carried by the owner's words, not the assistant's: of its
    content words, more are said by a cited owner turn than are said only by
    an assistant turn of the window or its context
    (:func:`_borrowed_from_assistant`; a tie is the assistant's). A "yes" to
    "Do you live in Lakeside?" does not make "The user lives in Lakeside" the
    user's own words, and neither does "Ok, thanks" after the assistant's
    inference;
  - either every number it cites is a user turn of the window, or every
    number is a turn of the window and its quote is the owner's own words
    carrying the fact (:func:`_quoted_from_owner`): the assistant turn cited
    beside it is the question the user answered.

  Assistant text never becomes a user-stated fact: a fact whose words come
  mostly, or only, from an assistant turn is the assistant's;
* each fact keeps the chat message ids it came from (``turn_refs``) and when it
  was said (``mentioned_at``), so it can be linked back to its source turns;
* the model dates each fact and quotes the phrase it dated from; a relative
  phrase is then recounted from its own turn's local day, and only corrects a
  miscount close to it (:func:`_dated`): a computed date never fills an empty
  event time or replaces a date the model took from elsewhere.

One model call per window, with the strict schema; a valid answer with no facts
is final (it is not asked again).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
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
# message, a quotation). What lies inside such a span is the other author's
# claim, not the user's; the user's own words around it stay the user's. A span
# is recognised only when the turn marks it; a paste with no marker reads as the
# user's own. A code fence is not a marker: it is how people share code.

_QUOTE_LINE = re.compile(r"^[ \t]*>.*$", re.MULTILINE)
_HEADER_LINE = re.compile(
    r"^[ \t]*(from|to|cc|bcc|subject|sent|date|reply-to)[ \t]*:", re.IGNORECASE
)
_SEPARATOR = re.compile(
    r"^[ \t]*(-{3,}[ \t]*(original|forwarded)[^\n]*|begin forwarded message[^\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)
_LEAD_IN = re.compile(
    r"^[^\n]*?(\b(here'?s|here\s+is|below\s+is|this\s+is|i\s+got|i\s+received|forwarding"
    r"|forwarded|i'?m\s+pasting|pasting|pasted|copied|copy\s+of)\b[^\n]{0,40}?"
    r"\b(e-?mail|message|text|letter|post|article|note|thread|reply|response|chat)\b[^\n]*"
    r"|\b(?!i\b)[a-z]+[ \t]+(wrote|writes|says|said))[ \t]*:[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


#: A quotation long enough to be someone else's message rather than a title
#: or a word or two ("The Day After Tomorrow", "no way").
QUOTATION_MIN_WORDS = 6
#: From the first opening mark of a line to its last closing mark, so an inner
#: mark (a nested “new”, an inch mark) never cuts a quotation short.
_QUOTATION = re.compile(r'"[^\n]*"|“[^\n]*”')


def _after_lead_in(text: str, at: int) -> tuple[int, int] | None:
    """The relayed span a lead-in ending at ``at`` introduces.

    A block of ``>`` lines is already its own span. A quotation ends at a
    closing mark that ends its line or the turn: an inner mark (a nested
    “new”, 27" as inches) does not end it, and the user's own words on the
    lines after a closed quotation stay theirs. Anything else, an unclosed
    quotation included, runs to the end of the turn, since where it stops
    cannot be told.
    """
    rest = text[at:]
    start = at + len(rest) - len(rest.lstrip())
    if text.startswith(">", start):
        return None
    if text.startswith(('"', "“"), start):
        close = "”" if text[start] == "“" else '"'
        for m in re.finditer(re.escape(close), text[start + 1 :]):
            end = start + 1 + m.end()
            if re.match(r"[ \t]*(\n|$)", text[end:]):
                return (start, end)
    return (at, len(text))


def relayed_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` character spans of ``text`` that carry someone else's words.

    * each quoted line (``>``);
    * each quotation in double quotes of :data:`QUOTATION_MIN_WORDS` words or
      more, whether or not anything introduces it;
    * from the first of two or more consecutive email header lines (From:, To:,
      Cc:, Subject:, Sent:, Date:, Reply-To:) to the end;
    * from a forwarded or original-message separator to the end;
    * after a line introducing a paste ("here's an email I got:", "my wife
      wrote:"; not "I said:"): the ``>`` block or quotation that follows it,
      or else everything to the end.
    """
    spans = [(m.start(), m.end()) for m in _QUOTE_LINE.finditer(text)]
    lines = text.splitlines(keepends=True)
    pos, run_start, run = 0, 0, 0
    for line in lines:
        if _HEADER_LINE.match(line):
            if run == 0:
                run_start = pos
            run += 1
            if run == 2:
                spans.append((run_start, len(text)))
        else:
            run = 0
        pos += len(line)
    spans += [(m.start(), len(text)) for m in _SEPARATOR.finditer(text)]
    spans += [
        (m.start(), m.end())
        for m in _QUOTATION.finditer(text)
        if len(m.group(0).split()) >= QUOTATION_MIN_WORDS
    ]
    for m in _LEAD_IN.finditer(text):
        if m.end() < len(text) and (span := _after_lead_in(text, m.end())) is not None:
            spans.append(span)
    return sorted(set(spans))


def is_relayed(text: str) -> bool:
    """Whether a turn marks any part of itself as someone else's words."""
    return bool(relayed_spans(text))


def _from_relayed_span(turn: ConversationTurn, quote: Any) -> bool:
    """Whether a fact drawn from ``turn`` may come from one of its relayed spans.

    Fails closed. True when the turn has a span and the fact's supporting quote
    is missing, is not in the turn, overlaps a span anywhere (a quote straddling
    the boundary included), or occurs more than once with any occurrence
    touching a span (which one the model meant is unknown).
    """
    spans = relayed_spans(turn.text)
    if not spans:
        return False
    if not isinstance(quote, str) or not quote.strip():
        return True
    words = [re.escape(w) for w in quote.split()]
    found = list(re.finditer(r"\s+".join(words), turn.text, re.IGNORECASE))
    if not found:
        return True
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
  a fact about "the user" ("The user prefers dark roast coffee."), with
  about_user true. It needs no other named entity. Write a relative date in the
  sentence as the absolute date it means ("on 2023-05-19", not "yesterday").
- speaker: who said it, "user" or "assistant". A suggestion, recommendation or
  claim made by the assistant is the assistant's, even when it is about the
  user; never present it as something the user said. A user turn labelled with
  a name in brackets, or as another person, was said by that person, not by the
  user: write its facts about them by name, with about_user false.
- turns: the numbers of the new turns the fact comes from.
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

Skip greetings, thanks, filler, questions that state nothing, and general
knowledge that is not about this user or this conversation.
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


_EDGES = " \t\n.,;:!?\"'“”‘’()"

#: Words that carry no content of their own: function words, the subject
#: "the user", and acknowledgements ("ok", "thanks", "yes"), which affirm but
#: say nothing.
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
    ]
)


def _stem(word: str) -> str:
    """A crude stem, the same on both sides of a comparison: "cycling",
    "cycles" and "cycle" all meet, and so do "lives" and "living"."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


def _content(text: str) -> set[str]:
    """The content words of ``text``, lower-cased and stemmed (:func:`_stem`)."""
    out = set()
    for word in re.findall(r"[a-z0-9]+", text.lower().replace("'s", "").replace("’s", "")):
        if word not in _NO_CONTENT:
            out.add(_stem(word))
    return out


def _occurs(quote: Any, text: str) -> bool:
    """``quote`` occurs in ``text`` as whole words (case and spacing ignored)."""
    if not isinstance(quote, str) or not quote.strip(_EDGES):
        return False
    words = [re.escape(w) for w in quote.strip(_EDGES).split()]
    pattern = r"(?<![\w])" + r"\s+".join(words) + r"(?![\w])"
    return re.search(pattern, text, re.IGNORECASE) is not None


#: Content words a quote needs before it can carry a fact on its own.
QUOTE_MIN_CONTENT = 2


def _quoted_from_owner(cited: list[ConversationTurn], quote: Any, fact_text: str) -> bool:
    """The fact's quote is the owner's own words and carries the fact.

    All of: the quote has at least :data:`QUOTE_MIN_CONTENT` content words; it
    occurs, as whole words, in a cited turn the owner wrote; no cited assistant
    turn says it; and at least one content word of the fact is among the
    quote's. An assistant turn cited beside it is then the question the user
    answered, not the source. Anything less fails closed.
    """
    if not isinstance(quote, str) or len(_content(quote)) < QUOTE_MIN_CONTENT:
        return False
    if any(t.role == "assistant" and _occurs(quote, t.text) for t in cited):
        return False
    if not any(t.role == "user" and t.author_is_owner and _occurs(quote, t.text) for t in cited):
        return False
    return bool(_content(fact_text) & _content(quote))


def _borrowed_from_assistant(
    fact_text: str, cited: list[ConversationTurn], assistant_turns: list[ConversationTurn]
) -> bool:
    """The fact is carried by the assistant's words rather than the owner's.

    Its content words found in an assistant turn and in no cited owner turn
    are counted against those found in a cited owner turn; unless the owner's
    are more, the fact is the assistant's. A "Yes." to "Do you live in
    Lakeside?" has nothing of the owner's and stays the assistant's; "No, I
    stopped that in spring and count calories" to "Still on the keto diet?"
    carries the fact in the owner's words, borrowing only what "that" refers
    to. A tie fails closed.
    """
    fact = _content(fact_text)
    owner = fact & set().union(
        *(_content(t.text) for t in cited if t.role == "user" and t.author_is_owner)
    )
    said = set().union(*(_content(t.text) for t in assistant_turns))
    assistant_only = (fact & said) - owner
    return bool(assistant_only) and len(owner) <= len(assistant_only)


#: How far the model's date may be from the day its phrase names and still be
#: taken as a miscount of that phrase (a weekday off by one or two). Further
#: apart, the model may have meant something else (a speaker correcting
#: themselves, "last Tuesday" meant as the week before): it is left alone.
CORRECTION_TOLERANCE = timedelta(days=3)


def _dated(
    model_time: str | None, phrase: Any, cited: list[ConversationTurn], quote: Any = None
) -> tuple[str | None, bool]:
    """The fact's event time, and whether it was corrected.

    The computed date only ever corrects the model's: the model must have
    returned a date and the phrase it dated from (``date_phrase``); the phrase
    must occur in a cited turn and name exactly one day there, read in its own
    clause and counted from that turn's local day (:func:`days_in_phrase`); the
    model's date must be within :data:`CORRECTION_TOLERANCE` of it; and no cited
    turn may state the model's date itself (``states_day``: the speaker's own
    date always wins); and when the model quoted the fact's own words, the
    phrase must be in the same statement as them (``same_statement``). Never fills an empty event time; anything else leaves
    the model's answer alone.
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
        if (counted and tied) or abs(day - model_day) <= CORRECTION_TOLERANCE:
            return day.isoformat(), True
        return model_time, False
    return model_time, False


#: Anything that may date something: a month (``May`` only beside a number or
#: after a word like "in" or "last", since "I may go" dates nothing), a weekday
#: or its short form, a relative day or night, a span, a season, a holiday or
#: personal occasion, a written date or year. Wide on purpose: a cue here keeps
#: the model's date, and keeping is the safe side (see :func:`_undated`).
_DATE_WORDS = re.compile(
    r"\b(january|february|march|april|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|weekend|weekday|weeknight"
    r"|yesterday|today|tonight|tomorrow|night|morning|afternoon|evening|noon|midnight"
    r"|ago|week|weeks|month|months|year|years|quarter|fortnight"
    r"|spring|summer|autumn|fall|winter"
    r"|christmas|easter|thanksgiving|halloween|hanukkah|diwali|ramadan|eid|holiday|holidays"
    r"|new\s+year|birthday|anniversary|wedding|graduation)\b"
    r"|\b(in|last|next|this|since|until|till|by|early|late|mid|of|on)\s+may\b"
    r"|\bmay\s+\d|\d(st|nd|rd|th)?\s+(of\s+)?may\b"
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}(st|nd|rd|th)\b|\b\d{1,2}/\d{1,2}\b|\b(19|20)\d{2}\b",
    re.IGNORECASE,
)


def _undated(model_time: str | None, cited: list[ConversationTurn]) -> bool:
    """The model's event time is the day a cited turn was said, and no cited
    turn has a single word that could date anything.

    A model asked for an event time fills in the day a thing was said ("I
    bought a standing desk", said on 2 April, becomes "bought it on 2 April").
    Only that case is dropped: dropping is final (the date also leaves the
    fact text), so a date on any other day, or with any cue in
    :data:`_DATE_WORDS` behind it, even one this module cannot read, is kept.
    """
    if model_time is None:
        return False
    try:
        day = date.fromisoformat(model_time[:10])
    except ValueError:
        return False
    said_then = any(t.at is not None and t.at.date() == day for t in cited)
    return said_then and not any(
        _DATE_WORDS.search(t.text) or (t.at is not None and relative_days(t.text, t.at))
        for t in cited
    )


#: A span that names no day: a season, a quarter, a year.
_SPAN_ONLY = re.compile(r"\b(spring|summer|autumn|fall|winter|quarter|year)\b", re.IGNORECASE)
_NAMES_A_DAY = re.compile(
    r"\d|\b(january|february|march|april|may|june|july|august|september|october|november"
    r"|december|monday|tuesday|wednesday|thursday|friday|saturday|sunday|yesterday|today"
    r"|tonight|tomorrow|night|ago|day|days|week|weeks|month|months|christmas|easter"
    r"|thanksgiving|halloween|birthday|anniversary)\b",
    re.IGNORECASE,
)


def _no_day(phrase: Any) -> bool:
    """The model dated the fact from a phrase that is only a season, a quarter
    or a year ("in spring", "next year"): it picked a day inside the span."""
    return (
        isinstance(phrase, str)
        and _SPAN_ONLY.search(phrase) is not None
        and _NAMES_A_DAY.search(phrase) is None
    )


def _without_date(text: str, model_time: str) -> str:
    """The fact text with the dropped date taken out of it."""
    day = re.escape(model_time[:10])
    out = re.sub(rf"^\s*(?:on|as of)\s+{day}(?:T\S*)?\s*,\s*", "", text, flags=re.IGNORECASE)
    out = re.sub(
        rf",?\s*(?:\b(?:on|as of|since)\s+)?\(?{day}(?:T[\d:.+-]*)?\)?",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\s+([.,;!?])", r"\1", out).strip()
    return out[:1].upper() + out[1:] if out else text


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


def _as_guests(text: str, cited: list[ConversationTurn]) -> str | None:
    """A fact drawn only from guests' turns, written about the guest.

    The model writes a guest's "I'm vegan" as "The user is vegan" although the
    turn is labelled with the guest's name. When every cited turn is one named
    guest's, a leading "The user" becomes their name; a fact that still says
    "the user" anywhere else, or whose guest has no name, is dropped: it would
    read as the owner's. ``None`` means drop.
    """
    if not cited or not all(t.role == "user" and not t.author_is_owner for t in cited):
        return text
    if not _THE_USER.search(text):
        return text
    names = {t.speaker for t in cited}
    if len(names) != 1 or None in names:
        return None
    (name,) = names
    match = _LEADING_USER.match(text)
    if match is None:
        return None
    out = f"{name}{match.group('poss') or ''}{text[match.end() :]}"
    return None if _THE_USER.search(out) else out


#: The example facts the prompt itself gives, each with a word that must be
#: in a cited turn for the fact to be the conversation's and not the prompt's.
_PROMPT_EXAMPLES = {"the user prefers dark roast coffee": "roast"}


def _is_prompt_example(text: str, cited: list[ConversationTurn]) -> bool:
    norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    needed = _PROMPT_EXAMPLES.get(norm)
    return needed is not None and not any(needed in t.text.lower() for t in cited)


def parse_conversation_response(
    raw: str,
    window: list[ConversationTurn],
    *,
    context: list[ConversationTurn] | tuple[()] = (),
) -> list[dict[str, Any]]:
    """The facts of one window's answer, each linked to its turns and speaker.

    Every fact carries the write path's keys (``fact_text``, ``category``,
    ``confidence``, ``mentions``, ``relations``, ``event_time``, ``entities``)
    and this mode's: ``speaker_role`` (``external`` when any cited user turn
    is someone else's, or the fact's quote lies in a span relaying someone
    else's words (:func:`relayed_spans`); else ``user`` only under every
    condition of the module docstring's trust rule: the model says the user
    said it, the fact is carried by the owner's words rather than the
    assistant's (:func:`_borrowed_from_assistant`), and either every number cited is a
    user turn of the window, or every number is a window turn and the quote is
    the owner's own words carrying the fact (:func:`_quoted_from_owner`); else
    ``assistant``), ``about_user``, ``kind``, ``turn_refs`` (the chat message
    ids of the window turns it cites) and ``mentioned_at``. A fact citing no
    window turn (only context turns, which were extracted before, or numbers
    that point nowhere) is dropped. The default quality filters apply, except
    that no named entity is required.
    """
    offset = len(context)
    assistant_turns = [t for t in (*context, *window) if t.role == "assistant"]
    out: list[dict[str, Any]] = []
    for item in _parse(raw) or []:
        text = item.get("fact_text")
        if not isinstance(text, str) or not text.strip():
            continue
        cites = _citations(item, window, offset)
        if not cites.positions:
            continue  # no window turn: extracted before, or linked to nothing
        cited = [window[p] for p in cites.positions]
        if any(
            t.role == "user" and (not t.author_is_owner or _from_relayed_span(t, item.get("quote")))
            for t in cited
        ):
            speaker_role = "external"  # someone else's words, whoever relayed them
        elif (
            item.get("speaker") == "user"
            and not _borrowed_from_assistant(text, cited, assistant_turns)
            and (
                cites.all_user
                or (cites.in_window and _quoted_from_owner(cited, item.get("quote"), text))
            )
        ):
            speaker_role = "user"
        else:
            speaker_role = "assistant"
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
        if model_time is not None and _undated(model_time, cited):
            text, model_time = _without_date(text, model_time), None
        event_time, corrected = _dated(
            model_time, item.get("date_phrase"), cited, item.get("quote")
        )
        # Only after the count had its chance: a miscount the phrase corrects
        # is a real date; one it does not, on a day nothing names, is not.
        if model_time is not None and not corrected and _no_day(item.get("date_phrase")):
            text, model_time, event_time = _without_date(text, model_time), None, None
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
            return Extraction(parse_conversation_response(raw, window, context=context))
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
