"""Take credential-shaped text out of a line before anything prints it.

:mod:`robothor.secrets` states the rule this implements: *no value reaches a log
record*. That rule is easy to keep where the platform builds the message itself
and impossible to keep where it does not, and the two places it has already been
broken were both of the second kind:

* **An exception somebody else raised.** A Slack bot token that survived the
  vault with a trailing newline makes ``slack_sdk``'s header encoder raise
  ``ValueError: Invalid header value b'Bearer xoxb-…'``. The channel's error
  formatter passed a non-Slack exception's message through verbatim, so the
  token went to the journal.
* **argparse.** ``genus channel add slack --bot-tokn xoxb-…`` — one letter
  wrong — never reaches the code that refuses a token on a command line.
  argparse fails first and prints ``unrecognized arguments: --bot-tokn xoxb-…``
  to stderr, publishing the credential from the very command whose job is to
  keep it off a command line. ``genus vault set`` takes a secret as a
  *positional*, ``genus federation connect`` an invite token, ``genus init
  --telegram-token`` a bot token: all of them reach the same ``error()``.

So this is deliberately pattern-based rather than value-based. A value-based
redactor only works on credentials the process is already holding, and in both
cases above the process is holding nothing — the string arrived from outside.

**Shapes, not entropy.** Guessing at "this looks secret" would redact a UUID, a
git sha and half of every error message; the cost of a false positive here is an
operator who cannot read their own error. So the set is closed and each entry is
a credential shape this platform actually handles. Adding one is cheap; nothing
downstream needs to know.
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from typing import Any

__all__ = [
    "MAX_KNOWN_VALUES",
    "MIN_KNOWN_VALUE_CHARS",
    "PLACEHOLDER",
    "SECRET_TOOL_ARGUMENTS",
    "cut_private_input",
    "forget_known_values",
    "known_value_count",
    "redact",
    "redact_known_value",
    "redact_personal_data",
    "register_known_value",
    "redact_assistant_turn",
    "redact_message",
    "redact_tool_arguments",
    "redact_unrecognized_arguments",
]

#: What a redacted run is replaced by. Visibly a redaction rather than a
#: mangled value, so an operator reading an error knows something was removed
#: and does not go hunting for a token that "changed".
PLACEHOLDER = "<redacted>"

#: The line an operator types to hand this platform a private value out of
#: band: ``/secure`` or ``/secure@botname``, optionally with a kind after it.
#: Everything from the marker on is the payload, so the whole tail goes.
#:
#: It lives here, not in the chat feature that reads it, because ``redact``
#: has to know the shape too — the marker is a secret marker, and a chat line
#: carrying one reaches logs, audit rows and exception text like any other
#: string. ``robothor.autonomy.intake`` imports it from here; the dependency
#: does not run the other way, because a platform-wide redaction primitive
#: must not pull a product module in on its hot path.
SECURE_MARKER = re.compile(r"(?im)^\s*/secure(?:@[a-zA-Z0-9_]+)?(?:\s|$)")


def cut_private_input(text: str, replacement: str = PLACEHOLDER) -> str:
    """Everything from a ``/secure`` marker on, replaced by ``replacement``.

    Three callers make this exact cut and each had written it out: ``redact``
    for a log line, ``robothor.sanitize.sanitize_preview`` for the operator
    notification an unregistered sender's text is embedded in, and
    ``autonomy.intake.protect_payment_text`` for the chat intake itself. They
    differ only in what they leave behind — a platform placeholder, a short
    note, or a sentence pointing at secure enrollment — which is the argument,
    not a reason to copy the search.

    Three copies of a secret boundary is three places to forget when the
    marker's shape changes, and the shape is a regex a chat sender controls
    the input to.
    """
    marker = SECURE_MARKER.search(text)
    return text[: marker.start()] + replacement if marker else text


#: Credential shapes this platform issues, accepts or forwards.
#:
#: ``xox[...]-``/``xapp-`` — every Slack token kind (bot, user, app-level,
#: refresh, configuration). ``Bearer <x>`` — the Authorization header, which is
#: how a token reaches an HTTP client's own exception text. ``<digits>:<secret>``
#: — a Telegram bot token, which ``genus init --telegram-token`` takes on a
#: command line. The digit run is anchored at 5+ (the shortest bot id Telegram
#: has issued) and the secret at 30+ so an ordinary ``12:34`` in prose, a
#: timestamp or a ``partial:2/3`` status is left alone.
#:
#: ``AUTH PLAIN|LOGIN|XOAUTH2 <blob>`` — an SMTP authentication line. An SMTP
#: password has no shape of its own (it is whatever the mail provider issued),
#: so there is nothing to match on it directly; the AUTH line that carries it
#: does have one, and that is the line ``smtplib`` quotes back inside
#: ``SMTPAuthenticationError`` when a server rejects the credential. The
#: base64 after ``AUTH PLAIN`` decodes straight to the password.
#:
#: ``AUTH LOGIN`` is the reason this entry spans lines. That mechanism sends
#: nothing on the AUTH line itself: the server prompts, and the client answers
#: with the username and then the password as two SEPARATE base64 lines. A
#: single-line pattern matched ``AUTH LOGIN`` and stopped, leaving the
#: credential on the line after it — the shape was advertised as covering
#: ``AUTH LOGIN`` and covered only its announcement. So the run continues
#: through any following base64-only lines, which is exactly what a captured
#: conversation looks like and is not a shape ordinary prose takes.
#:
#: What follows the keyword has to look like a BLOB, not like a word: the first
#: cut took ``\S+`` and ate the sentence "the AUTH LOGIN mechanism is not
#: offered", which is the kind of false positive that costs an operator their
#: own error message. A real credential blob is base64 — long, or short and
#: padded — and an announcement with nothing after it has nothing to hide.
_AUTH_KEYWORD = r"AUTH\s+(?:PLAIN|LOGIN|XOAUTH2)"
_AUTH_BLOB = r"(?:[A-Za-z0-9+/_-]{16,}={0,2}|[A-Za-z0-9+/_-]{4,}={1,2})"

#: ``sk-``-prefixed API keys — OpenAI, OpenRouter and Anthropic all issue them,
#: and the fleet's whole LLM spend rides on one. 16+ trailing characters,
#: because the prefix alone is three letters that also begin ordinary words;
#: the word boundary in front is what keeps ``risk-weighted-average`` and
#: ``task-management-service`` out of the match.
#: Tightened 2026-09-15: the old ``[A-Za-z0-9_-]{16,}`` matched
#: ``sk-learn-compatible-estimators``, because an English hyphenated phrase is
#: long and made of the same characters.
#:
#: The discriminator is not length — it is that a key is not WORDS. The negative
#: lookahead rejects a tail that is entirely lower-case words joined by hyphens,
#: which every such phrase is and no issued key is: ``sk-or-v1-<hex>``,
#: ``sk-proj-<mixed>`` and ``sk-ant-api03-<mixed>`` all carry digits or capitals.
_API_KEY = r"\bsk-(?![a-z]+(?:-[a-z]+)*(?![\w-]))[A-Za-z0-9_-]{16,}"

#: Words that mean "credential" on their own, wherever a name ends in one.
#: A password has no shape of its own — it is whatever the provider issued — so
#: for a whole class of secrets the name on the left of the ``=`` is the only
#: thing there is to match on. ``SECRET`` and ``PASSWORD`` are unambiguous in
#: English; a name ending in either is not describing anything else.
_UNAMBIGUOUS_WORD = r"(?:SECRET|SECRETS|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|CREDENTIALS)"

#: The compounds in which ``KEY`` is an ordinary English noun rather than a
#: credential. A DENY-list, and the direction matters — it was an allow-list of
#: "authority qualifiers" (``API``, ``AUTH``, ``SIGNING``, …) for exactly one
#: round, and that made ``GITHUB_TOKEN``, ``VAULT_TOKEN``, ``DEPLOY_KEY``,
#: ``SSH_KEY`` and a dozen more invisible: a real credential name usually has no
#: qualifier at all. Tuning against false positives alone produces that every
#: time, so the rule is now "a key is a credential unless it is one of these",
#: and the positive list in ``tests/test_secret_redaction.py`` is what keeps the
#: other direction honest.
#:
#: Every entry is a false positive observed in a real log line. ``public_key``
#: is the one that mattered most: a public key is not a secret, and a rule that
#: ate only its first token left half of it visible — redaction that neither
#: protects nor informs.
_KEY_NOUNS = (
    "SORT",
    "PRIMARY",
    "FOREIGN",
    "PARTITION",
    "SHARD",
    "ROW",
    "GROUP",
    "CACHE",
    "IDEMPOTENCY",
    "PUBLIC",
    "COMPOSITE",
    "NATURAL",
)
_KEY_IS_A_NOUN = "(?:" + "|".join(_KEY_NOUNS) + ")"

#: Trailing words that turn a credential name into a name ABOUT credentials.
#: ``ROBOTHOR_KEY_POOL_SIZE`` is a count, not a key; ``*_TOKEN_PATH`` is a
#: filename. Without this the rotation suffix below would swallow them.
_ABOUT_NOT_THE_THING = (
    r"(?:POOL|SIZE|COUNT|LEN|LENGTH|PREFIX|SUFFIX|PATH|FILE|DIR|NAME|ID|TYPE|ALG|ALGO"
    r"|FORMAT|ENABLED|DISABLED|MODE|TTL|COLUMN|FIELD|ORDER|SOURCE|BACKEND|PROVIDER|BUDGET)"
)

#: At most eight segments, at most forty characters each. NOT a taste: an
#: unbounded ``(?:[A-Za-z0-9]+[-_])*`` backtracks over every split of a long
#: hyphenated run, and ``redact("ab-" * 3000 + "=")`` took 0.54s. Bounded, the
#: work per start position is constant and the whole pass is linear — which it
#: has to be, because ``/api/logs`` runs it over up to 1000 journal lines per
#: request.
_NAME_PREFIX = r"(?:[A-Za-z0-9]{1,40}[-_]){0,8}"
_KEY_PREFIX = r"(?:[A-Za-z0-9]{1,40}[-_]){0,7}"

#: ``PGPASSWORD`` is libpq's own spelling and has no separator at all, so the
#: word may be glued to a short prefix. Bounded to keep the pass linear.
_GLUED = r"[A-Za-z]{0,12}"

#: A rotated or superseded slot: ``OPENROUTER_API_KEY_2``, ``GITHUB_TOKEN_OLD``.
#: The trailing segment used to defeat the word boundary and the whole name
#: missed. Guarded by :data:`_ABOUT_NOT_THE_THING` so ``…_KEY_POOL_SIZE`` does
#: not become a key by acquiring a suffix. The inner lookahead is
#: ``(?![A-Za-z0-9])`` rather than ``\b`` because ``\b`` does not fire between a
#: letter and an underscore — which is precisely the ``_POOL_SIZE`` case.
_ROTATION_SUFFIX = rf"(?:[-_](?!{_ABOUT_NOT_THE_THING}(?![A-Za-z0-9]))[A-Za-z0-9]{{1,8}})?"

#: ``TOKEN`` takes no qualifier and no deny-list. Round 0 produced eleven
#: ``*_KEY`` false positives and not one ``*_TOKEN`` — "token" in isolation is
#: not an English noun the way "key" is, and every ``X_TOKEN`` this platform or
#: its CI has ever set is a credential.
_TOKEN_NAME = rf"{_NAME_PREFIX}TOKEN"

#: ``KEY`` needs at least one leading segment, so a bare ``key=value`` is prose,
#: and that segment must not be one of the ordinary nouns above.
_KEY_NAME = rf"{_KEY_PREFIX}(?!{_KEY_IS_A_NOUN}[-_]KEY)[A-Za-z0-9]{{1,40}}[-_]KEY"

#: ``SECRET``/``PASSWORD`` stay unqualified, and may be glued (``PGPASSWORD``).
_UNAMBIGUOUS_NAME = rf"{_NAME_PREFIX}{_GLUED}{_UNAMBIGUOUS_WORD}"

#: Where a VALUE ends. Whitespace, a comma or a semicolon separate one
#: assignment from the next; the quote/bracket/angle characters are structural,
#: and eating them is how a redacted assignment inside a JSON string took the
#: closing quote and brace with it and left the audit CSV's ``details`` cell
#: unparseable. An export that mangles its own details is an integrity problem.
_VALUE_END = r"\s,;\"'}\]>)"

#: ``NAME=value``. The separator is ``=`` and only ``=``: ``TOKEN: expected`` in
#: prose is a sentence, and a ``:`` rule would eat the word after it.
#:
#: The name is captured so the replacement can keep it — "which variable" is
#: what the operator needs from the line, and "what it was set to" is what they
#: must not get — and the QUOTE is captured so a quoted value is replaced
#: quotes and all, leaving the surrounding JSON or shell line structurally
#: intact.
_ASSIGNMENT = re.compile(
    rf"(?P<name>\b(?:{_KEY_NAME}|{_TOKEN_NAME}|{_UNAMBIGUOUS_NAME}){_ROTATION_SUFFIX}\b)"
    r"\s*=\s*"
    rf"(?:(?P<quote>[\"'])(?P<quoted>[^\"'\n]{{1,4096}})(?P=quote)"
    rf"|(?P<value>[^{_VALUE_END}]{{1,4096}}))",
    re.IGNORECASE,
)


#: Values that are a REFERENCE to a credential rather than one.
#:
#: ``SSH_KEY=~/.ssh/id_ed25519`` is a path, ``GITHUB_TOKEN=$(gh auth token)`` is
#: a command, ``KEY=${OTHER}`` is a variable. Redacting these loses the agent
#: information it needs later in the session and, for the command form, leaves
#: syntactically broken text in the history — the round-2 redactor turned
#: ``$(gh auth token)`` into ``<redacted> auth token)``.
#:
#: A path can still hold a secret in its NAME, which is what ``secret_paths``
#: is for; this is only about not mangling the line.
_VALUE_IS_A_REFERENCE = re.compile(
    r"""^(?:
        [~./]                 # ~/.ssh/id_ed25519, ./key, /etc/…
        | \$[({]              # $(gh auth token), ${OTHER}
        | \$[A-Za-z_]         # $OTHER
        | %[A-Za-z_]           # %OTHER% on Windows
    )""",
    re.VERBOSE,
)


def _redact_assignment(match: re.Match[str]) -> str:
    name = match.group("name")
    quote = match.group("quote")
    body = match.group("quoted") if quote else match.group("value")
    if body and _VALUE_IS_A_REFERENCE.match(body):
        # A pointer to the credential, not the credential.
        return match.group(0)
    if body == PLACEHOLDER or (
        body == PLACEHOLDER[:-1] and match.string.startswith(PLACEHOLDER[-1], match.end())
    ):
        # Already redacted. The value class stops before ``>``, so the second
        # pass of a checkpoint restore read ``<redacted`` and left ``>>``.
        return match.group(0)
    if quote:
        return f"{name}={quote}{PLACEHOLDER}{quote}"
    return f"{name}={PLACEHOLDER}"


#: Vendor token formats, by the prefix their issuer publishes.
#:
#: Added 2026-09-15. Until then this module could only see a credential inside
#: an ``NAME=value`` assignment or an ``Authorization`` header, which is right
#: for a log line and wrong for the thing that now passes through here: a
#: credential a PERSON typed into a chat message. The operator pastes
#: ``ghp_…`` with no name beside it, and the message is persisted, replayed to
#: the provider on every later turn, and exported into a fine-tuning corpus.
#:
#: This is a list of VENDOR formats, not of our own names — the distinction is
#: what keeps it from being the drift defect. GitHub does not change what a PAT
#: starts with when we add a setting.
_VENDOR_TOKEN = (
    # ``[A-Za-z0-9_]`` rather than ``[A-Za-z0-9]``: a real PAT carries no
    # underscore after the prefix, but a redactor that stops at the first one
    # leaves the tail of whatever was pasted visible, which is the
    # ``public_key`` mistake again — redaction that neither protects nor
    # informs. The prefix is distinctive enough to carry the wider class.
    r"\bgh[pousr]_[A-Za-z0-9_]{16,}",
    r"\bgithub_pat_[A-Za-z0-9_]{16,}",
    r"\bglpat-[A-Za-z0-9_-]{16,}",
    r"\bsk_(?:live|test)_[A-Za-z0-9_]{16,}",
    r"\brk_live_[A-Za-z0-9]{16,}",
    r"\bshpat_[A-Za-z0-9]{16,}",
    r"\bdop_v1_[A-Za-z0-9]{16,}",
    r"\bnpm_[A-Za-z0-9]{16,}",
    r"\bhf_[A-Za-z0-9]{16,}",
    r"\bpypi-[A-Za-z0-9_-]{16,}",
    r"\bA(?:KIA|SIA)[A-Z0-9]{16,}",
    r"\bAIza[A-Za-z0-9_-]{30,}",
    r"\bya29\.[A-Za-z0-9_-]{20,}",
    # Google OAuth: a refresh token (``1//`` then an opaque run) and a client
    # secret (``GOCSPX-``), both in the authorized-user file the Workspace CLI
    # reads. The refresh token never expires on its own.
    r"(?<![\w/:])1//[A-Za-z0-9_-]{20,}",
    r"\bGOCSPX-[A-Za-z0-9_-]{20,}",
    r"\bSG\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}",
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
)

#: A URL carrying ``user:password@``. A DSN is the one credential shape that
#: hides in a setting nobody calls secret: ``ROBOTHOR_DB_HOST`` accepts a full
#: ``postgresql://alice:…@db/genus`` and the settings package builds a pool from
#: it, so the name gate — which can only see the name — lets it into every
#: agent's shell. Only the userinfo run is taken; the host and path stay
#: readable, because an operator debugging a connection needs them.
_URL_USERINFO = r"(?<=://)[^/@\s:]+:[^/@\s]+(?=@)"

_SHAPES = (
    r"xox[abceprs]-[\w-]+",
    r"xapp-[\w-]+",
    # ``Bearer <token>`` — with a TOKEN-shaped tail, not ``\S+``. The loose form
    # ate the next English word, so "use Bearer authentication for the API"
    # became "use <redacted> for the API". A real bearer token is a long opaque
    # run; an English word after "Bearer" is prose, and mangling it costs an
    # agent information later in the same session for no security gain.
    r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}",
    r"\b\d{5,}:[A-Za-z0-9_-]{30,}",
    _API_KEY,
    _URL_USERINFO,
    *_VENDOR_TOKEN,
    rf"{_AUTH_KEYWORD}(?:[ \t]+{_AUTH_BLOB})?(?:[ \t]*\r?\n{_AUTH_BLOB})+",
    rf"{_AUTH_KEYWORD}[ \t]+{_AUTH_BLOB}",
)

_CREDENTIAL_SHAPED = re.compile("|".join(_SHAPES), re.IGNORECASE)

#: A JSON member whose KEY names a credential (``"api_key"``, ``"access_token"``,
#: ``"password"``, ``"apiKey"``, an OAuth file's ``"client_secret"`` and
#: ``"refresh_token"``) and whose value is a non-empty string. Such a value often
#: has no shape of its own (an older client secret is a bare opaque run), so the
#: key is all there is. The names are the ``NAME=value`` classes plus camelCase
#: ``…Token`` / ``…Key``, matched as the WHOLE key, so ``"max_tokens"``,
#: ``"token_type"`` and ``"sortKey"`` keep their values.
#:
#: Two encoding depths: the file as printed, and the same file inside a string
#: of a larger JSON document (``\"api_key\": \"…\"``), such as a serialized tool
#: result. At each depth the value is read token by token, escapes included
#: (``\"``, ``\\``, ``é``, ``\/``), up to its own closing quote, so a
#: password with a quote or a backslash in it goes whole. The value is replaced
#: inside its quotes, so the document still parses. A third depth is not read.
_JSON_DEPTH_1 = r'[^"\\\n]|\\[^\n]'
_JSON_DEPTH_2 = r'[^"\\\n]|\\\\(?:\\["\\]|[^"\\\n])|\\[^"\\\n]'
#: The noun check sits right before ``Key``, as the snake form's does before
#: ``_KEY``: ``sshPublicKey`` is a public key whatever qualifies it. The noun
#: must be a whole camelCase word, either capitalized (``userRowKey``) or the
#: first word of the key (``rowKey``, after its opening quote), so
#: ``escrowKey`` is not a ``rowKey``.
_CAMEL_KEY_IS_NOT_A_NOUN = "".join(
    rf'(?<!"{noun.lower()})(?<!{noun.capitalize()})' for noun in _KEY_NOUNS
)
_CAMEL_CREDENTIAL_NAME = rf"(?-i:[a-z][a-zA-Z0-9]{{0,40}}(?:Token|{_CAMEL_KEY_IS_NOT_A_NOUN}Key))"
#: Names that end like a credential but say where one lives or how much of it
#: is left: a URL, an ARN, a version, a budget, a cursor through results.
_JSON_NAME_IS_ABOUT = "".join(
    rf"(?<!{word})"
    for word in (
        "[-_]budget",
        "[-_]uri",
        "[-_]url",
        "[-_]endpoint",
        "[-_]arn",
        "[-_]version",
        "pagetoken",
        "page[-_]token",
        "synctoken",
        "sync[-_]token",
        "nexttoken",
        "next[-_]token",
        "continuationtoken",
        "continuation[-_]token",
    )
)
_JSON_CREDENTIAL = re.compile(
    r'(?P<head>(?P<esc>\\)?"'
    # Cheap rejection first: most keys name no credential at all.
    r"(?=[\w-]{0,400}?(?:TOKEN|KEY|SECRET|PASS|CREDENTIAL))"
    rf"(?P<name>(?:{_KEY_NAME}|{_TOKEN_NAME}|{_UNAMBIGUOUS_NAME}|{_CAMEL_CREDENTIAL_NAME})"
    rf"{_ROTATION_SUFFIX})"
    rf"{_JSON_NAME_IS_ABOUT}"
    r'(?(esc)\\)"\s*:\s*(?(esc)\\)")'
    rf"(?P<value>(?:(?(esc)(?:{_JSON_DEPTH_2})|(?:{_JSON_DEPTH_1}))){{1,4096}})"
    r'(?=(?(esc)\\)")',
    re.IGNORECASE,
)

#: The OAuth credentials-file fields: always a credential, whatever the value.
_OAUTH_FILE_FIELDS = frozenset({"refresh_token", "client_secret"})

#: A JSON value that is a reference as a WHOLE: ``${API_KEY}``, ``$API_KEY``,
#: ``$(gh auth token)``, ``%API_KEY%``, or a path with at least two segments
#: (``~/.ssh/id_ed25519``). Stricter than :data:`_VALUE_IS_A_REFERENCE`, which
#: looks only at the first character: a generated password may start with
#: ``.``, ``~`` or ``/``.
_JSON_REFERENCE = re.compile(
    r"""^(?:
        \$\{[A-Za-z_][A-Za-z0-9_]*(?::?[-=?+][^}]*)?\}
        | \$[A-Za-z_][A-Za-z0-9_]*
        | \$\([^()]*\)
        | %[A-Za-z_][A-Za-z0-9_]*%
        | (?:~|\.{1,2})?/[\w.@+-]+(?:/[\w.@+-]*)+
    )$""",
    re.VERBOSE,
)


def _decoded_json_value(value: str, *, depth: int) -> str:
    """A member's value as the file meant it: ``d\\u00e9mo`` is ``démo``.

    The checks below count characters and character classes, and an escape
    adds digits and length that the value does not have. Undecodable text is
    judged as it stands.
    """
    try:
        for _ in range(depth):
            value = json.loads(f'"{value}"')
    except ValueError:
        return value
    return value


def _redact_json_members(text: str, *, result: bool) -> str:
    return _JSON_CREDENTIAL.sub(lambda m: _redact_json_member(m, result=result), text)


def _redact_json_member(match: re.Match[str], *, result: bool) -> str:
    value = match.group("value")
    if match.group("name").lower() not in _OAUTH_FILE_FIELDS:
        decoded = _decoded_json_value(value, depth=2 if match.group("esc") else 1)
        # ``"ssh_key": "~/.ssh/id_ed25519"`` points at the credential, and a
        # tool result is data the agent may write back: the same rule as the
        # ``NAME=value`` pass over results.
        if _JSON_REFERENCE.match(decoded) or (
            result
            and not _value_looks_like_a_credential(decoded, quoted=True, reference=_JSON_REFERENCE)
        ):
            # Kept, but the value may itself hold a serialized document whose
            # members the outer match swallowed: ``"credentials": "{\\"client_secret\\"…"``.
            return match.group("head") + _redact_json_members(value, result=result)
    return match.group("head") + PLACEHOLDER


def _redact_shapes(text: str, *, result: bool = False) -> str:
    """The JSON-member pass, then every credential shape."""
    members = _redact_json_members(text, result=result)
    return _CREDENTIAL_SHAPED.sub(PLACEHOLDER, members)


# ── known values ─────────────────────────────────────────────────────────────
#
# The exception to "shapes, not values" above, and a narrow one: a credential
# this process has been HANDED and stored. A weather or maps key is often 32
# bare hex characters with no prefix, so the shape pass cannot see it; once the
# vault holds it the process knows the exact characters, and every later
# ``redact`` takes them out. Registered by ``vault_set`` only.

#: Shorter than this is not registered: a short value is an ordinary word, and
#: redacting it would eat text out of every log line on the instance.
MIN_KNOWN_VALUE_CHARS = 8

#: How many values are held. Oldest first out. The process already holds each
#: one in the vault cache; this bounds how many it holds HERE.
MAX_KNOWN_VALUES = 256

_known_lock = threading.Lock()
_known: OrderedDict[str, str] = OrderedDict()
#: Longest first, so a value that contains another is replaced whole. Rebuilt
#: on every registration; read without the lock as an immutable snapshot.
_known_snapshot: tuple[tuple[str, str], ...] = ()


def redact_known_value(text: str, value: str, replacement: str) -> str:
    """``text`` with every occurrence of ``value`` replaced."""
    if not text or not value:
        return text
    return text.replace(value, replacement)


def register_known_value(value: str, *, fingerprint: str) -> bool:
    """Redact ``value`` from every later :func:`redact` call, as its fingerprint.

    Returns False, and registers nothing, for a value under
    :data:`MIN_KNOWN_VALUE_CHARS` once stripped.
    """
    global _known_snapshot  # noqa: PLW0603
    cleaned = (value or "").strip()
    if len(cleaned) < MIN_KNOWN_VALUE_CHARS:
        return False
    with _known_lock:
        _known.pop(cleaned, None)
        _known[cleaned] = f"<redacted:{fingerprint}>"
        while len(_known) > MAX_KNOWN_VALUES:
            _known.popitem(last=False)
        _known_snapshot = tuple(sorted(_known.items(), key=lambda kv: -len(kv[0])))
    return True


def forget_known_values() -> None:
    """Drop every registered value. For the suite."""
    global _known_snapshot  # noqa: PLW0603
    with _known_lock:
        _known.clear()
        _known_snapshot = ()


def known_value_count() -> int:
    return len(_known_snapshot)


def _redact_known(text: str) -> str:
    for value, replacement in _known_snapshot:
        if value in text:
            text = text.replace(value, replacement)
    return text


def redact(text: str) -> str:
    """``text`` with every credential-shaped run replaced by :data:`PLACEHOLDER`.

    Two passes, in this order. The named-assignment pass runs FIRST so that
    ``OPENROUTER_API_KEY=sk-…`` keeps its variable name: the shape pass would
    otherwise reach the ``sk-`` value on its own and produce the same safety
    with less information. The shape pass then catches everything with a
    credential shape of its own, assignment or not.

    Never raises and never returns ``None``: every caller is on a path that is
    already reporting a failure, and a redactor that could fail there would be
    the second bug in one line.

    What it returns is a REDACTION and nothing else. For one release it also
    ran the autonomy chat backstop, which appended
    ``[Payment details were withheld from chat. Enroll securely at
    /account/autonomy.]`` to whatever it touched. That sentence is product
    prose on a platform-wide primitive: it fired on every Luhn-valid 12-19
    digit run — every IMEI is Luhn-valid by construction, and tracking and
    order numbers hit it too — and, being ``[...]``-shaped, let any merchant
    page or inbound message inject a pseudo-system line into the model's
    context just by containing a long number. The payment backstop now lives
    only at the chat-intake boundary that wants it
    (:func:`robothor.autonomy.intake.protect_payment_text`).
    """
    if not text:
        return text
    try:
        # A ``/secure`` line is an explicit secret marker, so the payload after
        # it goes — as a plain placeholder. Truncating a log at an attacker's
        # ``/secure`` and replacing the tail with an advisory sentence was the
        # same injection surface as the payment prose.
        known = _redact_known(text) if _known_snapshot else text
        named = _ASSIGNMENT.sub(_redact_assignment, cut_private_input(known))
        return _redact_shapes(named)
    except Exception:  # noqa: BLE001 - pragma: no cover - a regex that cannot fail
        # If this ever somehow raises, printing nothing beats printing a token.
        return PLACEHOLDER


def _redact_stored_tool_text(text: str) -> str:
    """:func:`redact` for a tool turn in a STORED copy (checkpoint, history, export).

    The strict ``NAME=value`` pass of :func:`redact`: a stored copy outlives
    the turn, so ``PASSWORD=hunter2x`` goes even though the live result kept
    it. JSON members get the tool-result judgement, so a file the agent read
    (``{"password": "test"}``) reads the same after a resume.
    """
    if not text:
        return text
    try:
        known = _redact_known(text) if _known_snapshot else text
        named = _ASSIGNMENT.sub(_redact_assignment, cut_private_input(known))
        return _redact_shapes(named, result=True)
    except Exception:  # noqa: BLE001 - pragma: no cover - a regex that cannot fail
        return PLACEHOLDER


#: argparse's own wording, and the only message whose tail is raw ``argv``.
_UNRECOGNIZED_RE = re.compile(r"(unrecognized arguments:\s*)(.+)\Z", re.IGNORECASE | re.DOTALL)


def _scrub_argument(token: str) -> str:
    """One ``argv`` token with any value in it replaced.

    A token that does not start with ``-`` is a value outright. One that does
    may still carry a value after ``=`` (``--smtp-passwrd=hunter2``), and the
    half before the ``=`` is the flag name the operator needs to see.
    """
    if not token.startswith("-"):
        return PLACEHOLDER
    name, sep, value = token.partition("=")
    return f"{name}={PLACEHOLDER}" if sep and value else token


def redact_unrecognized_arguments(message: str) -> str:
    """Take the VALUES out of argparse's "unrecognized arguments" message.

    :func:`redact` handles credentials with a shape. An SMTP password has none
    — it is whatever the mail provider issued — so ``genus channel add email
    --smtp-passwrd hunter2``, one letter wrong, printed it verbatim to stderr
    from the very command whose job is to keep a credential off a command line.
    ``--bot-tokn xoxb-…`` was only ever caught because Slack tokens have a
    prefix.

    So this scrubs by POSITION rather than by shape, and only inside the one
    message whose tail is raw ``argv``: every token there that is not a flag
    name is replaced. The flag names survive, because the typo is what the
    operator has to see, and the fix is to retype the flag — not the value,
    which was already published to ``ps`` and the shell history the moment the
    command ran. This closes the hole for every verb at once rather than per
    credential.

    Any other message is returned untouched: a redactor that ate an ordinary
    error would trade one unusable outcome for another.
    """
    if not message:
        return message
    try:
        match = _UNRECOGNIZED_RE.search(message)
        if match is None:
            return message
        scrubbed = " ".join(_scrub_argument(token) for token in match.group(2).split())
        return message[: match.start(2)] + scrubbed
    except Exception:  # noqa: BLE001 - pragma: no cover - printing nothing beats a token
        return PLACEHOLDER


# ── tool arguments ───────────────────────────────────────────────────────────

#: Parameters that HOLD a credential without being NAMED like one. There is
#: exactly one shape of these — a tool whose whole job is to store a secret,
#: where the argument is honestly called ``value`` — and the guard in
#: ``robothor/engine/tests/test_vault_set_is_redacted.py`` reads the engine's
#: tool schemas and fails if a new tool declares such a parameter without
#: appearing here. That guard is what keeps this from becoming the
#: hand-maintained list that drifts away from what it describes.
SECRET_TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    "vault_set": frozenset({"value"}),
}


def _argument_reads_as_a_credential(name: str) -> bool:
    """Whether a parameter NAME says it holds a credential.

    Reuses the assignment matcher above rather than adding a second opinion: a
    probe of ``<name>=<innocuous value>`` is redacted exactly when the name is
    one this module already recognises.
    """
    probe = f"{name}=placeholder-value-1234567890"
    return redact(probe) != probe


def redact_assistant_turn(message: Any) -> Any:
    """A copy of one chat message with any credential in its tool calls taken.

    The credential does not reach the engine through ``tool_input``; it reaches
    it through the assistant's own echo. When a model calls ``vault_set``, the
    provider's reply carries ``tool_calls[].function.arguments`` as a JSON
    string containing the value, and that message is appended to
    ``session.messages`` — which is re-sent to the provider on every subsequent
    turn, copied into the LLM_CALL step under ``ROBOTHOR_RECORD_ASSISTANT_TURNS``,
    and serialised into the ShareGPT trajectory when sampling is on.

    Arguments are parsed as JSON and redacted per argument, so the tool NAME
    and the vault KEY survive: the verification pass and the run viewer read
    this to say what the agent did, and a turn redacted wholesale says nothing.
    Arguments that are not JSON get the ordinary text pass.

    Never mutates its input.
    """
    if not isinstance(message, dict):
        return message
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        return message

    cleaned_calls: list[Any] = []
    changed = False
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict):
            cleaned_calls.append(call)
            continue
        raw = function.get("arguments")
        if not isinstance(raw, str) or not raw:
            cleaned_calls.append(call)
            continue
        name = str(function.get("name", "") or "")
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            scrubbed = redact(raw)
        else:
            scrubbed = (
                json.dumps(redact_tool_arguments(name, parsed))
                if isinstance(parsed, dict)
                else redact(raw)
            )
        if scrubbed == raw:
            cleaned_calls.append(call)
            continue
        changed = True
        cleaned_calls.append({**call, "function": {**function, "arguments": scrubbed}})

    if not changed:
        return message
    return {**message, "tool_calls": cleaned_calls}


def redact_message(message: Any) -> Any:
    """A copy of one chat message with credentials taken out of its text too.

    For the messages a PERSON wrote. The operator pastes a token into Telegram;
    the model has to see it once, or it cannot store it — but after that turn
    the message is appended to the session history, persisted, and replayed to
    the provider for as long as the session lives. So the rule is: the current
    turn may see it, nothing after may, and this is what the "after" path
    calls.

    Redacts the text, not the message. "here is the token: <redacted>" keeps an
    operator's own history readable, which a wholesale redaction would not.
    """
    if not isinstance(message, dict):
        return message
    cleaned = redact_assistant_turn(message)
    # A tool turn keeps the strict ``NAME=value`` rule, but its JSON members
    # are judged as a tool result's, so a resumed agent reads the same file.
    scrub = _redact_stored_tool_text if cleaned.get("role") == "tool" else redact
    content = cleaned.get("content")
    if isinstance(content, str) and content:
        scrubbed = scrub(content)
        if scrubbed != content:
            cleaned = {**cleaned, "content": scrubbed}
    elif isinstance(content, list):
        # Multimodal content: ``[{"type": "text", "text": …}, {"type":
        # "image_url", …}]``. Only ``str`` content was handled, so a list row
        # went through untouched — latent while no history append builds one,
        # and `session.py` already builds this shape for the current turn and
        # the attachments work will put it in a history.
        parts = [
            {**part, "text": scrub(part["text"])}
            if isinstance(part, dict) and isinstance(part.get("text"), str)
            else part
            for part in content
        ]
        if parts != content:
            cleaned = {**cleaned, "content": parts}
    return cleaned


def redact_tool_arguments(tool_name: str, arguments: Any) -> Any:
    """A copy of ``arguments`` with any credential replaced by the placeholder.

    ``session.record_tool_call`` writes tool arguments into
    ``agent_run_steps.tool_input`` — a row that outlives the run and is read by
    the verification pass, the guardrail engine and the run viewer. ``vault_set``
    puts a credential in those arguments by design, so without this the one tool
    whose job is to keep a secret would be the one tool that leaks it.

    Redacts by ARGUMENT, never wholesale: the verification pass reads
    ``tool_input`` to decide whether a run did what it claimed, and a step whose
    every argument is ``<redacted>`` cannot be verified. The KEY a ``vault_set``
    wrote stays readable for the same reason — an operator has to be able to see
    which row changed.

    Redacts the EFFECTIVE tool's arguments, not the wrapper's: on a deferred run
    the model reaches ``vault_set`` as ``tool_call {name: vault_set, arguments:
    {…}}``, and every site that calls this sees the name ``tool_call``. See
    :func:`_redact_call`.

    Never mutates its input: the handler has already run by the time this is
    called, but a redactor that edited in place would be one refactor away from
    redacting a credential before the vault got it.
    """
    if not isinstance(arguments, dict):
        return arguments
    return _redact_call(tool_name, arguments, 0)


#: How deep a nested argument is followed. Past it, the value is the placeholder:
#: nothing legitimate nests this far, and a redactor that gave up by passing the
#: rest through would be the hole it exists to close.
_MAX_ARGUMENT_DEPTH = 16


def _redact_call(tool_name: str, arguments: dict[Any, Any], depth: int) -> dict[str, Any]:
    """One call's arguments, redacted as the tool ``tool_name`` would need.

    A dict that carries a string ``name`` and an ``arguments`` field is a call
    to that named tool — ``tool_call {name: vault_set, arguments: {…}}`` on a
    deferred run, or a wrapper of a wrapper — so its ``arguments`` are redacted
    as the EFFECTIVE tool's, not the wrapper's. Everything else nested is
    followed too: a credential one level down is still a credential.
    """
    # Stripped as the dispatcher strips it: ``tool_call`` runs `` vault_set``.
    named = SECRET_TOOL_ARGUMENTS.get(tool_name.strip(), frozenset())
    inner = arguments.get("name")
    inner_name = inner if isinstance(inner, str) and "arguments" in arguments else None
    cleaned: dict[str, Any] = {}
    for key, value in arguments.items():
        if key in named or _argument_reads_as_a_credential(str(key)):
            cleaned[key] = PLACEHOLDER
        elif key == "arguments" and inner_name is not None:
            cleaned[key] = _redact_wrapped_arguments(inner_name, value, depth + 1)
        else:
            # A credential the model pasted into an ordinary argument still
            # goes; this is the same pass every log line already gets.
            cleaned[key] = _redact_value(value, depth + 1)
    return cleaned


def _redact_wrapped_arguments(tool_name: str, value: Any, depth: int) -> Any:
    """A wrapper's ``arguments``: an object, or the JSON string of one."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return redact(value)
        if isinstance(parsed, str):
            # A JSON string of a JSON string: one more encoding is one more
            # level, and what it wraps is still a call's arguments.
            return json.dumps(_redact_wrapped_arguments(tool_name, parsed, depth + 1))
        if not isinstance(parsed, dict):
            return redact(value)
        if depth > _MAX_ARGUMENT_DEPTH:
            # Same rule as the dict branch: past the cap the whole call is
            # the placeholder, never a shape-only pass over its text.
            return PLACEHOLDER
        return json.dumps(_redact_call(tool_name, parsed, depth))
    if isinstance(value, dict) and depth <= _MAX_ARGUMENT_DEPTH:
        return _redact_call(tool_name, value, depth)
    return _redact_value(value, depth)


def _redact_value(value: Any, depth: int) -> Any:
    if isinstance(value, str):
        return redact(value)
    if not isinstance(value, (dict, list, tuple)):
        return value
    if depth > _MAX_ARGUMENT_DEPTH:
        return PLACEHOLDER
    if isinstance(value, dict):
        return _redact_call("", value, depth)
    return [_redact_value(item, depth + 1) for item in value]


#: Keys whose value is binary data in text form (an image), never prose: the
#: shape pass could cut a base64 run that happens to look like a token.
_BINARY_RESULT_KEYS = frozenset({"image_base64", "screenshot_base64"})

#: Deeper than any real tool result; past it the value is the placeholder.
_MAX_RESULT_DEPTH = 32


#: An unquoted assignment's right side that is code, not a value: a call or
#: subscript (``secrets.token_urlsafe(32``, ``os.environ[``), a dotted name, a
#: number, or a plain identifier with no digit in it (``parse``,
#: ``default_token``). A quoted value is a literal and never counts.
_VALUE_IS_CODE = re.compile(
    r"^(?:[A-Za-z_]\w*(?:\.\w+)+|[A-Za-z_][A-Za-z_]*|[-+]?\d[\d_.]*)$",
)
#: The callee of a call or subscript: only it is judged, whatever the arguments.
_CALLEE = re.compile(r"^([A-Za-z_][\w.]*)[(\[]")


def _class_of(ch: str) -> str:
    return "u" if ch.isupper() else "l" if ch.islower() else "d" if ch.isdigit() else "o"


def _callee_is_a_value(callee: str) -> bool:
    """Whether a "callee" is really an opaque value with a bracket after it.

    Only a single run with no ``.`` or ``_``, at least 10 characters, no
    lower-case word in it (three or more lower-case letters in a row, as in
    ``Ed25519PrivateKey`` or ``OAuth2Session``), and three or more switches
    between upper case, lower case and digits (``Xk92mQ7vLp04``). Every class,
    module or function name is code.
    """
    if "." in callee or "_" in callee or len(callee) < 10 or re.search(r"[a-z]{3,}", callee):
        return False
    switches = sum(
        1 for a, b in zip(callee, callee[1:], strict=False) if _class_of(a) != _class_of(b)
    )
    return switches >= 3


def _is_code(body: str) -> bool:
    """Whether an unquoted value is code (see :data:`_VALUE_IS_CODE`).

    A call is judged by its callee alone: ``secrets.token_urlsafe(32`` is code
    whatever its arguments, and so is ``Ed25519PrivateKey.generate(``; only a
    callee that is itself an opaque value (:func:`_callee_is_a_value`) is not.
    """
    call = _CALLEE.match(body)
    if call:
        return not _callee_is_a_value(call.group(1))
    return bool(_VALUE_IS_CODE.match(body))


def _value_looks_like_a_credential(
    body: str, *, quoted: bool, reference: re.Pattern[str] = _VALUE_IS_A_REFERENCE
) -> bool:
    """Whether an assignment's value is itself credential-like.

    At least 16 characters, not a reference, not code (unquoted only), and
    mixing at least two of lower case, upper case and digits. A placeholder
    like ``change-me-in-production`` is one class plus hyphens, and stays.
    """
    if len(body) < 16 or reference.match(body):
        return False
    if not quoted and _is_code(body):
        return False
    classes = sum(any(test(ch) for ch in body) for test in (str.islower, str.isupper, str.isdigit))
    return classes >= 2


def _redact_result_assignment(match: re.Match[str]) -> str:
    quote = match.group("quote")
    body = match.group("quoted") if quote else match.group("value")
    if not body or not _value_looks_like_a_credential(body, quoted=bool(quote)):
        return match.group(0)
    return _redact_assignment(match)


def redact_result_text(text: str) -> str:
    """:func:`redact` for text a tool returned: data, not a log line.

    The same known-value and credential-shape passes, but the ``NAME=value``
    pass only takes a value that itself looks like a credential. A tool result
    is often source code, and ``api_key = settings.api_key`` rewritten to
    ``api_key = <redacted>`` is code the model then edits and writes back
    into the person's files.
    """
    if not text:
        return text
    try:
        known = _redact_known(text) if _known_snapshot else text
        named = _ASSIGNMENT.sub(_redact_result_assignment, cut_private_input(known))
        return _redact_shapes(named, result=True)
    except Exception:  # noqa: BLE001 - pragma: no cover - a regex that cannot fail
        return PLACEHOLDER


def redact_tool_result(result: Any, _depth: int = 0) -> Any:
    """A copy of a tool result with every string passed through :func:`redact_result_text`.

    A tool that returns normally can still carry a credential: ``exec`` that
    prints a CLI credentials file, a provider error that echoes its request
    headers. Nothing stored or replayed may keep it, so the step writer, the
    effects writer, the live stream and the model's context all take this
    copy. Dict keys and non-string leaves are kept; an image's base64 is kept
    as data. Never mutates its input.
    """
    if _depth > _MAX_RESULT_DEPTH:
        return PLACEHOLDER
    if isinstance(result, str):
        return redact_result_text(result) if result else result
    if isinstance(result, dict):
        return {
            key: value if key in _BINARY_RESULT_KEYS else redact_tool_result(value, _depth + 1)
            for key, value in result.items()
        }
    if isinstance(result, (list, tuple)):
        return [redact_tool_result(value, _depth + 1) for value in result]
    return result


_SAFE_CREDENTIAL_STATUSES = frozenset(
    {
        "active",
        "inactive",
        "pending",
        "pending_review",
        "pending_verification",
        "expired",
        "revoked",
    }
)


def _ordinary_checkpoint_field(key: str, value: Any) -> bool:
    """An absent token has no value to hide. Never exempt arbitrary key strings."""
    if value is None or value == "":
        return True
    if not isinstance(value, str):
        return False
    name = key.lower()
    if name == "credential_status":
        return value in _SAFE_CREDENTIAL_STATUSES
    if name == "issue_key":
        return re.fullmatch(r"[A-Z][A-Z0-9_]{1,19}-[1-9][0-9]{0,12}", value) is not None
    if name == "project_key":
        return re.fullmatch(r"[A-Z][A-Z0-9_]{1,19}", value) is not None
    return False


def _checkpoint_named_values(
    value: Any, depth: int, found: set[str], tool: str | None = None
) -> None:
    """Collect sensitive fields in this payload only, including wrapped arguments."""
    if depth > _MAX_RESULT_DEPTH:
        return
    if tool and isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return
        _checkpoint_named_values(value, depth + 1, found, tool)
    elif isinstance(value, dict):
        named = SECRET_TOOL_ARGUMENTS.get((tool or "").strip(), frozenset())
        for key, item in value.items():
            if (
                isinstance(item, str)
                and item
                and item != PLACEHOLDER
                and (key in named or _argument_reads_as_a_credential(str(key)))
                and not _ordinary_checkpoint_field(str(key), item)
            ):
                found.add(item)
            nested = None
            if key == "tool_input":
                nested = value.get("tool_name")
            elif key == "arguments":
                nested = value.get("name")
            _checkpoint_named_values(
                item, depth + 1, found, nested if isinstance(nested, str) else None
            )
    elif isinstance(value, (list, tuple)):
        for item in value:
            _checkpoint_named_values(item, depth + 1, found)


def _replace_saved_echo(text: str, item: str) -> str:
    """Keep a short or common word from masking part of an unrelated word."""
    if len(item) >= MIN_KNOWN_VALUE_CHARS:
        return text.replace(item, PLACEHOLDER)
    chunks: list[str] = []
    start = 0
    at = text.find(item)
    while at >= 0:
        end = at + len(item)
        if not (at and text[at - 1].isalnum()) and not text[end : end + 1].isalnum():
            chunks.extend((text[start:at], PLACEHOLDER))
            start = end
        at = text.find(item, end)
    chunks.append(text[start:])
    return "".join(chunks)


def _redact_checkpoint_data(value: Any, depth: int, echoes: tuple[str, ...]) -> Any:
    if depth > _MAX_RESULT_DEPTH:
        return PLACEHOLDER
    if isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str) and "arguments" in value:
            value = redact_tool_arguments("", value)
        if isinstance(value.get("tool_name"), str) and "tool_input" in value:
            value = {
                **value,
                "tool_input": _redact_wrapped_arguments(value["tool_name"], value["tool_input"], 0),
            }
        return {
            key: PLACEHOLDER
            if _argument_reads_as_a_credential(str(key))
            and not _ordinary_checkpoint_field(str(key), item)
            else _redact_checkpoint_data(item, depth + 1, echoes)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_checkpoint_data(item, depth + 1, echoes) for item in value]
    if isinstance(value, str):
        # Do not compile credential values into the process-wide regex cache.
        for item in echoes:
            if item in value:
                # Substituted markers never become input to a shorter match.
                value = PLACEHOLDER.join(
                    _replace_saved_echo(part, item) for part in value.split(PLACEHOLDER)
                )
        return redact_result_text(value)
    return value


