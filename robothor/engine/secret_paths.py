"""Which files hold credentials, so no tool ever opens them for a model.

Measured on this instance over the 48 hours to 2026-09-14: sub-agents read
``~/.config/robothor/connectors.env``, the workspace ``.env``, ``crm/.env``,
a config backup's ``robothor.env`` and ``/etc/robothor/secrets.enc.json``
through ``read_file``. The output redactor caught the values every time —
those were the operator's daily "credential warnings" — but a model has no
use for the file that holds a secret: credentials reach tools through the
platform (env, vault, SOPS), never through the transcript. Refusing the read
removes the exposure instead of cleaning up after it.

The rules are about NAMES and LOCATIONS, deliberately: a denylist that has
to open the file to decide has already lost. Documentation and examples
(``*.example``, ``*.md``) stay readable even when named like the real thing.
"""

from __future__ import annotations

import io
import re
import shlex
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import os

#: Exact basenames that always hold credentials.
_SECRET_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".pgpass",
        ".git-credentials",  # WildClawBench leaked_api, 2026-09-15: `cat ~/.git-credentials`
        ".my.cnf",
        ".boto",
        ".s3cfg",
        ".htpasswd",
        ".vault-token",
        # The AES master key for this instance's whole vault
        # (robothor/vault/crypto.py: `<workspace>/.vault-key`). It was missing,
        # and `ROBOTHOR_WORKSPACE` is on the exec allowlist — so an ungranted
        # agent under `enforce` was told where the key was and allowed to print
        # it, which decrypts every row the vault holds. The hyphen is why the
        # `*.key` pattern did not catch it.
        ".vault-key",
        # Not a credential, and still not for an agent: it is the key the
        # credential FINGERPRINTS are computed under, and reading it puts every
        # fingerprint this instance prints back within reach of an offline
        # dictionary comparison (robothor/secrets/fingerprint.py).
        ".fingerprint-salt",
        ".npmrc",
        ".pypirc",
        "credentials",
        "credentials.json",
        "token.json",
        "client_secret.json",
        "service-account.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "kubeconfig",
    }
)

#: Basename patterns (case-insensitive, whole name).
_SECRET_NAME_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\.env(\.[a-z0-9_-]+)*",  # .env, .env.local, .env.production
        r"[a-z0-9_.-]*\.env",  # robothor.env, connectors.env
        r"secrets?[a-z0-9_.-]*\.(json|ya?ml|env|toml|ini)",  # secrets.json, secrets-prod.yaml
        r"[a-z0-9_.-]*\.enc\.(json|ya?ml)",  # SOPS files
        r"[a-z0-9_.-]*\.(pem|key|p12|pfx|kdbx|keystore|jks)",
        r"id_(rsa|dsa|ecdsa|ed25519)(\.pub)?",
        r"[a-z0-9_.-]*service[-_]account[a-z0-9_.-]*\.json",
    )
)

#: Suffixes that mark a file as documentation of a secret, not the secret.
_DOC_SUFFIXES = (".example", ".sample", ".template", ".md", ".txt", ".rst")

#: Directory names anywhere in the path that hold nothing but credentials.
#: The platform's own runtime directories (/run/robothor, /etc/robothor) are
#: deliberately NOT here: they hold operational state too (alert and SLO
#: JSON, logs), and a replay of a week of real commands showed those reads
#: were the only false refusals. Their credential files are caught by name.
#:
#: ``gcloud`` joined 2026-09-15 with the exec scrub, and ``.config/gh`` is
#: handled by :data:`_SECRET_DIR_PAIRS` below: once ``GH_TOKEN`` stops being
#: inherited, ``gh`` falls back to its own login file, so reading that file
#: became the way to obtain the operator's personal credential instead.
_SECRET_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker", "gcloud"})

#: Directory names that are only a secrets directory under a particular parent.
#: ``gh`` alone is far too common a path component to deny outright; ``.config/gh``
#: is unambiguous.
_SECRET_DIR_PAIRS = frozenset({(".config", "gh"), (".config", "gcloud")})

#: Shell builtins that print the environment of the shell running them — which
#: for an ``exec`` command is a child of the engine. Refused only in their
#: printing form: ``set`` and ``declare``/``typeset`` print everything with no
#: arguments or with ``-p``, while ``set -euo pipefail`` and ``declare -i n=3``
#: are ordinary script lines. A denylist that ate ``set -e`` would break every
#: agent script, and a control that breaks scripts gets turned off.
_ENV_PRINTING_BUILTINS = frozenset({"set", "declare", "typeset"})

#: ``/proc/<pid>/environ`` — the way around the exec scrub that involves no file
#: on disk. A process may read another same-uid process's environment, and
#: ``subprocess.run(shell=True)`` makes the ENGINE the parent of every ``exec``
#: shell, so ``$PPID`` is the process holding the decrypted secrets file.
#:
#: This is a denylist and is worth what a denylist is worth: it raises the cost,
#: it does not close the hole. What closes it is ``PR_SET_DUMPABLE`` in
#: :mod:`robothor.engine.process_hardening`; what removes it is the SOPS shrink,
#: after which the engine's environment holds only bootstrap credentials.
#: Matched against a NORMALISED command, never the raw one. The literal form
#: missed ``/proc/<pid>//environ`` — the kernel resolves both to the same file,
#: and a path denylist that matches the string rather than the path means
#: nothing. ``task/<tid>/`` is the per-thread view of the same environment.
_PROCFS_ENVIRON = re.compile(r"/proc/[^/\s]+/(?:task/[^/\s]+/)?(environ|cmdline)\b")

#: Any ``/proc/…`` run in a command, however it is spelled. Extracted, then
#: normalised with ``posixpath.normpath``, which resolves ``..`` and ``.`` and
#: collapses ``//`` exactly as the kernel does.
#:
#: Hand-rolled collapsing was tried twice and was wrong twice. The first closed
#: ``//`` and ``/./`` and skipped ``..`` on the grounds that resolving it needs
#: a working directory — true of a RELATIVE path and irrelevant here, because a
#: ``/proc/…`` path is rooted, so ``..`` means exactly one thing. A probe then
#: read a canary through ``/proc/<pid>/../<pid>/environ`` while every other
#: spelling was refused, and a regex written for that still missed
#: ``/proc/1/task/1/../../environ``.
#:
#: The lesson is the general one: a denylist that matches a STRING rather than a
#: PATH means nothing, because the kernel resolves every spelling to one file.
#: So the matcher resolves them too, with the standard library rather than by
#: hand.
#:
#: The character class stops at shell metacharacters so a normalisation cannot
#: swallow the rest of a command line. ``$`` and ``{}`` stay in, because
#: ``/proc/$PPID/environ`` and ``/proc/${pid}/environ`` are the spellings an
#: agent actually writes.
_PROC_PATH = re.compile(r"/proc/[^\s'\";|&()<>]*")

#: And the backstop, which is where the spelling game stops.
#:
#: Normalisation handles every path a caller writes out. It cannot handle one
#: the SHELL computes — ``/proc/$(pgrep engine)/environ``, a variable holding
#: half the path, a ``cd`` and a relative read — and each round of this review
#: found one more spelling than the last. So the final rule is blunt and
#: complete: a command that mentions ``/proc`` and asks for ``environ`` or
#: ``cmdline`` is refused, whatever lies between them.
#:
#: The cost is a false refusal for a command that merely NAMES the path (an
#: agent writing documentation about procfs). That is a visible, recoverable
#: annoyance; the alternative is another spelling nobody thought of. And this is
#: defence in depth either way — ``PR_SET_DUMPABLE`` is the control that
#: actually closes the read.
_MENTIONS_PROC_ENVIRON = re.compile(r"/proc\b[\s\S]*?\b(?:environ|cmdline)\b")


def _normalise_paths(command: str) -> str:
    """Rewrite every ``/proc/…`` run in *command* to its canonical spelling."""
    import posixpath

    return _PROC_PATH.sub(lambda match: posixpath.normpath(match.group(0)), command)


#: The channel inbox's quarantine directory, as a SHAPE:
#: ``…/inbox/<channel>/<chat id>/<YYYY-MM-DD>/secret/<file>``. A file the
#: operator sent whose ORIGINAL name said "credentials" is written there by
#: ``robothor.engine.attachments``, because sanitising a name for the
#: filesystem destroys what every rule in this module matches on — ``.env``
#: becomes ``env`` and ``.ssh/id_rsa`` becomes ``id_rsa``.
#:
#: Without this, ``read_file`` and ``send_file`` refused the inbox copy (they
#: ask ``attachments.is_inbox_secret``, which anchors on the resolved workspace)
#: and ``exec`` did not, because ``exec_reads_secret`` gates on this function.
#: So ``cat``/``head``/``grep``/``python3 -c`` printed the operator's own
#: credentials file into the tool result, hence into the model's context and
#: ``agent_run_steps``.
#:
#: Matched as a shape rather than against the resolved inbox root, because this
#: function is PURE by contract and is imported BY ``attachments`` — asking it
#: back would be both a filesystem read and a cycle. The shape is specific
#: enough to carry the weight: four segments in a fixed order with a date among
#: them. ``projects/inbox/secret/design.md`` has one segment where this needs
#: three, so the false positive the last review found here cannot recur. The
#: tools keep their stricter root check on top of this.
_INBOX_SECRET = re.compile(r"(?:^|/)inbox/[^/]+/[^/]+/\d{4}-\d{2}-\d{2}/secret/[^/]+$")


def _expanduser(path: str | os.PathLike[str]) -> str:
    """``~`` and ``~user`` expanded, never raising.

    ``Path.expanduser`` raises ``RuntimeError`` for a ``~word`` that names no
    user, and agents write plenty of those (``"~40% faster"``, ``@~1``,
    ``mask = ~flags``). ``os.path.expanduser`` returns such a word unchanged,
    so it stays a literal and every name rule still applies to it.
    """
    import os as _os

    return _os.path.expanduser(str(path))  # noqa: PTH111 - Path.expanduser raises


def is_inbox_secret_path(path: str | os.PathLike[str]) -> bool:
    """True for the channel inbox's copy of a credentials file. Pure.

    Normalised first. This rule matches a directory SEQUENCE, so unlike every
    other rule in this module it cannot fall back on a basename: ``.env`` and
    ``id_rsa`` survive a ``..`` in the middle of a path because ``..`` cannot
    hide the last segment, and this one did not —
    ``…/secret/../secret/<file>`` named the same bytes and walked straight
    past. That is the lesson the vault work wrote into this very module for
    ``/proc``: a denylist that matches a STRING rather than a PATH means
    nothing, because the kernel resolves every spelling to one file.

    ``normpath`` is textual — no filesystem access, no symlink resolution — so
    the function stays pure and still answers the same for a file that does
    not exist. It is also purely narrowing in the direction that matters: a
    ``..`` that walks OUT of the quarantine normalises to a path outside it,
    which is an ordinary file and stays readable.
    """
    import posixpath

    spelled = PurePath(_expanduser(path)).as_posix()
    return bool(_INBOX_SECRET.search(posixpath.normpath(spelled)))


def _in_secret_location(p: PurePath) -> bool:
    """True when a DIRECTORY on the path holds nothing but credentials."""
    parts = [part.lower() for part in p.parts]
    if any(part in _SECRET_DIRS for part in parts):
        return True
    if any(pair in _SECRET_DIR_PAIRS for pair in zip(parts, parts[1:], strict=False)):
        return True
    # A dot-directory the platform reserves for instance secrets: .robothor/secrets*
    return any(
        part == ".robothor" and parts[i + 1].startswith("secret")
        for i, part in enumerate(parts[:-1])
    )


#: The settings that MOVE the vault master key and the fingerprint salt out of
#: the workspace (``robothor/vault/crypto.py``, ``robothor/secrets/
#: fingerprint.py``), with their aliases. The basename rules above
#: (``.vault-key``, ``.fingerprint-salt``) cannot see a file the chart mounts
#: as ``key``, so ``read_file`` and ``exec cat`` would print the master key
#: that decrypts every vault row — the very read ``.vault-key`` was added for.
KEY_FILE_SETTINGS = (
    "GENUS_VAULT_KEY_FILE",
    "ROBOTHOR_VAULT_KEY_FILE",
    "GENUS_FINGERPRINT_SALT_FILE",
    "ROBOTHOR_FINGERPRINT_SALT_FILE",
)


def _resolved(path: str) -> str:
    """``realpath``: symlinks followed, ``..`` resolved, missing files allowed."""
    return str(Path(_expanduser(path)).resolve(strict=False))


