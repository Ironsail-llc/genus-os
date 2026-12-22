"""Which files hold an agent's standing instructions, so no agent tool writes them.

``brain/agents/<id>.d/operator.md`` is in every prompt of that agent, and the
``.history/`` beside it says who wrote it. Both change through
:mod:`robothor.engine.operator_instructions` only, which keeps every version and
the name of who saved it. So a tool that writes files or runs commands is
refused them, whatever the agent and whoever asks. Reading them stays allowed.

It follows :mod:`robothor.engine.plugin_paths`: a command is judged by what it
says. One that names the files, by path, variable, link or wildcard, may only
read. None may remove, move or copy over a directory they are in, or change what
a search through one turns up. A command that gets to them without saying so,
through a script written earlier or an archive, is not seen here.
"""

from __future__ import annotations

import os
import re
from fnmatch import fnmatchcase
from itertools import dropwhile, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from robothor.engine.plugin_paths import (
    _FIND_WRITES,
    _MAX_NESTING,
    _STRING_LITERAL,
    _VARIABLE,
    _candidates,
    _expanduser,
    _is_sink,
    _only_reads,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["code_refusal", "command_refusal", "path_refusal"]

_FILES = ("operator.md", ".history")

#: One of the files with no directory before it, or one that does not say which:
#: a variable, a wildcard, an agent's ``.d``.
_NAME = re.compile(
    r"(?:^|[^\w./-]|[^\w.-]/|\.d/)(?:\.{1,2}/)*(?:operator\.md|\.history)(?![\w.-])", re.IGNORECASE
)
#: What makes such a name an agent's: its ``.d``, or the directories above it.
_WHERE = re.compile(r"\.d(?![\w.-])|\b(?:brain|agents)\b", re.IGNORECASE)
#: The engine's own code for them, which takes any name for who saved.
_STORE = re.compile(
    r"\w\.operator_instructions\b|\bimport\b[\w\s,()]{0,200}?\boperator_instructions\b"
)

#: Commands that change the shell and no file.
_SHELL = frozenset({"cd", "pushd", "popd", "read", "fi", "exit"})
#: What starts another command on the files it is given or finds.
_STARTS = frozenset({"xargs", "-exec", "-execdir", "-ok", "-okdir"})
#: The options that say which names a search is for.
_FOR_NAMES = frozenset({"-name", "-iname", "--include", "-g", "--glob"})
#: What a search sees of them: the files, one of the history, an ``<id>.d``.
_FOUND = (*_FILES, "20260101t000000.000000z.json", "x.d")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=\S")
#: What the text does not say: a variable still there, or ``$(…)``.
_UNSAID = re.compile(r"\$(?:\{?[A-Za-z_]|$)")


def _refused() -> dict[str, Any]:
    from robothor.engine.refusal import refusal

    return refusal(
        "Refused: this could change an agent's standing instructions "
        "(brain/agents/<id>.d/operator.md) or their history, which no file tool and no command "
        "may do. To read them, use read_file or cat. To change other files, name only those.",
        gate="policy",
        name="operator_instructions",
        unlock=(
            "an owner or admin changes them in the agent's panel in the dashboard, or asks the "
            "main agent for it in the chat"
        ),
    )


# ─── Paths ───────────────────────────────────────────────────────────


class _Place(NamedTuple):
    """``brain/agents`` in one spelling, and the ``<id>.d`` that are in it. In
    lower case, for a disk that does not tell the two apart."""

    parts: tuple[str, ...]
    agents: tuple[str, ...]


def _places() -> list[_Place]:
    """``brain/agents`` as written, with links followed, and as a sandbox sees it."""
    from robothor.engine import manifest_store
    from robothor.engine.sandbox import SANDBOX_WORKDIR

    path = manifest_store.workspace() / "brain" / "agents"
    agents = tuple(found.name.lower() for found in path.glob("*.d"))
    spelled = (os.path.normpath(path), os.path.realpath(path), f"{SANDBOX_WORKDIR}/brain/agents")
    return [_Place(Path(one.lower()).parts, agents) for one in dict.fromkeys(spelled)]


def _kind(path: str, places: Iterable[_Place]) -> str:
    """``file`` for the text and its history, ``directory`` for the ``<id>.d``
    they are in, ``above`` for a directory over that, else ``""``. A wildcard
    counts for what it can match."""
    parts = Path(path.lower()).parts
    for root, agents in places:
        if not all(map(fnmatchcase, root, parts)):
            continue
        if len(parts) <= len(root):
            return "above"
        agent, *rest = parts[len(root) :]
        if agent.endswith(".d") or any(fnmatchcase(name, agent) for name in agents):
            if not rest:
                return "directory"
            if any(fnmatchcase(name, rest[0]) for name in _FILES):
                return "file"
    return ""


def path_refusal(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    """The refusal for a tool that would write *path*, an absolute one, else None."""
    places, written = _places(), _expanduser(path)
    kinds = {_kind(p, places) for p in (os.path.normpath(written), os.path.realpath(written))}
    return _refused() if kinds & {"file", "directory"} else None


def _kinds(words: Iterable[str], here: str | None, places: list[_Place]) -> set[str]:
    """What the paths are that *words* may stand for, as written and with links
    followed, in the directory *here* (None when the text does not say which)."""
    from robothor.engine.secret_paths import _expand_braces

    kinds: set[str] = set()
    for candidate in (c for word in words for c in _candidates(word)):
        for spelled in _expand_braces(candidate.strip("'\"")):
            path = Path(here or "", _expanduser(spelled))
            if spelled and path.is_absolute():
                kinds.add(_kind(os.path.normpath(path), places))
                kinds.add(_kind(os.path.realpath(path), places))
    return kinds


# ─── Commands ────────────────────────────────────────────────────────


def command_refusal(command: str, *, cwd: str | None = None) -> dict[str, Any] | None:
    """The refusal for a shell command that may change them, else None. Reads
    the disk to follow links: call it off the event loop."""
    command = command.replace("`", " ; ")  # what is in backticks is a command of its own
    return _refused() if _changes(command, cwd or str(Path.cwd()), _places()) else None


def _changes(command: str, cwd: str | None, places: list[_Place], depth: int = 0) -> bool:
    said: list[str] = []
    named = near = searched = handed = writes = False
    for segment, here in _steps(command, cwd):
        if _is_sink(segment):
            continue
        for script in filter(_is_script, segment):
            # `sh -c '…'` hands a whole script over as one word: judged as one.
            if depth == _MAX_NESTING or _changes(script, here, places, depth + 1):
                return True
        words = [word for word in segment if not _is_script(word)]
        said += words
        verb, args = _started(segment)
        kinds = _kinds(segment, here, places)
        named |= "file" in kinds
        if verb is None or verb in _SHELL:
            continue
        through = bool(kinds & {"directory", "above"}) and not _looks_for_others(words)
        near |= through
        actions = _FIND_WRITES & set(words)
        if verb == "for" or (_only_reads(verb, args) and actions <= _STARTS):
            searched |= through
            continue
        if _takes(verb, args, kinds, here, places):
            return True
        searched |= through and bool(actions)
        # Given what a search or a loop turned up, not what the text says.
        handed |= bool(actions) or "xargs" in words or any(map(_UNSAID.search, words[1:]))
        writes = True
    text = _VARIABLE.sub("$", " ".join(said))
    return writes and (named or (searched and handed) or _says(text, near=near))


def _steps(command: str, cwd: str | None) -> list[tuple[list[str], str | None]]:
    """The commands in one, each with the directory it runs in, and with the
    variables put in that the command itself or the environment sets."""
    from robothor.engine.secret_paths import _segment_dirs, _segments
    from robothor.settings.env import process_env_get

    own: dict[str, str] = {}

    def value(match: re.Match[str]) -> str:
        name = match[1] or match[2]
        if name == "PWD":
            return "$PWD"
        return own.get(name) or process_env_get(name, "") or match[0]

    segments = []
    for segment in _segments(command):
        filled = [_VARIABLE.sub(value, word) for word in segment]
        own.update(word.partition("=")[::2] for word in filled if _ASSIGNMENT.match(word))
        segments.append(filled)
    dirs = _segment_dirs(segments, cwd, command)
    return [
        ([word.replace("$PWD", here or "$PWD") for word in segment], here)
        for segment, here in zip(segments, dirs, strict=True)
    ]


def _is_script(word: str) -> bool:
    return any(ch.isspace() for ch in word)


def _started(segment: list[str]) -> tuple[str | None, list[str]]:
    """The command of a segment and its arguments: for ``xargs`` and ``find
    -exec`` the one they start."""
    from robothor.engine.secret_paths import _command_word

    if segment[0] == "for":
        return "for", segment[1:]
    for i, word in enumerate(segment):
        if word in _STARTS:  # and past its options: `-0`, `-n 1`, `-I {}`
            rest = segment[i + 1 :]
            segment = list(dropwhile(lambda w: not re.match(r"[A-Za-z/.~$]", w), rest))
            break
    return _command_word(segment)


def _looks_for_others(segment: list[str]) -> bool:
    """A search (``find``, ``grep -r``) for names that none of theirs fits."""
    words = [part for word in segment for part in word.split("=", 1)]
    names = [name.lower() for option, name in pairwise(words) if option in _FOR_NAMES]
    if not names or {"!", "-not"} & set(segment):
        return False
    return not any(fnmatchcase(own, name) for own in _FOUND for name in names)


def _takes(
    verb: str, args: list[str], kinds: set[str], here: str | None, places: list[_Place]
) -> bool:
    """Whether a writing command is given the directory they are in, or removes,
    moves or writes over one above it."""
    from robothor.engine.secret_paths import _DIR_OPTION_VERBS

    if verb == "mkdir":
        return False
    if verb in _DIR_OPTION_VERBS and "directory" in _kinds(["."], here, places):
        return True  # `tar -C dir`: *here* is already that directory
    operands = [arg for arg in args if not arg.startswith("-")]
    over = operands if verb == "rm" else operands[:-1] if verb == "mv" else []
    if verb in ("cp", "mv", "ln", "install", "rsync"):
        for source in operands[:-1]:
            contents = verb == "rsync" and source.endswith("/")
            name = "" if contents else source.rstrip("/").rsplit("/", 1)[-1]
            over = [*over, f"{operands[-1]}/{name}"]
    return "directory" in kinds or bool(_kinds(over, here, places) - {""})


def _says(text: str, *, near: bool) -> bool:
    """Whether *text* names the files, or the engine's own code for them. *near*:
    it is also given a directory they are in."""
    name = _NAME.search(text) and (near or _WHERE.search(text))
    return bool(name or _STORE.search(text))


def code_refusal(code: str, *, cwd: str | None = None) -> dict[str, Any] | None:
    """The refusal for Python source that names them or their directory, else
    None. The text does not say what it does with them, so a snippet that only
    reads is refused too. Reads the disk, as :func:`command_refusal` does."""
    kinds = _kinds(_STRING_LITERAL.findall(code), cwd or str(Path.cwd()), _places())
    named = kinds & {"file", "directory"} or _says(code, near="above" in kinds)
    return _refused() if named else None