def redact_checkpoint_data(value: Any, *, related: Any = None) -> Any:
    """Redact named credentials and their echoes within one saved result.

    The result-text rules preserve typed redaction markers in tool output.
    An embedded tool invocation still needs the effective tool's argument rules.
    """
    named: set[str] = set()
    _checkpoint_named_values(value, 0, named)
    if related is not None:
        _checkpoint_named_values(related, 0, named)
    # A step's output_text is often str(tool_result), while wrappers can
    # serialize the same value as a JSON string. Match both saved forms.
    echoes = (
        named
        | {repr(item)[1:-1] for item in named}
        | {
            json.dumps(item, ensure_ascii=ascii_only)[1:-1]
            for item in named
            for ascii_only in (False, True)
        }
    )
    return _redact_checkpoint_data(value, 0, tuple(sorted(echoes, key=len, reverse=True)))


#: An opaque run: 32 or more of the characters keys are made of (hex,
#: base64url, ``+``), with a letter and a digit in it. A bare 32-hex weather
#: key has no shape the shape pass can see. Not for logs or tool results,
#: where git SHAs and checksums are information; only for what a PERSON typed
#: once it is at rest. A canonical UUID is an identifier and is kept.
_OPAQUE_RUN = re.compile(
    r"(?<![A-Za-z0-9_+=-])(?=[A-Za-z0-9_+-]*\d)(?=[A-Za-z0-9_+-]*[A-Za-z])[A-Za-z0-9_+-]{32,}={0,2}(?![A-Za-z0-9_+=-])"
)
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