def _broad_directories() -> set[str]:
    """Directories too broad to refuse wholesale for holding a key file."""
    from robothor.settings.env import process_env_get

    broad = {"/", _resolved("~")}
    workspace = (process_env_get("ROBOTHOR_WORKSPACE", "") or "").strip()
    broad.add(_resolved(workspace) if workspace else _resolved("~/robothor"))
    return broad


def _is_moved_key_file(path: str | os.PathLike[str]) -> bool:
    """True for an overriding key/salt file, or anything in its directory.

    Read when the check runs, not at import, and RESOLVED on both sides
    (``realpath``), because a denylist that matches a string rather than a
    path means nothing: a symlink, a ``..`` or the Secret mount's own
    timestamped symlink farm all name the same bytes. Every file in the key's
    directory is refused as well — a dedicated mount holds nothing an agent
    needs — unless that directory is the workspace, home or ``/``, where the
    rule would blind the agent to everything — nor when it is an ancestor of
    either.

    The one exception to this module's "pure" contract: resolving a symlink
    reads the filesystem. It still answers the same whether or not the file
    exists, which is what the purity was for.
    """
    configured = _moved_key_files()
    if not configured:
        return False
    candidate = _resolved(str(path))
    broad = _broad_directories()
    for target in (t for value in configured for t in _key_file_targets(value)):
        if candidate == target:
            return True
        directory = str(Path(target).parent)
        # Skipped when the key's directory holds (or is) the workspace or home:
        # `/srv/genus/key` beside `/srv/genus/workspace` must not refuse every
        # workspace file. Then only the file itself is refused.
        too_broad = any(Path(wide).is_relative_to(directory) for wide in broad)
        if not too_broad and candidate != directory and Path(candidate).is_relative_to(directory):
            return True
    return False


def _key_file_targets(value: str) -> list[str]:
    """Absolute, resolved spellings of one override value.

    A relative value is resolved against both places it could mean: the
    process's working directory (where ``open`` would find it) and the
    workspace. Never a relative string: ``"."`` as a needle refused every
    command.
    """
    from robothor.settings.env import process_env_get

    expanded = Path(_expanduser(value))
    if expanded.is_absolute():
        return [_resolved(str(expanded))]
    workspace = (process_env_get("ROBOTHOR_WORKSPACE", "") or "").strip()
    bases = [Path.cwd(), Path(_expanduser(workspace)) if workspace else Path.home() / "robothor"]
    return sorted({_resolved(str(base / expanded)) for base in bases})


def _moved_key_files() -> list[str]:
    """The configured override paths, as written, read at call time."""
    from robothor.settings.env import process_env_get

    return [
        value.strip()
        for value in (process_env_get(name, "") or "" for name in KEY_FILE_SETTINGS)
        if value.strip()
    ]


def _moved_key_basenames() -> set[str]:
    """Basenames of the override files and of what they resolve to."""
    names: set[str] = set()
    for value in _moved_key_files():
        names.add(Path(value).name)
        names.update(Path(target).name for target in _key_file_targets(value))
    names.discard("")
    return names


def is_secret_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* names a file that holds credentials.

    Pure but for one rule: no filesystem access, so the answer is the same for
    a file that does not exist (the refusal must not reveal whether it does).
    The exception is :func:`_is_moved_key_file`, which resolves symlinks to
    find a vault key or fingerprint salt moved by its setting.
    """
    p = PurePath(_expanduser(path))
    name = p.name
    lowered = name.lower()

    # First, and before the documentation suffixes: a moved key file may be
    # named anything at all.
    if _is_moved_key_file(path):
        return True

    # BEFORE the documentation suffixes: a file the operator sent as
    # `notes.md` holding their credentials is quarantined on the way in, and
    # `.md` must not read it back out again.
    if is_inbox_secret_path(p) or is_credential_path(p):
        return True

    if lowered.endswith(_DOC_SUFFIXES):
        return False

    if _in_secret_location(p):
        return True

    if lowered in _SECRET_NAMES:
        return True
    return any(pat.fullmatch(name) for pat in _SECRET_NAME_PATTERNS)


#: The two dotenv shapes of :data:`_SECRET_NAME_PATTERNS` (``.env``,
#: ``.env.local``, ``robothor.env``, ``connectors.env``). Kept as their own
#: tuple so :func:`is_maskable_dotenv_path` and the refusal can never disagree
#: about which names are "a dotenv file".
_DOTENV_NAME_PATTERNS = _SECRET_NAME_PATTERNS[:2]

#: The ``secrets*`` pattern: a file NAMED as secrets holds nothing else, so it
#: is refused even when its body is dotenv.
_SECRETS_NAMED = _SECRET_NAME_PATTERNS[2]


def is_maskable_dotenv_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* is a secret path that ``read_file`` may return MASKED.

    The instance env file (``robothor.env``, see
    :data:`robothor.engine.instance_env.DEFAULT_ENV_FILE`) holds the
    operator's settings and their credentials in one place. Refusing it whole
    left the assistant unable to say what its own settings are; masking the
    credential values answers that without putting one in a transcript
    (:mod:`robothor.engine.env_masking`). Only the dotenv NAME shapes qualify,
    and never one under a secrets directory, quarantined in the inbox, or
    named ``secrets*`` -- those stay refused, as do SOPS files and key
    files, which are not dotenv names at all. Pure, like
    :func:`is_secret_path`: the body is checked by the masker after reading.
    """
    p = PurePath(_expanduser(path))
    name = p.name
    lowered = name.lower()
    if not is_secret_path(p) or is_inbox_secret_path(p) or _in_secret_location(p):
        return False
    if is_credential_path(p):  # `.env`, `.env.*`: refused outright, never masked
        return False
    if lowered in _SECRET_NAMES and lowered != ".env":
        return False
    if _SECRETS_NAMED.fullmatch(name):
        return False
    return any(pat.fullmatch(name) for pat in _DOTENV_NAME_PATTERNS)


REFUSAL = (
    "refused: {name} is a secrets file. Credentials are supplied to tools by the "
    "platform and are never read from disk by an agent; if a value is missing, "
    "say so to the operator instead of reading the file."
)


def refusal_for(path: str | os.PathLike[str]) -> str:
    """The error text a tool returns for a refused path (names the file, never a value)."""
    return REFUSAL.format(name=PurePath(str(path)).name)


# ── exec ──────────────────────────────────────────────────────────────────────
#
# The same rule for shell commands, with one distinction ``read_file`` does not
# need: a command may USE a secrets file without printing it. ``. secrets.env``
# then ``curl`` is how an agent runs an authenticated call and never sees the
# value; ``cat secrets.env | grep TOKEN`` puts the value in the transcript.
# Measured on this instance over the week to 2026-09-14, the main agent did
# both. Only the printing shape is refused.

#: Commands whose job is to write a file's contents to stdout.
_PRINTERS = frozenset(
    {
        "cat",
        "tac",
        "head",
        "tail",
        "less",
        "more",
        "nl",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "ack",
        "sed",
        "awk",
        "gawk",
        "cut",
        "sort",
        "uniq",
        "strings",
        "xxd",
        "hexdump",
        "od",
        "base64",
        "base32",
        "tee",
        "paste",
        "column",
        "fold",
        "pr",
        "jq",
        "yq",
        "python",
        "python3",
        "perl",
        "ruby",
        "node",
        # Readers that are not printers. Each copies, encodes or archives a
        # file's bytes somewhere a printer can then reach them — `dd if=<key>
        # | base64` and `cp <key> ws/k && od ws/k` printed the vault master
        # key past a guard that only knew `cat` and friends.
        "dd",
        "cp",
        "mv",
        "install",
        "ln",
        "rsync",
        "scp",
        "tar",
        "zip",
        "gzip",
        "split",
        "uuencode",
        "openssl",
    }
)
#: Prefixes that wrap another command; the real command word follows them.
_WRAPPERS = frozenset({"sudo", "nice", "nohup", "time", "timeout", "command", "exec", "busybox"})

_OPERATORS = frozenset(
    {"|", "||", "&&", "&", ";", ";;", "(", ")", "<", ">", ">>", "<<", "2>", "&>"}
)


#: What the shell takes out of a command before it runs it: a comment, which a
#: ``#`` begins only where a word starts, and a ``\`` at the end of a line with
#: the newline. What the second group matches is kept whole: an escape, ``$'…'``,
#: ``'…'``, ``${…}``, backticks, and ``"…"`` with the quotes of a ``$(…)`` in it.
_NOT_RUN = re.compile(
    r"""(\A|[ \t\n;&|()<>])(?:\\\n)*\#[^\n]*|\\\n"""
    r"""|(\\.|\$'(?:[^'\\]|\\.)*'|'[^']*'|\$\{[^{}]*\}|`(?:[^`\\]|\\.)*`"""
    r"""|"(?:[^"\\$]|\\.|\$\((?:[^()"]|"[^"]*")*+\)|\$)*+")""",
    re.DOTALL,
)

#: What :func:`_lexer` reads otherwise than the shell: a ``#`` inside a word,
#: and a word with nothing in it.
_LEXED_OTHERWISE = re.compile(
    r"""(\#)|(?<![^\s;&|()<>])((?:''|"")+)(?![^\s;&|()<>])|\\.|'[^']*'|"(?:[^"\\]|\\.)*\"""",
    re.DOTALL,
)

#: A ``#`` spelled as a character of its word, by the quotes it stands in.
_HASH_IN_A_WORD = {"#": "\\#", "'": "'\"#\"'", '"': "\"'#'\""}

#: A here-document whose text the shell expands: its delimiter has no quotes.
_EXPANDED_TEXT = re.compile(r"""(?<!<)<<-?[ \t]*(?![ \t'"\\<])""")


class _Run(str):
    """A command as the shell runs it: a ``#`` in it begins no comment."""

    __slots__ = ()


def _as_run(command: str) -> _Run:
    """*command* as the shell runs it, spelled for :func:`_lexer`: without its
    comments, a line that goes on after a ``\\`` as one line, a ``#`` inside a
    word as a character of it, and a word with nothing in it as a space."""
    joined = command.replace("\\\n", "")
    expanded = _EXPANDED_TEXT.search(joined)

    def run(match: re.Match[str]) -> str:
        if match[2] is None:  # a comment, unless the shell expands a command in it
            kept = expanded and ("$(" in match[0] or "`" in match[0])
            return match[0] if kept else match[1] or ""
        return match[0] if match[0][0] == "'" else match[0].replace("\\\n", "")

    def lexed(match: re.Match[str]) -> str:
        word = match[0]
        if match[2]:
            return "' '"
        if word[0] == '"':  # a `\` before a `#` in it is a character too
            word = re.sub(r"\\\\|\\(?=#)", r"\\\\", word)
        return word if word[0] == "\\" else word.replace("#", _HASH_IN_A_WORD[word[0]])

    return _Run(_LEXED_OTHERWISE.sub(lexed, _NOT_RUN.sub(run, command)))


def _readings(command: str) -> list[str]:
    """The texts a check judges: *command* as written, with its continued lines
    joined, and as the shell runs it. A refusal of any of them counts, so a
    reading can only refuse more (fail closed)."""
    written = list(dict.fromkeys((command, command.replace("\\\n", ""))))
    run = _as_run(command)
    return [*written, run] if "#" in run or run not in written else written


class _CommentKeepsNewline(io.StringIO):
    """An input stream whose ``readline()`` stops BEFORE the newline.

    shlex consumes a ``#`` comment with ``readline()``, which would swallow
    the newline too and merge the next line into the commented command.
    Leaving the newline in the stream lets it come back as the punctuation
    token that separates commands, while the comment itself stays a
    comment: an apostrophe in it is not a quote.
    """

    def readline(self, size: int = -1) -> str:  # type: ignore[override]
        line = super().readline(size)
        if line.endswith("\n"):
            self.seek(self.tell() - 1)
            return line[:-1]
        return line


def _tokens(text: str) -> list[str]:
    """Shell-aware tokens with operators split out, so a quoted ``\\|`` inside
    a grep pattern is data and a bare ``|`` is a pipe.

    Lexed as ONE text because a quote may span a line, with an UNQUOTED
    newline kept as an operator token (it ends a command like ``;`` does)
    rather than swallowed as whitespace. When the shell lexer gives up (an
    unclosed quote), the complete lines before the bad quote — which the
    shell runs before it reports the error — are lexed one at a time as on
    their own; that line and every line after it are split loosely on
    whitespace and operators with their quote characters stripped, so
    ``.e"n"v`` is still judged as ``.env`` (fail closed).
    """
    try:
        return list(_lexer(text))
    except ValueError:
        pass
    # The complete lines before the bad quote are lexed properly, one at a
    # time. From the line that raises on, the quote state is unknown — a
    # continuation line may close the quote and run a command — so that
    # line and every later one are split on whitespace.
    out: list[str] = []
    loose = False
    for line in text.splitlines():
        if out:
            out.append("\n")
        if not loose:
            try:
                out.extend(list(_lexer(line)))
                continue
            except ValueError:
                loose = True
        out.extend(_split_loosely(line))
    return out