#: A Telegram file id: base64url, 60-100 characters, a known type prefix.
_TELEGRAM_FILE_ID = re.compile(r"^(?:AgAC|AwAC|BAAC|BQAC|CAAC|CQAC|DQAC)[A-Za-z0-9_-]{56,96}$")
#: Within three words before a run: the label or verb that says what it is.
_WITHIN_THREE_WORDS = r"\b\W*(?:\S+\s+){0,2}\S*$"
#: An identifier label: any run after it is kept.
_ID_LABEL = re.compile(
    r"\b(?:file_id|message_id|trace|trace_id|run_id)" + _WITHIN_THREE_WORDS, re.IGNORECASE
)
#: A commit label or git verb: a 40-hex run after it is a commit.
_COMMIT_LABEL = re.compile(
    r"\b(?:commit|sha|sha1|revert|cherry-pick|checkout|bisect|rebase|show|diff)"
    + _WITHIN_THREE_WORDS,
    re.IGNORECASE,
)
#: A digest label: a 64-hex run after it is a SHA-256 digest.
_DIGEST_LABEL = re.compile(r"\b(?:sha256|digest)" + _WITHIN_THREE_WORDS, re.IGNORECASE)
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
#: Where a sentence or line ends: a label before it does not name the run after.
_SENTENCE_END = re.compile(r"[.!?;](?=\s)|\n")