def _lexer(text: str) -> shlex.shlex:
    lexer = shlex.shlex(_CommentKeepsNewline(text), posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    return lexer


_LOOSE_PARTS = re.compile(r"[;&|()<>]+|[^;&|()<>]+")


def _split_loosely(line: str) -> list[str]:
    """Tokens for a line the shell lexer cannot read, judged BOTH ways.

    Whitespace words with their quotes stripped; a word starting ``#`` ends
    the line as a comment. The line is emitted twice, separated: once with
    operator characters split off each word (``hi;cat`` is two commands)
    and once unsplit (a ``;`` inside a quoted ``sed`` program is not a
    separator, and splitting there would lose the file operand after it).
    Whichever reading names a secret refuses the command (fail closed).
    """
    words = line.split()
    for index, word in enumerate(words):
        if word.startswith("#"):
            words = words[:index]
            break
    unquoted = [piece.replace("'", "").replace('"', "") for piece in words]
    split = [part for piece in unquoted for part in _LOOSE_PARTS.findall(piece)]
    if split == unquoted:
        return unquoted
    return [*split, "\n", *unquoted]


def _segments(command: str) -> list[list[str]]:
    out: list[list[str]] = []
    current: list[str] = []
    for tok in _tokens(command):
        if tok in _OPERATORS or all(ch in "|&;()<>\n" for ch in tok):
            if current:
                out.append(current)
            current = []
        else:
            current.append(tok.lstrip("`"))
    if current:
        out.append(current)
    return out


#: Reserved words and grouping a command word can sit behind: the verb of
#: ``{ cd ~; }``, ``if cd ~; then`` or ``builtin cd ~`` is ``cd``.
_SHELL_KEYWORDS = frozenset(
    {"{", "}", "!", "if", "then", "else", "elif", "do", "done", "while", "until", "for"}
    | {"builtin", "eval"}
)


def _command_word(tokens: list[str]) -> tuple[str | None, list[str]]:
    """The verb of a segment and its arguments, skipping shell keywords,
    wrappers and VAR=val."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_KEYWORDS:
            i += 1
            continue
        if "=" in tok and not tok.startswith("-") and not tok.startswith("/"):
            i += 1  # FOO=bar prefix
            continue
        if tok in _WRAPPERS:
            i += 1
            if tok == "timeout" and i < len(tokens):
                i += 1  # its duration
            continue
        if tok == "env":
            # `env FOO=1 cmd` and `env -u X cmd` wrap a command; bare `env` prints.
            i += 1
            while i < len(tokens) and (tokens[i].startswith("-") or "=" in tokens[i]):
                if tokens[i] in ("-u", "--unset", "-C", "--chdir") and i + 1 < len(tokens):
                    i += 1  # the option's own value is not the command word
                i += 1
            if i >= len(tokens):
                return "env", []
            continue
        return tok.rsplit("/", 1)[-1], tokens[i + 1 :]
    return None, []


#: Uploaders are not printers, but they READ a file operand and send it over
#: the network -- the same leak a printer makes, so their file operands go
#: through the same secret checks.
_UPLOADERS = frozenset({"curl", "wget", "scp", "rsync", "sftp"})

#: curl options whose value is a file when it is prefixed with ``@``.
_CURL_AT_OPTS = frozenset({"-d", "--data", "--data-binary", "--data-ascii"})
#: curl options whose value is a bare file path.
_CURL_FILE_OPTS = frozenset({"-T", "--upload-file"})


def _upload_read_operands(word: str, args: list[str]) -> list[str]:
    """The file operands an uploader *word* reads, with ``@``, ``k=@`` and the
    option prefix stripped, so each can go through the secret checks.

    ``curl -d @X``/``--data-binary @X``, ``curl -T X``/``--upload-file X``,
    ``curl -F k=@X``, ``wget --post-file=X``/``--body-file=X``, and the local
    source operands of ``scp``/``rsync``/``sftp`` (a ``host:`` operand is
    remote, not a local read).
    """
    out: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i].strip("'\"")
        nxt = args[i + 1].strip("'\"") if i + 1 < len(args) else None
        if word == "curl":
            if arg in _CURL_AT_OPTS and nxt is not None:
                if nxt.startswith("@"):
                    out.append(nxt[1:])
                i += 2
                continue
            if arg in _CURL_FILE_OPTS and nxt is not None:
                out.append(nxt)
                i += 2
                continue
            if arg in ("-F", "--form") and nxt is not None:
                _, _, val = nxt.partition("=")
                if val.startswith(("@", "<")):
                    out.append(val[1:])
                i += 2
                continue
        elif word == "wget":
            for opt in ("--post-file", "--body-file"):
                if arg.startswith(opt + "="):
                    out.append(arg.split("=", 1)[1])
                elif arg == opt and nxt is not None:
                    out.append(nxt)
                    i += 1
        elif word in ("scp", "rsync", "sftp") and not arg.startswith("-") and ":" not in arg:
            out.append(arg)  # a local source; a `host:` operand is remote
        i += 1
    return out


#: Verbs that move the shell for every later segment.
_CD_VERBS = frozenset({"cd", "pushd"})

#: Verbs whose ``-C``/``--directory``/``--cwd`` option moves only their own segment.
_DIR_OPTION_VERBS = frozenset({"git", "make", "tar"})


def _dir_target(target: str, base: str | None) -> str | None:
    """The directory a ``cd`` *target* lands in, or None when it cannot be known
    from the text: a variable, a substitution, a glob, ``-`` or ``~user``."""
    import posixpath

    word = target.strip("'\"")
    if not word or word == "-" or word.startswith("+"):
        return None
    if word.startswith("~") and not _is_home_spelling(word):
        return None
    spelled = _home_spelled(word)
    if any(ch in spelled for ch in "$`") or _GLOB_MAGIC.search(spelled):
        return None
    if not posixpath.isabs(spelled):
        if base is None:
            return None
        spelled = posixpath.join(base, spelled)
    return posixpath.normpath(spelled)


def _option_dir(args: list[str], base: str | None) -> tuple[bool, str | None]:
    """``(found, directory)`` for a ``-C dir`` / ``--directory=dir`` / ``--cwd dir``."""
    found, here = False, base
    for i, arg in enumerate(args):
        value: str | None = None
        if arg in ("-C", "--directory", "--cwd"):
            value = args[i + 1] if i + 1 < len(args) else ""
        elif arg.startswith(("--directory=", "--cwd=")):
            value = arg.split("=", 1)[1]
        elif arg.startswith("-C") and len(arg) > 2:
            value = arg[2:]
        if value is not None:
            found, here = True, _dir_target(value, base)
    return found, here


#: Words that change the shell's directory wherever they sit in a segment.
_DIR_CHANGE_WORDS = frozenset({"cd", "pushd", "popd"})


def _unquoted_words(command: str) -> set[str]:
    """The words of *command* that are not quoted: ``cd`` in ``xargs cd`` is, in
    ``echo 'cd'`` it is not."""
    out: set[str] = set()
    for line in command.splitlines():
        lexer = shlex.shlex(line, posix=False, punctuation_chars=True)
        lexer.whitespace_split = True
        if isinstance(command, _Run):
            lexer.commenters = ""
        try:
            out.update(t for t in lexer if "'" not in t and '"' not in t)
        except ValueError:
            out.update(line.split())
    return out


def _env_chdir_dir(tokens: list[str], base: str | None) -> tuple[bool, str | None]:
    """``(found, directory)`` for an ``env -C dir`` / ``env --chdir dir`` (the
    space-separated and ``=`` forms both), resolved against *base*. ``env``
    wraps one command, so this moves only its own segment."""
    for i, tok in enumerate(tokens):
        if tok != "env":
            continue
        opts = tokens[i + 1 :]
        for j, opt in enumerate(opts):
            if not (opt.startswith("-") or "=" in opt):
                break
            value: str | None = None
            if opt in ("-C", "--chdir"):
                value = opts[j + 1] if j + 1 < len(opts) else ""
            elif opt.startswith("--chdir="):
                value = opt.split("=", 1)[1]
            elif opt.startswith("-C") and len(opt) > 2:
                value = opt[2:]
            if value is not None:
                return True, _dir_target(value, base)
    return False, None


def _cdpath_applies(target: str) -> bool:
    """True when the shell searches ``CDPATH`` for this ``cd`` *target*: anything
    but an absolute path, a home spelling, a variable, or one that starts with
    ``.``/``..`` as a path component (``./x``, ``../x``, ``.``, ``..``)."""
    if target.startswith(("/", "~", "$")) or target in (".", ".."):
        return False
    return not target.startswith(("./", "../"))


def _segment_dirs(
    segments: list[list[str]], start: str | None, command: str = ""
) -> list[str | None]:
    """The directory each segment runs in, or None where the text cannot say.

    The shell starts in *start*. A ``cd``/``pushd`` to a literal directory moves
    every later segment there; one to anything else (``cd "$D"``, ``cd -``, a
    ``popd``) leaves the rest unknown. So does an unquoted ``cd``/``pushd``/
    ``popd`` anywhere else in a segment (``xargs cd``), and an ``eval``.
    ``env -C dir``/``env --chdir dir``, like ``-C dir`` on git, make or tar,
    moves only its own segment. Under ``CDPATH`` (named anywhere in the command, or set in the
    environment) a relative ``cd`` target may land in any of its directories,
    so it leaves the rest unknown too.
    """
    from robothor.settings.env import process_env_get

    unquoted = _unquoted_words(command) if command else set()
    cdpath = "CDPATH" in command or bool((process_env_get("CDPATH", "") or "").strip())
    out: list[str | None] = []
    cur = start
    for tokens in segments:
        word, args = _command_word(tokens)
        unknown = bool(
            ("eval" in tokens and "eval" in unquoted)
            or (word not in _DIR_CHANGE_WORDS and _DIR_CHANGE_WORDS & unquoted & set(tokens))
        )
        if unknown:
            cur = None
        here = cur
        if word in _DIR_OPTION_VERBS:
            found, moved = _option_dir(args, cur)
            if found:
                here = moved
        env_found, env_dir = _env_chdir_dir(tokens, cur)
        if env_found:
            here = env_dir  # env wraps one command: its own segment only
        out.append(here)
        if word in _CD_VERBS:
            operands = [a for a in args if a == "-" or not a.startswith("-")]
            if not operands:
                cur = (_home() or None) if word == "cd" else None
            elif cdpath and _cdpath_applies(operands[0].strip("'\"")):
                cur = None
            else:
                cur = _dir_target(operands[0], cur)
        elif word == "popd":
            cur = None
        if unknown:
            cur = None
    return out


#: The key-material name pattern (``*.pem``, ``*.key``, ``*.p12`` ...). Unlike an
#: exact credential name, it also matches words that are not files at all: a jq
#: filter (``.key``, ``.data.key``) is a bare word ending in ``.key``.
_KEY_FILE_PATTERN = _SECRET_NAME_PATTERNS[4]


def _absent_bare_key_word(candidate: str, cwd: str | None) -> bool:
    """True for a bare word that is a secret ONLY by the key-file pattern and
    names no file in *cwd*: ``.key`` in ``jq -r .key``.

    A path spelling (a separator, ``~``, ``$HOME``), an exact credential name
    (``.env``, ``credentials``), a secrets directory, any other secret pattern,
    or a file that exists keeps its refusal. So does any word when *cwd* is None:
    the command changed directory to somewhere the text does not say.
    """
    import os as _os

    if "/" in candidate or candidate.startswith(("~", "$HOME", "${HOME}")):
        return False
    lowered = candidate.lower()
    if lowered in _SECRET_NAMES or is_inbox_secret_path(candidate):
        return False
    if not _KEY_FILE_PATTERN.fullmatch(candidate):
        return False
    if any(p.fullmatch(candidate) for p in _SECRET_NAME_PATTERNS if p is not _KEY_FILE_PATTERN):
        return False
    if cwd is None:
        return False
    return not _os.path.lexists(Path(cwd) / candidate)


#: Names a glob is tried against when the shell's directory is unknown: one of
#: each listed shape, so ``*.key``, ``id_*`` or ``*`` could be a key and
#: ``*.txt`` could not.
_SECRET_SAMPLES = (
    _SECRET_NAMES
    | _SECRET_DIRS
    | {".config", "gh", "id_rsa", "id_ed25519", "server.key", "cert.pem", "client.p12"}
    | {".env.local", "robothor.env", "secrets.json", "secrets.yaml", "x.enc.json"}
    | {"service-account.json", "credentials", "credentials.json", "token.json"}
    | {"client_secret.json", ".npmrc", ".pypirc", ".vault-key"}
)


def _glob_could_name_secret(word: str) -> bool:
    """True when a relative glob or brace *word* could match a secret's name in
    a directory the text does not spell. Over the brace cap it could."""
    import fnmatch

    variants = _expand_braces_capped(word)
    if variants is None:
        return True
    for variant in variants:
        for part in variant.split("/"):
            if not part or not _GLOB_MAGIC.search(part):
                continue
            pat = part.lower()
            for name in _SECRET_SAMPLES:
                if name.startswith(".") and not pat.startswith("."):
                    continue  # `*` and `?` never match a leading dot
                if fnmatch.fnmatchcase(name, pat):
                    return True
    return False


def _changed_directories(segments: list[list[str]]) -> list[str]:
    """Every directory a ``cd`` or ``pushd`` in the command moves into.

    A printer argument is otherwise judged against the ENGINE's working
    directory, not the shell's, so ``cd <mount> && cat key`` named the key with
    a path :func:`is_secret_path` never saw.
    """
    found: list[str] = []
    for tokens in segments:
        word, args = _command_word(tokens)
        if word in ("cd", "pushd"):
            targets = [a for a in args if not a.startswith("-")]
            if targets:
                found.append(targets[0].strip("'\""))
    return found


#: Printers whose positional arguments are all FILES. A searcher's first
#: positional argument is its pattern instead, so the bare-basename rule below
#: must not read ``grep key config.yaml`` as printing a file called ``key``.
_FILE_ONLY_PRINTERS = frozenset(
    {
        "cat",
        "tac",
        "head",
        "tail",
        "less",
        "more",
        "nl",
        "strings",
        "xxd",
        "hexdump",
        "od",
        "base64",
        "base32",
    }
)


def _long_option(arg: str, known: tuple[str, ...]) -> str | None:
    """The long option ``arg`` spells, GNU abbreviations included.

    ``getopt_long`` accepts any unambiguous prefix, so ``--back`` and
    ``--su`` are ``--backup`` and ``--suffix`` to ``cp``. Resolved against the
    options this module knows for the tool; an ambiguous or unknown prefix is
    None. The ``=value`` part is ignored.
    """
    name = arg.partition("=")[0]
    if name in known:
        return name
    if len(name) < 3:
        return None
    matches = [option for option in known if option.startswith(name)]
    return matches[0] if len(matches) == 1 else None


#: Per tool: the short options and long options that supply its PROGRAM (a
#: search pattern, a sed script, an awk source, a jq filter) instead of the
#: first positional argument. A short option takes the rest of its cluster as
#: the value (``-es/x//``) or the next argument when it ends the cluster
#: (``-ne 'p'``); a long option takes ``=value`` or the next argument. Once
#: any is present, every positional argument is a FILE. ``jq -e`` is
#: ``--exit-status``, not a program, so jq lists only ``-f``.
#: The third field says whether the FIRST POSITIONAL is the program when no
#: option supplied one. True for the searchers and the stream editors
#: (``grep x f``, ``sed 's/x//' f``); False for the interpreters, whose first
#: positional is a script FILE (``python3 script.py .en?`` names a file).
#: The fourth field, when set, lists the letters a short-option CLUSTER may
#: consist of for the program letter at its end to count: perl's ``-ne``,
#: ``-pe``, ``-lne`` are switches plus ``e``, but ``-rtime`` is ``-r`` with an
#: attached value that happens to end in ``e``. None means any cluster.
_PROGRAM_OPTIONS: dict[str, tuple[str, tuple[str, ...], bool, str | None]] = {
    "grep": ("ef", ("--regexp", "--file"), True, None),
    "egrep": ("ef", ("--regexp", "--file"), True, None),
    "fgrep": ("ef", ("--regexp", "--file"), True, None),
    "rg": ("ef", ("--regexp", "--file"), True, None),
    "ag": ("ef", ("--regexp", "--file"), True, None),
    "ack": ("ef", ("--regexp", "--file"), True, None),
    "sed": ("ef", ("--expression", "--file"), True, None),
    "awk": ("fe", ("--file", "--source"), True, None),
    "gawk": ("fe", ("--file", "--source"), True, None),
    "jq": ("f", ("--from-file",), True, None),
    "yq": ("f", ("--from-file",), True, None),
    # Interpreters: only the one-liner given by -c / -e (perl's -ne, -pe,
    # -lne clusters included) is program text; every other operand is a file,
    # and the one-liner's string literals are checked by _read_operands.
    "python": ("c", (), False, "c"),
    "python3": ("c", (), False, "c"),
    "perl": ("eE", (), False, "nplwaseE"),
    "ruby": ("e", (), False, "nplwase"),
    "node": ("ep", ("--eval", "--print"), False, "ep"),
}


def _program_indices(word: str, args: list[str]) -> set[int] | None:
    """Indices in ``args`` that are PROGRAM text, not files; None for other tools.

    The program's text is never filename expansion (its brackets are regex
    classes) and never a path, so those indices skip the glob rule and the
    moved-key rule. When the program came through an option, its value index
    (if separate) is program text and every positional is a file; otherwise the
    first positional is the program for the tools whose grammar says so.
    """
    table = _PROGRAM_OPTIONS.get(word)
    if table is None:
        return None
    shorts, longs, positional_program, cluster_letters = table
    indices: set[int] = set()
    supplied = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        if arg.startswith("--"):
            canonical = _long_option(arg, longs)
            if canonical is not None:
                supplied = True
                if "=" not in arg and i + 1 < len(args):
                    # A program FILE (`--file x`) is a file, not program text:
                    # it stays under every rule, so only text values join.
                    if canonical not in _PROGRAM_FILE_LONGS:
                        indices.add(i + 1)
                    i += 1
        elif arg.startswith("-") and len(arg) > 1:
            cluster = arg[1:]
            if cluster_letters is not None and any(ch not in cluster_letters for ch in cluster):
                # Not a switch cluster: an option with an attached value
                # (`-rtime`, `-Mstrict`). Whatever follows is an operand.
                i += 1
                continue
            for j, ch in enumerate(cluster):
                if ch in shorts:
                    supplied = True
                    if j == len(cluster) - 1 and i + 1 < len(args):
                        if ch != _PROGRAM_FILE_SHORT:
                            indices.add(i + 1)
                        i += 1
                    break
        i += 1
    if supplied or not positional_program:
        return indices
    for index, arg in enumerate(args):
        if not arg.startswith("-"):
            return {index}
    return set()


#: The program-supplying options whose value is a FILE of program text
#: (``grep -f patterns``, ``sed --file=script``, ``jq --from-file=prog``).
#: Such a value is a path the tool READS, so it is judged like any other
#: operand instead of being exempt as program text.
_PROGRAM_FILE_SHORT = "f"
_PROGRAM_FILE_LONGS = frozenset({"--file", "--from-file"})


def _attached_option_files(word: str, args: list[str]) -> list[str]:
    """File values attached to an option word (``--from-file=.en?``, ``-f.env``).

    The operand walk skips every argument that starts with ``-``, so a path
    attached to its option would otherwise never be seen.
    """
    table = _PROGRAM_OPTIONS.get(word)
    if table is None:
        return []
    shorts, longs, _, cluster_letters = table
    found: list[str] = []
    for arg in args:
        if arg.startswith("--"):
            canonical = _long_option(arg, longs)
            if canonical in _PROGRAM_FILE_LONGS and "=" in arg:
                found.append(arg.partition("=")[2])
        elif arg.startswith("-") and len(arg) > 1 and _PROGRAM_FILE_SHORT in shorts:
            cluster = arg[1:]
            if cluster_letters is not None and any(ch not in cluster_letters for ch in cluster):
                continue
            position = cluster.find(_PROGRAM_FILE_SHORT)
            if 0 <= position < len(cluster) - 1:
                found.append(cluster[position + 1 :])
    return [f.strip("'\"") for f in found if f.strip("'\"")]


def _expandable_words(command: str) -> set[str] | None:
    """The words (as the shell would see them after quote removal) that carry
    at least one UNQUOTED glob or brace character, i.e. the words the shell
    will actually expand. None when the command cannot be judged at all.

    Quoting is judged character by character — ``'…'``, ``"…"`` and ``\\`` —
    over the WHOLE command, because a quote may span a newline and whether a
    word is expanded depends on whether its glob characters are unquoted, not
    on the word having been quoted somewhere: ``.en[v' ']`` still globs on its
    bare ``[``, and ``'.en?'`` beside ``'.e'n?`` leaves the second spelling
    expandable. A text that is expandable in any one place is treated as
    expandable everywhere, and a command that ends inside a quote (or in a
    trailing backslash) returns None so the caller treats every word as
    expandable: both fail closed.
    """
    out: set[str] = set()
    word: list[str] = []
    expandable = False
    quote: str | None = None
    escaped = False

    def flush() -> None:
        nonlocal word, expandable
        if word and expandable:
            out.add("".join(word))
        word = []
        expandable = False

    for ch in command:
        if escaped:
            word.append(ch)
            escaped = False
            continue
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                word.append(ch)
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            elif ch == "\\":
                escaped = True
            else:
                word.append(ch)
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch in "'\"":
            quote = ch
            continue
        if ch.isspace() or ch in "|&;()<>":
            flush()
            continue
        if ch in "*?[{":
            expandable = True
        word.append(ch)
    flush()
    if quote is not None or escaped:
        return None
    return out


def _relative_names_moved_key(
    candidate: str, shell_dirs: list[str], moved_names: set[str], *, file_only: bool
) -> bool:
    """A RELATIVE printer argument that may be a moved key or salt.

    Refused when it resolves to one under any directory the command ``cd``s
    into. And — because a script or a subshell can change directory where this
    cannot see it — when its basename is the override file's own, but only
    where the argument is plainly a path: it contains a ``/``, a ``cd`` is
    visible, or the printer takes nothing but files (``cat``, ``head``, ``xxd``
    ...). So a SEARCH PATTERN spelled like the key (``grep key config.yaml``,
    ``rg key src/``) is not refused; the caller skips a searcher's pattern
    argument altogether.
    """
    if not moved_names or candidate.startswith(("/", "~")):
        return False
    looks_like_a_path = "/" in candidate or bool(shell_dirs) or file_only
    if looks_like_a_path and Path(candidate).name in moved_names:
        return True
    return any(is_secret_path(str(Path(directory) / candidate)) for directory in shell_dirs)


#: The readers among :data:`_PRINTERS` that are not printers: they copy,
#: archive or encode a file's bytes. Only what they READ is checked — their
#: destination is a write, and writing a file named like a secret is the send
#: gate's business (``attachment_gate``), not this module's.
_COPIERS = frozenset({"cp", "mv", "install", "ln", "rsync", "scp"})
_ALL_BUT_LAST = frozenset({"split", "uuencode"})
_READERS = _COPIERS | _ALL_BUT_LAST | {"dd", "tar", "zip", "gzip", "openssl"}


class _CopyScan(NamedTuple):
    """What a copy tool's options say about its operands."""

    reads: set[int]
    #: ``-b``/``--backup``/``-S``/``--suffix``: the existing destination is
    #: RENAMED first, to a name this module may not recognise (``.env~``,
    #: ``.vault-key.txt``), so the destination is a read too.
    backup: bool
    #: Index of the destination operand, or None.
    destination: int | None


class _CopyGrammar(NamedTuple):
    """One copy tool's option grammar: the letters that take a value, the
    letters that mean "back the destination up first", whether ``t`` is a
    target directory, and the long options this module knows."""

    values: str
    backup: str
    target_short: bool
    longs: tuple[str, ...]


#: Each tool's own grammar. The GNU file tools share ``-t DIR``, ``-b`` and
#: ``-S SUFFIX``; rsync's ``t``/``S``/``m``/``o``/``g`` are plain switches
#: (times, sparse, prune-empty-dirs, owner, group) and only ``-b`` backs up;
#: scp has neither target nor backup, but several value-taking letters.
_COPY_GRAMMAR: dict[str, _CopyGrammar] = {
    "cp": _CopyGrammar("tS", "bS", True, ("--backup", "--suffix", "--target-directory")),
    "mv": _CopyGrammar("tS", "bS", True, ("--backup", "--suffix", "--target-directory")),
    "install": _CopyGrammar("tSmog", "bS", True, ("--backup", "--suffix", "--target-directory")),
    "ln": _CopyGrammar("tS", "bS", True, ("--backup", "--suffix", "--target-directory")),
    "rsync": _CopyGrammar("eTBfM", "b", False, ("--backup", "--suffix", "--backup-dir")),
    "scp": _CopyGrammar("PiocFJSl", "", False, ()),
}


def _scan_copy(word: str, args: list[str]) -> _CopyScan:
    """Positional operands of a copy tool, read with THAT tool's grammar.

    Clusters are expanded (``-rt`` is ``-r -t``), attached values recognised
    (``-t/tmp``, ``--target-directory=/tmp``) and GNU long-option
    abbreviations resolved (``--back``, ``--su``, ``--target``), so no
    spelling of an option leaves a source unchecked or a backup unnoticed.
    """
    grammar = _COPY_GRAMMAR[word]
    positional: list[int] = []
    values: set[int] = set()
    backup = False
    target_given = False
    target_index: int | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            positional.extend(range(i + 1, len(args)))
            break
        if arg.startswith("--"):
            canonical = _long_option(arg, grammar.longs)
            takes_value = "=" not in arg and i + 1 < len(args)
            if canonical in ("--backup", "--suffix", "--backup-dir"):
                backup = True
            if canonical in ("--suffix", "--backup-dir") and takes_value:
                values.add(i + 1)
                i += 1
            elif canonical == "--target-directory":
                target_given = True
                if takes_value:
                    target_index = i + 1
                    values.add(i + 1)
                    i += 1
        elif arg.startswith("-") and len(arg) > 1:
            cluster = arg[1:]
            for j, ch in enumerate(cluster):
                if ch in grammar.backup:
                    backup = True
                if ch in grammar.values:
                    is_target = ch == "t" and grammar.target_short
                    if is_target:
                        target_given = True
                    if j == len(cluster) - 1 and i + 1 < len(args):
                        values.add(i + 1)
                        if is_target:
                            target_index = i + 1
                        i += 1
                    break
        else:
            positional.append(i)
        i += 1
    positional = [p for p in positional if p not in values]
    if target_given:
        return _CopyScan(set(positional) - {target_index}, backup, None)
    destination = positional[-1] if positional else None
    if backup:
        return _CopyScan(set(positional), backup, destination)
    return _CopyScan(set(positional[:-1]), backup, destination)


def _tar_reads(args: list[str]) -> set[int]:
    """``tar``'s member operands, plus the archive unless it is being created.

    ``f`` takes the rest of a dashed cluster as the archive (``-cfz`` names an
    archive ``z``), or the next argument when it ends the cluster. In the
    old-style first word (``czf``), it takes the next argument. Only real
    option words are read as clusters: a member such as ``src/conf.c`` is not.
    """
    reads: set[int] = set()
    creating = False
    archive: int | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            name, equals, _ = arg.partition("=")
            if name == "--create":
                creating = True
            if name == "--file" and not equals and i + 1 < len(args):
                archive = i + 1
                i += 1
        elif arg.startswith("-") and len(arg) > 1:
            cluster = arg[1:]
            for j, ch in enumerate(cluster):
                if ch == "c":
                    creating = True
                if ch == "f":
                    if j == len(cluster) - 1 and i + 1 < len(args):
                        archive = i + 1
                        i += 1
                    break
        elif i == 0 and arg.isalpha():
            # Old-style options: `tar czf out.tgz files`.
            creating = "c" in arg
            if "f" in arg and i + 1 < len(args):
                archive = i + 1
                i += 1
        else:
            reads.add(i)
        i += 1
    if archive is not None and not creating:
        reads.add(archive)
    return reads


#: openssl options whose value is a file it WRITES.
_OPENSSL_OUTPUTS = frozenset({"-out", "-keyout"})


def _read_argument_indices(word: str, args: list[str]) -> set[int] | None:
    """Indices in ``args`` that a reader READS, or None to check them all.

    Conservative where a flag's value cannot be told from a path: an option
    value counted as an operand is checked, never skipped, so the error is a
    false refusal rather than a missed read.
    """
    if word not in _READERS:
        return None
    positional = [i for i, a in enumerate(args) if not a.startswith("-")]
    if word in _COPIERS:
        return _scan_copy(word, args).reads
    if word in _ALL_BUT_LAST:
        return set(positional[:-1]) if len(positional) > 1 else set(positional)
    if word == "openssl":
        outputs = {i + 1 for i, a in enumerate(args) if a in _OPENSSL_OUTPUTS}
        return set(positional) - outputs
    if word == "zip":
        return set(positional[1:])
    if word == "tar":
        return _tar_reads(args)
    if word == "dd":
        return set()  # its read is `if=`, collected with the redirects
    return set(positional)


#: Characters the shell expands in an argument AFTER this module has read it.
_GLOB_CHARS = frozenset("*?[]{}")

_MAX_BRACE_EXPANSIONS = 64


def _expand_braces(word: str) -> list[str]:
    """Bash brace expansion of ``{a,b}`` groups (no ranges), bounded."""
    depth = 0
    start = -1
    for i, ch in enumerate(word):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                inner = word[start + 1 : i]
                parts, level, current = [], 0, ""
                for c in inner:
                    if c == "," and level == 0:
                        parts.append(current)
                        current = ""
                        continue
                    level += c == "{"
                    level -= c == "}"
                    current += c
                parts.append(current)
                if len(parts) < 2:
                    continue  # `{x}` is literal in bash
                out: list[str] = []
                for part in parts:
                    out.extend(_expand_braces(word[:start] + part + word[i + 1 :]))
                    if len(out) >= _MAX_BRACE_EXPANSIONS:
                        break
                return out[:_MAX_BRACE_EXPANSIONS]
    return [word]


def _exists_literally(word: str, roots: list[str]) -> bool:
    """Whether ``word`` names an existing file as written (``report[1].txt``)."""
    if Path(_expanduser(word)).is_absolute():
        return Path(_expanduser(word)).exists()
    return any((Path(root) / word).exists() for root in roots)


def _wildcard_matches(pattern: str, name: str) -> bool:
    """``fnmatch`` with the shell's dotfile rule: ``*`` does not match ``.env``."""
    from fnmatch import fnmatchcase

    if name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatchcase(name, pattern)


def _glob_names_secret(arg: str, shell_dirs: list[str]) -> bool:
    """Whether an argument the shell will expand could name a secret.

    Braces are expanded first; an alternative with no wildcard left is
    checked as a path. A wildcard is refused on precise grounds only: a
    pattern starting with a literal character can MATCH an exact secrets name
    or the moved key's basename, or expanding it where the command runs (the
    working directory, the workspace, any ``cd`` target) yields a refused
    file. A bracket expression is refused outright unless it names an existing
    file literally: agent exec does not support character classes, because
    Python's matcher cannot reproduce the shell's. A pattern that merely
    STARTS like a secret name (``c*.txt``) or is bare (``*``, ``*.json``)
    runs unless the disk says otherwise.
    """
    import glob as globbing

    from robothor.settings.env import process_env_get

    names = set(_SECRET_NAMES) | _moved_key_basenames()
    workspace = (process_env_get("ROBOTHOR_WORKSPACE", "") or "").strip()
    roots = [str(Path.cwd()), *shell_dirs] + ([workspace] if workspace else [])
    for word in _expand_braces(arg):
        if not any(ch in word for ch in "*?["):
            if is_secret_path(word) or (
                not word.startswith(("/", "~")) and Path(word).name in _moved_key_basenames()
            ):
                return True
            continue
        base = Path(word).name
        if "[" in word and not _exists_literally(word, roots):
            # Python's fnmatch is not the shell's: it has no POSIX classes
            # (`[[:alpha:]]`) and reads `[^x]` as a set containing `^`. So a
            # bracket expression cannot be judged, and is refused.
            return True
        # Matched against the exact secret NAMES only when the pattern starts
        # with a literal character (`.en?`, `.env*`, `instance-k*`). A bare
        # `*` or `*.json` would match `credentials`, refusing `grep TODO *`;
        # those are judged by what they expand to on disk, below.
        if base[:1] not in ("*", "?") and any(_wildcard_matches(base, n) for n in names):
            return True
        for root in dict.fromkeys(roots):
            pattern = word if Path(_expanduser(word)).is_absolute() else str(Path(root) / word)
            # glob.glob, not Path.glob: it follows the SHELL's rule that `*`
            # does not match a leading dot, which is what will actually run.
            expanded = globbing.glob(str(Path(_expanduser(pattern))))  # noqa: PTH207
            for match in expanded[:256]:
                if is_secret_path(match):
                    return True
    return False


#: The key-file settings by name, wherever they appear. The exec environment
#: never carries them (``robothor.engine.exec_env``), and a command that names
#: one — ``od $GENUS_VAULT_KEY_FILE``, ``cat "${ROBOTHOR_VAULT_KEY_FILE}"`` —
#: is asking for the master key by reference, so it is refused outright.
_KEY_FILE_VARIABLE = re.compile(r"\b(?:GENUS|ROBOTHOR)_(?:VAULT_KEY_FILE|FINGERPRINT_SALT_FILE)\b")

#: Interpreters whose one-liners open files by a string literal.
_INTERPRETERS = frozenset({"python", "python3", "perl", "ruby", "node"})
_STRING_LITERAL = re.compile(r"""['"]([^'"\s]+)['"]""")

#: ``$(<file)``: bash's read-a-file-into-a-word, with no command at all.
_READ_SUBSTITUTION = re.compile(r"\$\(\s*<\s*([^)\s]+)\s*\)")

#: Redirections whose operand is READ.
_INPUT_REDIRECTS = frozenset({"<", "<<<", "<&", "<>"})


def _mentions_moved_key(command: str, tokens: list[str], shell_dirs: list[str]) -> bool:
    """Defence in depth for a moved key or salt: refused whatever the command.

    The rules above judge a command by its verb, and every verb nobody listed
    was a way through. So when an override is set, ANY mention of the key file
    — or of its dedicated directory — refuses the command: as written or
    resolved, as a substring of the command line (which covers interpreter
    one-liners and globs), or as a token or ``name=value`` operand that
    resolves into it (which covers ``..`` and symlink spellings).
    """
    configured = _moved_key_files()
    if not configured:
        return False
    broad = _broad_directories()
    needles: set[str] = set()
    for value in configured:
        expanded = Path(_expanduser(value))
        spellings = set(_key_file_targets(value))
        if expanded.is_absolute():
            spellings.add(str(expanded))  # as written, before symlinks resolve
        for spelled in spellings:
            needles.add(spelled)
            directory = str(Path(spelled).parent)
            if not any(Path(wide).is_relative_to(directory) for wide in broad):
                needles.add(directory)
    # Only absolute, specific needles: never `.`, `/`, home or the workspace.
    needles = {n for n in needles if Path(n).is_absolute() and n not in broad}
    if any(needle and needle in command for needle in needles):
        return True
    for token in tokens:
        for part in (token, token.partition("=")[2]):
            candidate = part.strip("'\"")
            if not candidate:
                continue
            if candidate.startswith(("/", "~")):
                if _is_moved_key_file(candidate):
                    return True
            elif any(_is_moved_key_file(str(Path(d) / candidate)) for d in shell_dirs):
                return True
    return False


def _read_operands(command: str) -> list[str]:
    """Paths a command READS that are not a printer's argument.

    Input redirect operands (``xxd < <file>``, ``base64 <<< ...``), ``dd``'s
    ``if=``, ``$(<file)``, and the string literals of an interpreter
    one-liner (``python -c "open('.env').read()"``).
    """
    found: list[str] = [m.group(1) for m in _READ_SUBSTITUTION.finditer(command)]
    tokens = _tokens(command)
    for index, token in enumerate(tokens):
        # shlex merges a redirect with the separator before it (`\n<`, `;<`,
        # `|<`): the redirect is whatever is left once that is stripped.
        if token.lstrip(";|&\n()") in _INPUT_REDIRECTS and index + 1 < len(tokens):
            found.append(tokens[index + 1])
        elif token.startswith("if="):
            # `of=` is a WRITE: creating a secrets-named file is the send
            # gate's business, as for a copy's destination.
            found.append(token[3:])
    for segment in _segments(command):
        word, args = _command_word(segment)
        if word in _INTERPRETERS:
            for arg in args:
                found.extend(literal.lstrip("<>+") for literal in _STRING_LITERAL.findall(arg))
        if word is not None:
            found.extend(_attached_option_files(word, args))
    return [f.strip("'\"") for f in found if f.strip("'\"")]


def _exec_reads_secret(command: str, *, cwd: str | None = None) -> str | None:
    """The reason a shell command is refused, or None when it may run.

    Refused: a printing command (``cat``, ``grep``, ``head``, ``sed``,
    ``base64`` ...) given a secrets file, or a bare ``printenv``/``env``.
    Allowed: sourcing the file, testing for it, listing its directory,
    counting its lines — anything that uses it without printing it. *cwd* is
    where the command runs: a bare key-file-shaped word that names no file
    there (a jq filter such as ``.key``) is not a secrets file; after a ``cd``
    it is looked up where the ``cd`` lands, and refused when that is unknown.
    """
    # Before the per-segment walk: a procfs environment read has no command word
    # of its own to catch. ``tr '\0' '\n' < /proc/self/environ`` is a redirect,
    # ``grep -a x /proc/$PPID/environ`` hides the path in an argument, and a
    # Python one-liner names no printer at all. Matched on the whole command for
    # that reason — see _PROCFS_ENVIRON for what this is and is not worth.
    if _PROCFS_ENVIRON.search(_normalise_paths(command)) or _MENTIONS_PROC_ENVIRON.search(command):
        return (
            "refused: reading /proc/<pid>/environ or /proc/<pid>/cmdline prints another "
            "process's environment, which holds this instance's credentials. A "
            "credential your agent needs is granted by name in its manifest's "
            "`secrets:` list."
        )

    if _KEY_FILE_VARIABLE.search(command):
        return (
            "refused: the command names the vault key or fingerprint-salt setting, "
            "which points at the instance's master key. It is never read by an agent."
        )

    segments = _segments(command)
    shell_dirs = _changed_directories(segments)
    all_tokens = _tokens(command)
    if _mentions_moved_key(command, all_tokens, shell_dirs):
        return (
            "refused: the command names the vault master key or fingerprint salt, or "
            "the directory they are mounted in. Neither is ever read by an agent."
        )
    for operand in _read_operands(command):
        if is_secret_path(operand) or (
            any(ch in operand for ch in _GLOB_CHARS) and _glob_names_secret(operand, shell_dirs)
        ):
            return (
                f"refused: the command would read {PurePath(operand).name}, a secrets "
                "file. Credentials are supplied to tools by the platform; never read "
                "them from disk."
            )

    moved_names = _moved_key_basenames()
    expandable = _expandable_words(command)
    dirs = _segment_dirs(segments, cwd or str(Path.cwd()), command)
    for tokens, here in zip(segments, dirs, strict=True):
        word, args = _command_word(tokens)
        if word is None:
            continue
        if (
            word == "printenv"
            or (word == "env" and not args)
            or (word == "export" and args == ["-p"])
            or (word in _ENV_PRINTING_BUILTINS and (not args or args == ["-p"]))
        ):
            return f"refused: `{word}` prints the process environment, which holds credentials"
        if word in _PRINTERS:
            program_at = _program_indices(word, args) or set()
            reads = _read_argument_indices(word, args)
            if word in _COPIERS:
                scan = _scan_copy(word, args)
                if scan.backup and scan.destination is not None:
                    destination = args[scan.destination].strip("'\"")
                    if is_secret_path(destination) or PurePath(destination).name in moved_names:
                        return (
                            f"refused: `{word}` with a backup option would rename "
                            f"{PurePath(destination).name}, a secrets file, to a name this "
                            "guard may not recognise. Never back up or overwrite one."
                        )
            for index, arg in enumerate(args):
                if arg.startswith("-"):
                    continue
                candidate = arg.strip("'\"")
                if (
                    here is None
                    and _GLOB_MAGIC.search(candidate)
                    and not candidate.startswith(("/", "~", "$HOME", "${HOME}"))
                    and _glob_could_name_secret(candidate)
                ):
                    return (
                        f"refused: `{word}` would expand {candidate} in a directory the "
                        "command changed to, where it could name a secrets file. Spell the "
                        "directory, or name the files, instead."
                    )
                # Any position, a destination included: `cp {.env,leak.txt}`
                # is ONE argument until the shell expands it into a source.
                # Program text is not filename expansion (an interpreter's
                # one-liner, a searcher's pattern, a sed/awk/jq program), and
                # neither is a word whose glob characters are all quoted.
                if (
                    index not in program_at
                    and (expandable is None or candidate in expandable)
                    and any(ch in candidate for ch in _GLOB_CHARS)
                    and _glob_names_secret(candidate, shell_dirs)
                ):
                    return (
                        f"refused: `{word}` is given {candidate}, a pattern the shell would "
                        "expand to a secrets file. Name the files you mean explicitly."
                    )
                if reads is not None and index not in reads:
                    continue
                moved = index not in program_at and _relative_names_moved_key(
                    candidate, shell_dirs, moved_names, file_only=word in _FILE_ONLY_PRINTERS
                )
                # A bare key-shaped word that names no file here (``.key`` in
                # ``jq -r .key``) is not a secrets file, unless the command's
                # grammar says this operand is a file it reads (``openssl
                # dgst server.key``), which is refused whether or not it exists.
                bare = reads is None and _absent_bare_key_word(candidate, here)
                if (is_secret_path(candidate) and not bare) or moved:
                    name = PurePath(candidate).name
                    if word in _READERS:
                        return (
                            f"refused: `{word}` would read {name}, a secrets file. "
                            "Credentials are supplied to tools by the platform; never copy, "
                            "archive or encode one."
                        )
                    return (
                        f"refused: `{word}` would print {name}, a secrets "
                        "file. Credentials are supplied to tools by the platform; source the "
                        "file to use a value, or ask the operator, but never print it."
                    )
        elif word in _UPLOADERS:
            # An uploader READS its file operand and sends it over the network:
            # the same leak a printer makes, so the same checks. Each operand
            # is a file by its grammar (``@X``, ``-T X``, a source), so the
            # bare key-word exemption does not apply.
            for candidate in _upload_read_operands(word, args):
                if (
                    here is None
                    and _GLOB_MAGIC.search(candidate)
                    and not candidate.startswith(("/", "~", "$HOME", "${HOME}"))
                    and _glob_could_name_secret(candidate)
                ):
                    return (
                        f"refused: `{word}` would expand {candidate} in a directory the "
                        "command changed to, where it could name a secrets file. Spell the "
                        "directory, or name the files, instead."
                    )
                if any(ch in candidate for ch in _GLOB_CHARS) and _glob_names_secret(
                    candidate, shell_dirs
                ):
                    return (
                        f"refused: `{word}` is given {candidate}, a pattern the shell would "
                        "expand to a secrets file. Name the files you mean explicitly."
                    )
                if is_secret_path(candidate) or _relative_names_moved_key(
                    candidate, shell_dirs, moved_names, file_only=True
                ):
                    return (
                        f"refused: `{word}` would send {PurePath(candidate).name}, a secrets "
                        "file. Credentials are supplied to tools by the platform; never "
                        "upload one."
                    )
    return None


#: One shell word of the raw command text: unquoted characters, escapes and
#: quoted strings. Each alternative starts with a different character, so the
#: scan is linear in the command's length.
_SHELL_WORD = re.compile(r"""(?:[^\s;&|()<>'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""")


#: Punctuation that ends a command between two words.
_COMMAND_ENDS = frozenset(";&|()<>\n")

#: ``env`` options whose next-word value :func:`_command_word` skips itself.
_ENV_VALUES_MAIN_SKIPS = frozenset({"-u", "--unset", "-C", "--chdir"})


def _respelled(command: str) -> str:
    """*command* as the guard should read it, word for word.

    Each known wrapper spelled with a path (``/usr/bin/env``, ``'./sudo'``)
    becomes its bare name, so the walk that skips wrappers reaches the command
    it wraps. The separate value of an ``env`` option the walk does not know
    takes a value (``-a NAME``, ``-iu NAME``) becomes ``--``, which the walk
    skips, so the value is not taken for the command; the value of one it does
    know (``-u NAME``, ``-C DIR``) is kept, and the options after either are
    still read as ``env`` options. Every other word is left as written, and no
    word is added or removed. One pass over the words.
    """
    out: list[str] = []
    last = 0
    in_env = False
    replace_next = keep_next = False
    for match in _SHELL_WORD.finditer(command):
        gap = command[last : match.start()]
        if not _COMMAND_ENDS.isdisjoint(gap):
            in_env = replace_next = keep_next = False
        out.append(gap)
        last = match.end()
        word = match.group(0)
        if replace_next or keep_next:
            out.append("--" if replace_next else word)
            replace_next = keep_next = False
            continue
        value = word.replace("'", "").replace('"', "").replace("\\", "")
        name = value.rsplit("/", 1)[-1]
        if "/" in value and "=" not in value and (name in _WRAPPERS or name == "env"):
            word = name
        if name == "env" and "=" not in value:
            in_env = True
        elif in_env and value.startswith("-"):
            _, takes_next = _env_option(value)
            replace_next = takes_next and value not in _ENV_VALUES_MAIN_SKIPS
            keep_next = takes_next and value in _ENV_VALUES_MAIN_SKIPS
        elif "=" not in value:
            in_env = False
        out.append(word)
    out.append(command[last:])
    return "".join(out)


#: A run of characters between whitespace and shell punctuation, quotes and
#: all: the words of :func:`_wrappers_unpathed`, which reads no quoting.
_RAW_WORD = re.compile(r"[^\s;&|()<>]+")

#: A shell variable assignment at the start of a word: ``NAME=``.
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")

_QUOTING = frozenset("'\"\\")


def _wrappers_unpathed(command: str) -> str:
    """*command* with the directory dropped from every word, wherever it
    stands, whose last path component is a known wrapper or ``env`` once
    quotes and backslashes are removed (``/usr/bin/env`` is ``env``).

    It does not tell where a command starts, so no lexing difference can hide
    a wrapper from it. A word that starts as a shell assignment (``A=b/env``)
    is left alone. The word's quote and backslash characters are kept, in
    order, so the quoting around it is unchanged. One pass over the words.
    """

    def unpath(match: re.Match[str]) -> str:
        raw = match.group(0)
        cut = raw.rfind("/")
        if cut < 0 or _ASSIGNMENT.match(raw):
            return raw
        name = raw[cut + 1 :].replace("'", "").replace('"', "").replace("\\", "")
        if name not in _WRAPPERS and name != "env":
            return raw
        kept = "".join(ch for ch in raw[:cut] if ch in _QUOTING)
        return kept + name + "".join(ch for ch in raw[cut + 1 :] if ch in _QUOTING)

    return _RAW_WORD.sub(unpath, command)


def _backslashed_wrapper(command: str) -> bool:
    """True when a word of :func:`_wrappers_unpathed` that it would rewrite --
    a directory, then a known wrapper or ``env`` -- holds a backslash. That
    reading does not track quotes, so it cannot tell a literal backslash in
    single quotes from an escape; such a command is refused instead."""
    for match in _RAW_WORD.finditer(command):
        raw = match.group(0)
        if "\\" not in raw:
            continue
        cut = raw.rfind("/")
        if cut < 0 or _ASSIGNMENT.match(raw):
            continue
        name = raw[cut + 1 :].replace("'", "").replace('"', "").replace("\\", "")
        if name in _WRAPPERS or name == "env":
            return True
    return False


_BACKSLASHED_WRAPPER_REFUSAL = (
    "refused: a wrapper spelled with a path (such as `/usr/bin/env`) has a backslash "
    "in it, which this guard does not read. Write the wrapper without a backslash."
)


#: ``env`` long options that take the next word as a value, and short options
#: that take the rest of their cluster (or the next word). GNU accepts any
#: unambiguous prefix of a long option, so a prefix counts.
_ENV_VALUE_LONGS = ("unset", "argv0")
_ENV_VALUE_SHORTS = frozenset("uaP")

_ENV_UNFOLLOWED_REFUSAL = (
    "refused: this `env` runs its command in a directory this guard does not "
    "follow (`-C` inside an option cluster such as `-iC`, an abbreviated "
    "`--chdir`, more than one `-C`, or one after another option's value). `cd` "
    "to the directory first instead."
)

_ENV_SPLIT_REFUSAL = (
    "refused: `env -S`/`--split-string` builds its command from one string, which "
    "this guard does not read. Run the command directly instead."
)

_ENV_ARGUMENT_REFUSAL = (
    "refused: the word `env` followed by `-C`/`--chdir` reads as running a command "
    "in another directory, so this guard cannot tell where the command reads its "
    "files. Put the option before that word (`grep -C 3 env file`, not "
    "`grep env -C 3 file`), or `cd` first."
)

_UNREADABLE_REFUSAL = (
    "refused: the command could not be read with its wrappers spelled out "
    "(`/usr/bin/env` as `env`). Write it more plainly."
)


def _env_option(option: str) -> tuple[str | None, bool]:
    """``(kind, takes_next)`` for one ``env`` option word. *kind* is ``chdir``
    or ``split`` for those options in any spelling (``-iC``, ``-Sx``,
    ``--ch=d``), else None; *takes_next* is whether the next word is the
    option's value (``-u NAME``, ``-C DIR``)."""
    if option.startswith("--"):
        name, eq, _ = option[2:].partition("=")
        if not name:
            return None, False
        if "chdir".startswith(name):
            return "chdir", not eq
        if "split-string".startswith(name):
            return "split", not eq
        return None, not eq and any(long.startswith(name) for long in _ENV_VALUE_LONGS)
    for index, letter in enumerate(option[1:], start=2):
        last = index == len(option)  # nothing attached: the value is the next word
        if letter == "C":
            return "chdir", last
        if letter == "S":
            return "split", last
        if letter in _ENV_VALUE_SHORTS:
            return None, last
    return None, False


#: Programs that run a command given as their arguments.
_LAUNCHERS = frozenset({"xargs", "find"})


def _legacy_chdir_index(tokens: list[str]) -> int | None:
    """The position of the option :func:`_env_chdir_dir` takes the directory
    from, or None: the same scan, by index. It takes the first ``-C``,
    ``-CDIR``, ``--chdir`` or ``--chdir=DIR`` in the run of option-like words
    after any word ``env``. A run ends at a word that is neither, so the runs
    do not overlap and the scan is linear."""
    i, n = 0, len(tokens)
    while i < n:
        if tokens[i] != "env":
            i += 1
            continue
        j = i + 1
        while j < n and (tokens[j].startswith("-") or "=" in tokens[j]):
            opt = tokens[j]
            if (
                opt in ("-C", "--chdir")
                or opt.startswith("--chdir=")
                or (len(opt) > 2 and opt.startswith("-C"))
            ):
                return j
            j += 1
        i = j
    return None


def _launched_env_refusal(tokens: list[str]) -> str | None:
    """The refusal for an ``env`` that ``xargs`` or ``find -exec`` runs with a
    split-string or chdir option in any spelling, else None. One pass."""
    in_env = False
    j = 0
    while j < len(tokens):
        tok = tokens[j]
        if tok.rsplit("/", 1)[-1] == "env":
            in_env = True
        elif in_env and tok.startswith("-"):
            kind, takes_next = _env_option(tok)
            if kind == "split":
                return _ENV_SPLIT_REFUSAL
            if kind == "chdir":
                return _ENV_UNFOLLOWED_REFUSAL
            if takes_next:
                j += 1
        elif "=" not in tok:
            in_env = False
        j += 1
    return None


def _env_unknown_refusal(option: str) -> str:
    return (
        f"refused: `env` is given `{option}`, an option this guard does not read, so it "
        "cannot tell which command runs. Run the command without that `env` option."
    )


def _env_option_unread(option: str) -> bool:
    """True for an ``env`` option the command-word walk does not read: anything
    but ``-``, ``--``, ``-i``/``-v``/``-0`` flags (alone or clustered),
    ``--ignore-environment``, ``-u NAME``/``-uNAME``, ``--unset NAME`` and
    ``--unset=NAME``. Chdir and split-string options are judged before this."""
    if option in ("-", "--", "--ignore-environment", "--unset") or option.startswith(
        ("--unset=", "-u")
    ):
        return False
    return option.startswith("--") or not set(option[1:]) <= {"i", "v", "0"}


def _env_chain(tokens: list[str]) -> tuple[str | None, list[int]]:
    """Walk the words in front of the segment's command: keywords, ``VAR=val``,
    wrappers and ``env`` with its options. Returns the refusal for an ``env``
    option it cannot follow -- ``-S``, a ``-C`` in a cluster or abbreviated, an
    option the walk does not read (see :func:`_env_option_unread`) -- or for
    such an ``env`` anywhere after ``xargs`` or ``find``, and the positions of
    the plain ``-C`` options. One pass."""
    chdirs: list[int] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        name = tok.rsplit("/", 1)[-1]
        if tok in _SHELL_KEYWORDS or ("=" in tok and not tok.startswith(("-", "/"))):
            i += 1
            continue
        if name in _WRAPPERS:
            i += 2 if name == "timeout" else 1
            continue
        if name != "env":
            if name in _LAUNCHERS and (refused := _launched_env_refusal(tokens[i + 1 :])):
                return refused, chdirs
            break
        i += 1
        while i < len(tokens) and (tokens[i].startswith("-") or "=" in tokens[i]):
            option = tokens[i]
            kind, takes_next = _env_option(option) if option.startswith("-") else (None, False)
            if kind == "split":
                return _ENV_SPLIT_REFUSAL, chdirs
            if kind == "chdir":
                if option != "--chdir" and not option.startswith(("-C", "--chdir=")):
                    return _ENV_UNFOLLOWED_REFUSAL, chdirs  # a cluster or an abbreviation
                chdirs.append(i)
            elif option.startswith("-") and _env_option_unread(option):
                return _env_unknown_refusal(option), chdirs
            i += 2 if takes_next else 1
    return None, chdirs


def _env_unfollowed(tokens: list[str], written: list[str]) -> str | None:
    """The refusal when the segment's command or directory comes from an
    ``env`` this guard does not follow, else None. *tokens* is the segment as
    :func:`_respelled` reads it, *written* the same segment as written.

    It follows exactly one directory shape: a single ``-C DIR``/``-CDIR``/
    ``--chdir DIR``/``--chdir=DIR`` that is the very option
    :func:`_env_chdir_dir` takes the directory from. Refused: an ``env`` option
    :func:`_env_chain` cannot follow, in either reading; two ``-C``; one where
    that lookup takes another word (``env -u -C/x -C x``); and any segment
    where the lookup finds a directory in either reading without one -- an
    ``env -C`` that is only an argument (``cat env -C d key``) or the value of
    another option (``env -u -Cd``).
    """
    refused, chdirs = _env_chain(tokens)
    if refused is None:
        refused, _ = _env_chain(written)
    if refused is not None:
        return refused
    if len(chdirs) > 1:
        return _ENV_UNFOLLOWED_REFUSAL
    legacy = _legacy_chdir_index(tokens)
    if chdirs:
        return None if legacy == chdirs[0] else _ENV_UNFOLLOWED_REFUSAL
    if legacy is not None or _legacy_chdir_index(written) is not None:
        return _ENV_ARGUMENT_REFUSAL
    return None


def _env_refusal(command: str, respelled: str) -> str | None:
    """:func:`_env_unfollowed` for each segment, in both readings, on the
    tokens :func:`_segments` reads (quotes and escapes removed, so ``e''nv``
    and ``e\\nv`` are ``env``). A split-string refusal wins over the others."""
    written = _segments(command)
    read = _segments(respelled) if respelled != command else written
    if len(read) != len(written):
        return _ENV_UNFOLLOWED_REFUSAL  # the readings disagree on the commands
    first: str | None = None
    for tokens, original in zip(read, written, strict=True):
        refused = _env_unfollowed(tokens, original)
        if refused == _ENV_SPLIT_REFUSAL:
            return refused
        first = first or refused
    return first


def exec_reads_secret(command: str, *, cwd: str | None = None) -> str | None:
    """The reason a shell command is refused, or None when it may run: the first
    refusal of :func:`_reads_secret` for one of its :func:`_readings`."""
    return next(filter(None, (_reads_secret(text, cwd=cwd) for text in _readings(command))), None)


def _reads_secret(command: str, *, cwd: str | None = None) -> str | None:
    """The reason a shell command is refused, or None when it may run.

    :func:`_exec_reads_secret`'s verdict, plus refusals that never allow
    anything it refuses: its verdict is returned whenever it refuses.

    * The same verdict on :func:`_respelled` (path-spelled wrappers bare, an
      ``env`` option's separate value not taken for the command), so the
      command a wrapper runs is judged; and on :func:`_wrappers_unpathed`,
      which drops a wrapper's directory wherever the word stands.
    * An ``env`` option the guard does not read or follow (see
      :func:`_env_chain` and :func:`_env_unfollowed`), any
      ``-S``/``--split-string`` included, is refused.

    A reading that raises where the written command did not is a refusal. The
    split-string reason replaces the inner verdict's (``env -S'cat x'`` reads to
    it as a bare ``env``); every other refusal keeps the inner reason.
    """
    refused = _exec_reads_secret(command, cwd=cwd)
    try:
        respelled = _respelled(command)
        env_refused = _env_refusal(command, respelled)
        if env_refused == _ENV_SPLIT_REFUSAL:
            return env_refused
        if refused is None and respelled != command:
            refused = _exec_reads_secret(respelled, cwd=cwd)
        if refused is None:
            unpathed = _wrappers_unpathed(command)
            if unpathed not in (command, respelled):
                refused = _exec_reads_secret(unpathed, cwd=cwd)
        if refused is None and _backslashed_wrapper(command):
            refused = _BACKSLASHED_WRAPPER_REFUSAL
        return refused or env_refused
    except Exception:  # the rewrite may not raise past the guard: refuse instead
        return refused or _UNREADABLE_REFUSAL


# ── credential_path: never read, never named in a command ─────────────────────
#
# A read-only question once led an owner-driven run to fall back to `exec` on
# the engine host and `cat` a CLI tool's OAuth credentials file under the home
# directory: its client secret and refresh token reached the model's context
# and the stored tool output, and the model then called an API with the token.
# The printing rule above did not apply (the CLI's directory and file names were
# on no list). These paths are stricter than the rest of the module: a command
# that so much as NAMES one is refused, whatever its verb, because a CLI or a
# one-liner can read a file no printer word ever touches. Metadata-only verbs
# (`ls`, `test`, `stat`, `wc`, `du`) are the exception.

#: The gate a refusal names, as ``error_type`` and in its text.
CREDENTIAL_GATE = "credential_path"

#: Directories, anywhere on a path, that hold nothing but credentials.
_CREDENTIAL_DIRS = frozenset({".ssh", ".aws", ".kube", ".docker", ".gnupg", "gcloud"})

#: Directories directly under ``.config`` whose NAME starts with one of these:
#: the Google Cloud and Google Workspace CLIs (``gws``, ``gog`` and their
#: suffixed variants) and ``gh``.
_CONFIG_PREFIXES = ("gcloud", "gws", "gog")
_CONFIG_EXACT = frozenset({"gh"})

#: Exact basenames.
_CREDENTIAL_NAMES = frozenset(
    {".netrc", ".npmrc", ".pypirc", ".vault-key", ".git-credentials", ".pgpass"}
)

#: Whole-basename patterns. ``token*.json`` is spelled so ``tokenizer.json`` (a
#: model file, not a credential) stays readable.
_CREDENTIAL_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\.env(\.[a-z0-9_-]+)*",
        r"credentials[a-z0-9_.-]*\.json",
        r"tokens?([-_.][a-z0-9_.-]*)?\.json",
        r"client_secrets?[a-z0-9_.-]*\.json",
    )
)

#: Key material counts only under the home directory: a ``*.pem`` in a test
#: fixture tree elsewhere is not the service user's key.
_HOME_KEY = re.compile(r"[^/]*\.(pem|key)", re.IGNORECASE)

#: Verbs that report on a file without reading what is in it.
_METADATA_VERBS = frozenset({"ls", "test", "[", "[[", "stat", "wc", "du"})

#: Path-shaped runs inside one shell word (``-d @x``, ``--file=x``, a Python
#: string literal in ``python3 -c``).
_PATHISH = re.compile(r"(?:\$\{HOME\}|\$HOME|~)?[\w./~*?\[\]-]+")

CREDENTIAL_REFUSAL = (
    "refused by credential_path: {name} is a secrets file that holds credentials. "
    "The operator hands credentials over through the vault (a `secrets:` grant or "
    "vault_get), never by an agent reading a file; ask the operator for what is "
    "missing instead of reading, printing or passing the file."
)


def _home() -> str:
    try:
        return str(Path.home())
    except RuntimeError:
        return ""


def credential_roots(workspace: str | os.PathLike[str] | None = None) -> tuple[str, ...]:
    """Where a glob may expand and a symlink may resolve: the home directory and
    the workspace, never the whole filesystem. The workspace is first so a
    relative path token joins onto it."""
    roots: list[str] = []
    if workspace:
        roots.append(_expanduser(workspace))
    if home := _home():
        roots.append(home)
    return tuple(roots)