def _is_a_reference(run: str, before: str) -> bool:
    """A UUID, a Telegram file id, a run an identifier label names, a 40-hex
    commit after a commit label or git verb, or a 64-hex digest after
    ``sha256``/``digest``. A bare hex run is also the shape of ``openssl rand
    -hex``, a webhook signing secret or a legacy token, so with no label it is
    not kept. A label only counts in the run's own sentence. (A short 7-12
    character SHA never reaches the opaque run.)"""
    if _UUID.match(run) or _TELEGRAM_FILE_ID.match(run):
        return True
    before = _SENTENCE_END.split(before[-80:])[-1]
    if _ID_LABEL.search(before):
        return True
    if _HEX40.match(run) and _COMMIT_LABEL.search(before):
        return True
    return bool(_HEX64.match(run) and _DIGEST_LABEL.search(before))


def redact_opaque_runs(text: str) -> str:
    """``text`` with every opaque run (see :data:`_OPAQUE_RUN`) replaced.

    What a person points at is kept (:func:`_is_a_reference`). Any other hex
    run of 32 or more, or mixed-class run, is replaced.
    """
    if not text:
        return text

    def _replace(match: re.Match[str]) -> str:
        run = match.group(0)
        return run if _is_a_reference(run, text[: match.start()]) else PLACEHOLDER

    return _OPAQUE_RUN.sub(_replace, text)