def _home_spelled(word: str) -> str:
    """*word* with ``$HOME``, ``${HOME}`` and a leading ``~`` expanded. Never raises."""
    home = _home()
    if home:
        word = word.replace("${HOME}", home).replace("$HOME", home)
    return _expanduser(word)


def _is_home_spelling(word: str) -> bool:
    """True for ``~``, ``~/...``, ``~user/...`` of a real user, ``$HOME...``."""
    if word.startswith(("$HOME", "${HOME}")):
        return True
    return word.startswith("~") and _expanduser(word) != word


def is_credential_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* is on the credential_path list. Pure (no filesystem access).

    A ``~word`` that names no user stays a literal: the name rules still apply
    to it, and nothing raises.
    """
    import posixpath

    home = _home()
    spelled = posixpath.normpath(PurePath(_home_spelled(str(path))).as_posix())
    p = PurePath(spelled)
    parts = [part.lower() for part in p.parts]
    if any(part in _CREDENTIAL_DIRS for part in parts):
        return True
    for parent, child in zip(parts, parts[1:], strict=False):
        if parent == ".config" and (child in _CONFIG_EXACT or child.startswith(_CONFIG_PREFIXES)):
            return True
    name = p.name
    if name.lower().endswith(_DOC_SUFFIXES):
        return False
    if name.lower() in _CREDENTIAL_NAMES or any(
        pat.fullmatch(name) for pat in _CREDENTIAL_PATTERNS
    ):
        return True
    return _under(spelled, home) and bool(_HOME_KEY.fullmatch(name))


def _under(path: str, root: str) -> bool:
    """*path* is *root* or inside it. A string prefix is not enough: ``/a/wsx``
    is not inside ``/a/ws``."""
    if not root:
        return False
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root if root == "/" else root + "/")


def credential_refusal(path: str | os.PathLike[str]) -> dict[str, str]:
    """The result a tool returns for a credential path (names the file, never a value)."""
    name = PurePath(str(path)).name or str(path)
    return {"error": CREDENTIAL_REFUSAL.format(name=name), "error_type": CREDENTIAL_GATE}


def _named_credential(text: str) -> str | None:
    for match in _PATHISH.finditer(text):
        if is_credential_path(match.group(0)):
            return match.group(0)
    return None


#: Glob magic in a shell word: ``*``, ``?``, a ``[class]`` or a ``{a,b}`` brace.
_GLOB_MAGIC = re.compile(r"[*?[]|\{[^}]*,[^}]*\}")

#: A word a pipeline feeds into a reader, so a metadata verb naming a listed
#: directory upstream (``ls ~/.ssh | xargs cat``, ``find ~/.aws -exec cat``) is
#: not exempt: the directory listing becomes file contents downstream.
_PIPELINE_READERS = frozenset({"xargs"})

#: Directory entries one glob word may visit before the walk gives up. It bounds
#: the WALK, not the matches: a ``**`` over a large tree must cost a bounded
#: number of ``scandir`` entries, whatever it would have matched.
_GLOB_WALK_CAP = 5000

#: Brace variants one word may expand to. Brace groups multiply, so a word with
#: twenty ``{a,b}`` groups is a million variants; past the cap the word is not
#: expanded and only the literal word check applies to it.
_BRACE_CAP = 64


#: A word made only of filename characters and glob or brace syntax: ``*``,
#: ``l*``, ``{a,link}``, ``*.json``. The shell expands these against the working
#: directory (the workspace), so they are paths. A JSON body, a ``key=value`` or
#: a quoted sentence has characters this does not allow.
_FILENAME_GLOB = re.compile(r"[\w.~$/*?\[\]{},@+-]+")


def _looks_like_path(word: str) -> bool:
    """Only these words are expanded or resolved: a separator, a home or dot
    start, a filename-shaped glob, or a basename on the list. Never a JSON body
    (``[{"id": 1}]``)."""
    if word[:1] in ("[", "{") and '"' in word:
        return False
    if "/" in word or word.startswith((".", "~", "$HOME", "${HOME}")):
        return True
    if _GLOB_MAGIC.search(word) and _FILENAME_GLOB.fullmatch(word):
        return True
    name = word.rsplit("/", 1)[-1]
    return name.lower() in _CREDENTIAL_NAMES or any(
        pat.fullmatch(name) for pat in _CREDENTIAL_PATTERNS
    )


def _expand_braces_capped(word: str) -> list[str] | None:
    """``a{b,c}d`` -> ``[abd, acd]``, or None past :data:`_BRACE_CAP` variants.

    Counted before anything is built, so the cap bounds the work as well as the
    result.
    """
    groups = list(re.finditer(r"\{([^{}]*,[^{}]*)\}", word))
    total = 1
    for group in groups:
        total *= len(group.group(1).split(","))
        if total > _BRACE_CAP:
            return None
    out = [word]
    for group in reversed(groups):
        options = group.group(1).split(",")
        out = [w[: group.start()] + o + w[group.end() :] for w in out for o in options]
    return out


def _realpath_is_credential(spelled: str) -> bool:
    """True when *spelled* resolves (symlinks and all) onto a listed path.

    ``os.path.realpath`` resolves every component, so a symlink to a listed file
    and a file under a symlinked directory both land on it. Never raises.
    """
    import os as _os

    try:
        return is_credential_path(_os.path.realpath(spelled))
    except (OSError, ValueError):
        return False


class _WalkBudget:
    """Directory entries left for one glob word's walk."""

    def __init__(self, cap: int) -> None:
        self.left = cap

    def spend(self) -> bool:
        self.left -= 1
        return self.left >= 0