# ─── Personal data in error text ──────────────────────────────────────────
#
# Error text a provider, plugin or remote API wrote routinely names the record
# it failed on, and that record is often a person. A log reason and a failure
# report must not carry them. Closed and conservative, like the credential
# shapes above: an email address, and a phone number that is either written
# with a leading ``+`` (E.164 and international forms) or in the 3-3-4 grouping.
# Ids, dates, times, versions, status codes and addresses are left alone.

#: Anchored on the ``@``: the longest local part and domain around it, whatever
#: touches them, since an address is often joined into a file name, key or slug
#: (``missing-<address>-<number>``). After the first label, a domain label must
#: hold a letter, so a dotted number after the address is not taken for part of
#: the domain, while ``163.com``, ``mail.2u.com`` and many-label domains are
#: taken whole. The local part starts where its run of address characters
#: starts, so a long run is scanned once, not once per character.
_EMAIL = re.compile(
    r"(?<![\w.%+-])[\w.%+-]+@[A-Za-z0-9][A-Za-z0-9-]*(?:\.\d*[A-Za-z-][A-Za-z0-9-]*)*\.[A-Za-z]{2,}"
)
#: A number may touch letters, ``-``, ``_`` or ``.``, but not another digit, and
#: not a digit one separator away: a 3-3-4 group inside a longer dashed or
#: dotted number (an account, a serial, a version) is left alone.
_PHONE = re.compile(
    r"(?<!\d)(?<!\d[.-])(?:"
    r"\+\d{1,3}(?:[\s.-]?\(?\d{1,4}\)?){1,5}[\s.-]?\d{3,4}"  # E.164 and international
    r"|\(\d{3}\)\s?\d{3}[\s.-]\d{4}"  # area code in parentheses
    r"|\d{3}[.-]\d{3}[.-]\d{4}"  # 3-3-4 with '-' or '.'
    r")(?!\d)(?![.-]\d)"
)


def redact_personal_data(text: str) -> str:
    """``text`` with email addresses and phone numbers replaced.

    For text that is logged or printed, never stored: ``<email>`` and
    ``<phone>`` say what was there without saying who.
    """
    if not text:
        return text
    return _PHONE.sub("<phone>", _EMAIL.sub("<email>", text))