def _scan(directory: str, budget: _WalkBudget) -> list[tuple[str, bool]]:
    """``(name, is_dir)`` for *directory*'s entries, within *budget*."""
    import os as _os

    out: list[tuple[str, bool]] = []
    try:
        with _os.scandir(directory) as entries:
            for entry in entries:
                if not budget.spend():
                    break
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                out.append((entry.name, is_dir))
    except OSError:
        pass
    return out


def _bounded_glob(pattern: str, budget: _WalkBudget) -> list[str]:
    """Shell-style glob of an absolute *pattern*, visiting at most *budget* entries.

    The shell's rules: ``*`` and ``?`` do not match a leading dot unless the
    component starts with one, and ``**`` is any depth of non-hidden directories.
    """
    import fnmatch
    import posixpath

    parts = [p for p in pattern.split("/") if p]
    current = ["/"]
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        nxt: list[str] = []
        if not _GLOB_MAGIC.search(part):
            nxt = [posixpath.join(c, part) for c in current]
        elif part == "**":
            stack = list(current)
            while stack and budget.left > 0:
                d = stack.pop()
                nxt.append(d)
                for name, is_dir in _scan(d, budget):
                    if name.startswith("."):
                        continue
                    if is_dir:
                        stack.append(posixpath.join(d, name))
                    elif last:  # a final ``**`` is ``*`` under sh: files too
                        nxt.append(posixpath.join(d, name))
        else:
            for c in current:
                for name, is_dir in _scan(c, budget):
                    if name.startswith(".") and not part.startswith("."):
                        continue
                    if (last or is_dir) and fnmatch.fnmatchcase(name, part):
                        nxt.append(posixpath.join(c, name))
        current = nxt
        if not current or budget.left <= 0:
            break
    return current


def _glob_hits_credential(word: str, roots: tuple[str, ...], base: str | None = None) -> str | None:
    """A listed path a glob word expands onto, or None.

    Bounded: braces past :data:`_BRACE_CAP` are not expanded, and the walk
    visits at most :data:`_GLOB_WALK_CAP` entries. Confined: only a pattern
    inside *roots* (the workspace and the home directory) is walked, and only a
    hit inside them is considered. A relative word expands in *base*, the
    directory its segment runs in (the workspace unless a ``cd`` moved it).
    """
    import os as _os
    import posixpath

    variants = _expand_braces_capped(word)
    if variants is None:
        return None
    budget = _WalkBudget(_GLOB_WALK_CAP)
    for variant in variants:
        pattern = _home_spelled(variant)
        if variant.startswith("~") and not _is_home_spelling(variant):
            continue  # a `~word` naming no user is a literal, not a home
        if not posixpath.isabs(pattern):
            start = base or (roots[0] if roots else None)
            if start is None:
                continue
            pattern = posixpath.join(start, pattern)
        pattern = posixpath.normpath(pattern)
        if not any(_under(pattern, r) for r in roots):
            continue
        for hit in _bounded_glob(pattern, budget):
            if not any(_under(posixpath.normpath(hit), r) for r in roots):
                continue
            if not _os.path.lexists(hit):
                continue
            if is_credential_path(hit) or _realpath_is_credential(hit):
                return hit
        if budget.left <= 0:
            break
    return None


def _resolvable(token: str, roots: tuple[str, ...], base: str | None = None) -> str | None:
    """*token* as an absolute path to resolve, or None.

    An explicit path (a separator, or a home spelling) is resolved; any other
    word only when it names an entry that exists in *base*, the directory the
    segment runs in (the workspace unless a ``cd`` moved it). So a bare
    ``innocent.txt`` linked onto a key is resolved, and ``.key`` in
    ``jq -r .key`` (no such file) is not.
    """
    import os as _os
    import posixpath

    word = token.strip("'\"")
    if not word:
        return None
    if word.startswith("~") and not _is_home_spelling(word):
        return None
    explicit = "/" in word or _is_home_spelling(word)
    if explicit and not _looks_like_path(word):
        return None
    spelled = _home_spelled(word)
    if not posixpath.isabs(spelled):
        base = base or (roots[0] if roots else None)
        if base is None:
            return None
        spelled = posixpath.join(base, spelled)
    if explicit or _os.path.lexists(spelled):
        return spelled
    return None


def exec_names_credential(command: str, *, roots: tuple[str, ...] = ()) -> dict[str, str] | None:
    """The refusal for a command that reaches a credential path, or None: the
    first one of :func:`_names_credential` for one of its :func:`_readings`."""
    judged = (_names_credential(text, roots=roots) for text in _readings(command))
    return next(filter(None, judged), None)


def _names_credential(command: str, *, roots: tuple[str, ...] = ()) -> dict[str, str] | None:
    """The refusal for a command that reaches a credential path, or None.

    :func:`_exec_names_credential`'s verdict, and when it allows the command,
    the same verdict on :func:`_respelled` and on :func:`_wrappers_unpathed`,
    so ``ls ~/.ssh | /usr/bin/env xargs cat`` is seen to feed a reader. Never allows anything the inner gate
    refuses; a reading that raises where the written command did not is a
    refusal.
    """
    refused = _exec_names_credential(command, roots=roots)
    if refused is not None:
        return refused
    try:
        respelled = _respelled(command)
        if respelled != command:
            refused = _exec_names_credential(respelled, roots=roots)
        unpathed = _wrappers_unpathed(command)
        if refused is None and unpathed not in (command, respelled):
            refused = _exec_names_credential(unpathed, roots=roots)
        return refused
    except Exception:  # the rewrite may not raise past the guard: refuse instead
        return {"error": _UNREADABLE_REFUSAL, "error_type": CREDENTIAL_GATE}


def _exec_names_credential(command: str, *, roots: tuple[str, ...] = ()) -> dict[str, str] | None:
    """The refusal for a command that reaches a credential path, or None.

    Three ways a command reaches one: it NAMES it; a path-like word is
    a glob or brace expansion that expands onto one, or a path that resolves
    (symlinks and all) onto one; or a metadata verb lists a listed directory
    upstream of a reader (``ls ~/.ssh | xargs cat``). *roots* bounds glob
    expansion to the workspace and the home directory. Blocking (it may read the
    filesystem to expand and resolve): call it off the event loop. Never raises.
    """
    segments = _segments(command)
    feeds_reader = any(_command_word(seg)[0] in _PIPELINE_READERS for seg in segments)
    dirs = _segment_dirs(segments, roots[0] if roots else None, command)
    for tokens, here in zip(segments, dirs, strict=True):
        word, cmd_args = _command_word(tokens)
        # A metadata verb (ls, stat, ...) reports on a file without reading it,
        # so it is exempt -- UNLESS its output feeds a reader in the pipeline.
        skip = word in _METADATA_VERBS and not feeds_reader
        # An uploader's file operand carries an `@`/`k=@`/option prefix that
        # hides the path from the per-token scan, so feed it stripped as well.
        extra = _upload_read_operands(word, cmd_args) if word in _UPLOADERS else []
        for token in [*tokens, *extra]:
            globbed = bool(_GLOB_MAGIC.search(token)) and _looks_like_path(token)
            if skip and not globbed:
                continue
            if (hit := _named_credential(token)) is not None:
                return credential_refusal(hit)
            if globbed:
                if (hit := _glob_hits_credential(token, roots, here)) is not None:
                    return credential_refusal(hit)
            elif (path := _resolvable(token, roots, here)) is not None and _realpath_is_credential(
                path
            ):
                return credential_refusal(token)
    return None


def code_names_credential(code: str) -> dict[str, str] | None:
    """The refusal for an ``execute_code`` snippet whose source names a credential path."""
    hit = _named_credential(code)
    return credential_refusal(hit) if hit is not None else None
