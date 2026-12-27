"""Which files an owner or admin keeps through Genus, so no agent tool writes them.

``brain/agents/<id>.d/operator.md`` is in every prompt of that agent, and the
``.history/`` beside it says who wrote it. Both change through
:mod:`robothor.engine.operator_instructions` only. Everything in
``brain/workflows/`` says what a workflow does, whether it is paused and when it
runs, and changes through :mod:`robothor.engine.workflow_control` only. Both keep
who saved it and, of a text, every version. So a tool that writes files or runs
commands is refused them, whatever the agent and whoever asks. Reading them stays
allowed.

It follows :mod:`robothor.engine.plugin_paths`: a command is judged by what it
says. One that names the files, by path, variable, link or wildcard, may only
read. None may remove, move or copy over a directory they are in, or change what
a search through one turns up. That holds for the usual ways to write it. What
gets to them without saying so, through a script written earlier, an archive or
a loop in Python, is not seen here: the history then shows the change without a
name, and it can be undone.
"""

from __future__ import annotations

import ast
import os
import re
import shlex
from fnmatch import fnmatchcase
from itertools import dropwhile, groupby, pairwise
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
    from collections.abc import Iterable, Iterator

__all__ = ["code_refusal", "command_refusal", "path_refusal"]

_FILES = ("operator.md", ".history")

#: One of the files with no directory before it, or one that does not say which:
#: a variable, a wildcard, an agent's ``.d``. Not Python's ``get(url).history``.
_NAME = re.compile(
    r"(?:^|[^\w./)\]-]|[^\w.-]/|\.d/)(?:\.{1,2}/)*(?:operator\.md|\.history)(?![\w.(-])",
    re.IGNORECASE,
)
#: What makes such a name an agent's: its ``.d``, or the directories above it.
_WHERE = re.compile(r"\.d(?![\w.-])|\b(?:brain|agents)\b", re.IGNORECASE)
#: What a name follows that does not say which directory it is in.
_ALONE = r"(?:^|[^\w./)\]-]|[^\w.-]/)(?:\.{1,2}/)*"
#: ``brain/workflows``, also in parts: ``Path("brain") / "workflows"``.
_WORKFLOWS = re.compile(
    rf"""{_ALONE}brain(?:/+|['"][\s,/()+]{{1,10}}['"]/?)workflows(?![\w.-])""", re.IGNORECASE
)
#: A skill's private versions, including paths assembled in a snippet.
_SKILL_HISTORY = re.compile(
    r"""\bskills\b[^\r\n]{0,240}[/\\'" ]\.history(?![\w.-])""", re.IGNORECASE
)
#: The engine's own code for them, which takes any name for who saved.
_CODE = r"(?:operator_instructions|operator_files|published_text|operator_skills|admin_skills|workflow_edits|workflow_texts|text_history)\b"
_STORE = re.compile(rf"\w\.{_CODE}|\bimport\b[\w\s,()]{{0,200}}?\b{_CODE}")

#: Commands that change the shell and no file.
_SHELL = frozenset({"cd", "pushd", "popd", "export", "for", "read", "fi", "exit"})
#: The last word of a loop or a group. A pipe after it takes all that it printed.
_ENDS = frozenset({"done", "fi", "esac", "}"})
#: What starts another command on the files it is given or finds.
_STARTS = frozenset({"xargs", "-exec", "-execdir", "-ok", "-okdir"})
#: ``grep`` goes into a directory with one of these only.
_GREPS = frozenset({"grep", "egrep", "fgrep"})
_INTO = re.compile(r"-\w*[rR]\w*|--.*recurs.*|recurse")
#: The options that say which names a search is for.
_FOR_NAMES = frozenset({"-name", "-iname", "--include", "-g", "--glob"})
#: What a search sees of them: the files, one of the history, the directories.
#: Beside these, the names in ``brain/workflows`` (:func:`_set`).
_FOUND = (*_FILES, "20260101t000000.000000z.json", "x.d", "workflows")
#: A variable that is set, to no more than a path can have.
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=\S.{0,4096}", re.DOTALL)
#: ``$(…)``, ``<(…)`` or backticks, with no other of them inside.
_INNER = re.compile(
    r"""[$<]\(((?:\\.|[^\\()'"`]|'[^']*'|"(?:\\.|[^\\"])*")*)\)|`([^`]*)`""", re.DOTALL
)
#: A variable written with more than its name: ``${f#./}``, ``${files[@]}``.
_PART = re.compile(r"\$\{(\w+)[^\w}]")
#: How many of them inside each other are told apart.
_DEEPEST = 20
#: What starts a command from Python.
_RUNS = re.compile(r"\bsubprocess\b|\bos\.(?:system|popen)\b|\bcreate_subprocess_\w+")


def _refused() -> dict[str, Any]:
    from robothor.engine.refusal import refusal

    return refusal(
        "Refused: this could change an agent's standing instructions "
        "(brain/agents/<id>.d/operator.md), what is set for a workflow (brain/workflows) or the "
        "history of these or a skill, which no file tool and no command may do. To read them, use read_file "
        "or cat. To change other files, name only those.",
        gate="policy",
        name="operator_instructions",
        unlock=(
            "an owner or admin changes them in the dashboard, in the agent's panel or under "
            "Automations, or asks the main agent for it in the chat"
        ),
    )


# ─── Paths ───────────────────────────────────────────────────────────


class _Place(NamedTuple):
    """``brain/agents`` in one spelling and the ``<id>.d`` that are in it, or
    ``brain/workflows``, which is theirs as a ``whole``, and the files in that. In
    lower case, for a disk that does not tell the two apart."""

    parts: tuple[str, ...]
    names: tuple[str, ...]
    whole: bool = False
    skill_tree: bool = False


def _places() -> list[_Place]:
    """Protected directories as written, with links followed and inside a sandbox."""
    from robothor.engine import manifest_store
    from robothor.engine.sandbox import SANDBOX_WORKDIR

    brain, places = manifest_store.workspace() / "brain", []
    for path, those, whole in ((brain / "agents", "*.d", False), (brain / "workflows", "*", True)):
        names = tuple(found.name.lower() for found in path.glob(those))
        sandboxed = f"{SANDBOX_WORKDIR}/brain/{path.name}"
        spelled = dict.fromkeys((os.path.normpath(path), os.path.realpath(path), sandboxed))
        places += [_Place(Path(one.lower()).parts, names, whole) for one in spelled]
    from robothor.engine.skills import instance_skills_dir

    skills = instance_skills_dir()
    for spelling in {
        str(skills.absolute()),
        os.path.realpath(skills),
        f"{SANDBOX_WORKDIR}/brain/skills",
    }:
        places.append(_Place(Path(spelling.lower()).parts, (), skill_tree=True))
    return places


def _kind(path: str, places: Iterable[_Place]) -> str:
    """``file`` for one of the files, ``directory`` for the one they are in, ``above``
    for one over that, else ``""``. A wildcard counts for what it can match."""
    parts = Path(path.lower()).parts
    kinds = {_kind_in(place, parts) for place in places}
    return next((kind for kind in ("file", "directory", "above") if kind in kinds), "")


def _kind_in(place: _Place, parts: tuple[str, ...]) -> str:
    root = place.parts
    if not all(map(fnmatchcase, root, parts)):
        return ""
    if place.skill_tree:
        path = parts[len(root) :]
        if path and path[0] == ".archive":
            path = path[1:]
        if len(path) <= 1:
            # The skill root and each skill are ancestors of the protected
            # history. Ordinary writes to individual skill assets still work.
            return "above"
        if any(fnmatchcase(".history", name) for name in path[1:]):
            return "file"
        return ""
    if place.whole and len(parts) >= len(root):
        # `brain/*` is read or copied as `brain` is.
        directory = "directory" if parts[-1] == root[-1] else "above"
        return "file" if len(parts) > len(root) else directory
    if len(parts) <= len(root):
        return "above"
    agent, *rest = parts[len(root) :]
    if agent.endswith(".d") or any(fnmatchcase(name, agent) for name in place.names):
        if not rest:
            return "directory"
        if any(fnmatchcase(name, rest[0]) for name in _FILES):
            return "file"
    return ""


def _set(places: Iterable[_Place]) -> set[str]:
    """The names of what is in ``brain/workflows``."""
    return {name for place in places if place.whole for name in place.names}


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
    words = (word for word in words if "\0" not in word)  # which no path can hold
    for candidate in (c for word in words for c in _candidates(word)):
        for spelled in _expand_braces(candidate.strip("'\"")):
            path = Path(here or "", _expanduser(spelled))
            if spelled and path.is_absolute():
                kinds.add(_kind(os.path.normpath(path), places))
                kinds.add(_kind(os.path.realpath(path), places))
    return kinds


# ─── Commands ────────────────────────────────────────────────────────


def command_refusal(command: str, *, cwd: str | None = None) -> dict[str, Any] | None:
    """The refusal for a shell command that may change them, else None:
    :func:`_command_refusal`'s for one of the command's readings. Reads the disk
    to follow links: call it off the event loop."""
    from robothor.engine.secret_paths import _readings

    judged = (_command_refusal(text, cwd=cwd) for text in _readings(command))
    return next(filter(None, judged), None)


def _command_refusal(command: str, *, cwd: str | None) -> dict[str, Any] | None:
    from robothor.engine.secret_paths import _Run

    run = isinstance(command, _Run)
    inner: dict[str, str] = {}

    def name(match: re.Match[str]) -> str:
        inner[f"_inner{len(inner)}"] = match[1] or match[2] or ""
        return f"${{_inner{len(inner) - 1}}}"

    for _ in range(_DEEPEST):
        command = _INNER.sub(name, command)
    reading = _Reading(_places(), inner, run)
    return _refused() if reading.changes(command, cwd or str(Path.cwd())) else None


class _Step(NamedTuple):
    """One command of a line, or the file of a redirect: the operator before it,
    its words, and the directory it runs in (None when the text does not say)."""

    before: str
    words: list[str]
    here: str | None

    @property
    def redirected(self) -> bool:
        return "<" in self.before or ">" in self.before


class _Reading:
    """What a command has said so far, while it is read.

    A search through a directory of theirs turns up their names. ``found`` is
    what holds these then: a ``$(…)``, a variable, a file. A command that writes
    is refused them; one that only reads hands them on through its pipe.
    ``run``: it is read as the shell runs it, and so is a script or a ``$(…)`` in it.
    """

    def __init__(
        self, places: list[_Place], inner: dict[str, str], run: bool, depth: int = 0
    ) -> None:
        self.places, self.inner, self.run, self.depth = places, inner, run, depth
        self.said: list[str] = []
        self.found: set[str] = set()
        self.named = self.near = self.writes = self.refused = False

    def changes(self, command: str, cwd: str | None) -> bool:
        """Whether *command* may change them."""
        self.read(command, cwd)
        if self.refused or not self.writes:
            return self.refused
        # The command as it is: a path in parts is known by its quotes.
        named = self.named or bool(_WORKFLOWS.search(command))
        text = _VARIABLE.sub("$", " ".join(self.said))
        return named or _says(text, self.places, near=self.near)

    def read(self, command: str, cwd: str | None) -> bool:
        """Goes through *command*; True when it prints what a search turned up."""
        from robothor.engine.secret_paths import _as_run

        steps = _steps(_as_run(command) if self.run else command, cwd, self.inner)
        fed = out = printed = False
        last = [""]
        for step in steps:
            if _is_sink(step.words):
                continue
            filled = last[-1] if step.before == "(" else ""
            if not step.redirected:
                # A pipe, or the rest of a `find` after its `-exec … \\;`.
                piped = "|" in step.before.replace("||", "") or step.words[0].startswith("-")
                printed |= out and not piped
                whole = ")" in step.before or last[0] in _ENDS
                fed = piped and (out or (whole and printed))
                last = step.words
            out = self._take(step, steps, fed=fed, out=out)
            if out and filled.endswith("="):  # `files=($(…))`
                self.found.add(f"${filled[:-1]}")
        return printed or out

    def _take(self, step: _Step, steps: list[_Step], *, fed: bool, out: bool) -> bool:
        """Judges one step. *fed*: its pipe brings what a search turned up. *out*:
        the command before a redirect prints that. The answer: whether this one does."""
        words, here = step.words, step.here
        verb, args = ("", words) if step.redirected else _started(words)
        for script in filter(_is_script, words):
            # `sh -c '…'` hands a whole script over as one word: judged as one.
            within = _Reading(self.places, self.inner, self.run, self.depth + 1)
            self.refused |= self.depth == _MAX_NESTING or within.changes(script, here)
        plain = [word for word in words if not _is_script(word)]
        self.said += plain
        kinds = _kinds([*words, "."] if _searches_here(verb, args) else words, here, self.places)
        self.named |= "file" in kinds
        given = self._given(plain, here)
        if given:  # `F=$(…)`: what `$F` holds, `${F%.md}` does too
            set_to = (word.partition("=") for word in plain if _ASSIGNMENT.fullmatch(word))
            self.found.update(f"${name}" for name, _, _ in set_to)
        holds = given or not self.found.isdisjoint(plain)
        if step.before.endswith("<") and len(words) == 1:
            return out or holds
        others = _looks_for_others(verb, words, self.places)
        through = bool(kinds & {"directory", "above"}) and not others
        if verb == "read" or "xargs" in words:
            fed = fed or holds or any(map(self._pours, steps))
        if verb == "read" and fed:
            self.found.update(f"${arg}" for arg in args)
        elif verb == "for":
            self.near |= through
            self.found.update(f"${arg}" for arg in args[:1] if through or given)
        if verb is None or verb in _SHELL:
            return fed and verb is None
        self.near |= through
        actions = _FIND_WRITES & set(words)
        if _only_reads(verb, args) and actions <= _STARTS:
            return verb != "wc" and (through or fed or holds)
        self.writes = True
        if step.redirected:
            end = words[0] if _PART.match(words[0]) else words[0].rsplit("/", 1)[-1]
            handed = self._given([end], here)
            self.found.update(words[:1] if out else ())
        else:
            if verb == "tee" and fed:
                self.found.update(arg for arg in args if not arg.startswith("-"))
            handed = self._given(plain[1:], here) or (fed and "xargs" in words)
            handed |= bool(actions) and (through or fed)
        self.refused |= handed or _takes(verb, args, kinds, here, self.places)
        return fed or holds

    def _given(self, words: list[str], here: str | None) -> bool:
        """Whether a variable or a ``$(…)`` in *words* holds what a search turned up."""
        names = [match[1] or match[2] for word in words for match in _VARIABLE.finditer(word)]
        names += [name for word in words for name in _PART.findall(word)]
        for name in names:
            if name in self.inner and self.read(self.inner.pop(name), here):
                self.found.add(f"${name}")
        return any(f"${name}" in self.found for name in names)

    def _pours(self, step: _Step) -> bool:
        """Whether *step* is ``< …`` with what a search turned up."""
        file = step.words[:1] if step.before.endswith("<") else []
        return self._given(file, step.here) or not self.found.isdisjoint(file)


def _steps(command: str, cwd: str | None, inner: dict[str, str]) -> list[_Step]:
    """The commands in one, with the variables put in that the command itself or
    the environment sets."""
    from robothor.engine.secret_paths import _segment_dirs, _tokens
    from robothor.settings.env import process_env_get

    own: dict[str, str] = {}

    def value(match: re.Match[str]) -> str:
        name = match[1] or match[2]
        if name in inner:  # what is in it sees the same variables
            inner[name] = _VARIABLE.sub(value, inner[name])
            return match[0]
        if name == "PWD":
            return "$PWD"
        return own.get(name) or process_env_get(name, "") or match[0]

    cut: list[tuple[str, list[str]]] = []
    before = ""
    for operator, tokens in groupby(_tokens(command), _is_operator):
        if operator:
            before = "".join(tokens)
            continue
        words = [_VARIABLE.sub(value, token) for token in tokens]
        own.update(word.partition("=")[::2] for word in words if _ASSIGNMENT.fullmatch(word))
        cut.append((before, words))
    dirs = _segment_dirs([words for _, words in cut], cwd, command)
    return [
        _Step(before, [word.replace("$PWD", here or "$PWD") for word in words], here)
        for (before, words), here in zip(cut, dirs, strict=True)
    ]


def _is_operator(token: str) -> bool:
    return bool(token) and not token.strip("|&;()<>\n")


def _is_script(word: str) -> bool:
    return any(ch.isspace() for ch in word)


def _started(segment: list[str]) -> tuple[str | None, list[str]]:
    """The command of a segment and its arguments: for ``xargs`` and ``find
    -exec`` the one they start."""
    from robothor.engine.secret_paths import _SHELL_KEYWORDS, _command_word

    loop = list(dropwhile(lambda word: word in _SHELL_KEYWORDS - {"for"}, segment))
    if loop[:1] == ["for"]:
        return "for", loop[1:]
    for i, word in enumerate(segment):
        if word in _STARTS:  # and past its options: `-0`, `-n 1`, `-I {}`
            rest = segment[i + 1 :]
            segment = list(dropwhile(lambda w: not re.match(r"[A-Za-z/.~$]", w), rest))
            break
    return _command_word(segment)


def _searches_here(verb: str | None, args: list[str]) -> bool:
    """A search that is told no directory: ``grep -r Bob``, ``find -type f``, ``ls``."""
    if verb == "find":
        return not args or args[0].startswith("-")
    told = sum(not arg.startswith("-") for arg in args)
    return (verb == "ls" and told == 0) or (verb in _GREPS | {"rg"} and told < 2)


def _looks_for_others(verb: str | None, segment: list[str], places: list[_Place]) -> bool:
    """A search (``find``, ``grep -r``) for names that none of theirs fits, or a
    ``grep`` that goes into no directory."""
    started = _FIND_WRITES & set(segment)  # by a `find`, which does the searching
    if verb in _GREPS and not started and not any(map(_INTO.fullmatch, segment)):
        return True
    words = [part for word in segment for part in word.split("=", 1)]
    names = [name.lower() for option, name in pairwise(words) if option in _FOR_NAMES]
    if not names or {"!", "-not"} & set(segment):
        return False
    return not any(fnmatchcase(own, name) for own in {*_FOUND, *_set(places)} for name in names)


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


def _says(text: str, places: list[_Place], *, near: bool) -> bool:
    """Whether *text* names the files, or the engine's own code for them. *near*:
    it is also given a directory they are in."""
    name = _NAME.search(text) and (near or _WHERE.search(text))
    if (those := _set(places)) and (near or "brain" in text.lower()):
        one = "|".join(map(re.escape, those))
        name = name or re.search(rf"{_ALONE}(?:{one})(?![\w.(-])", text, re.IGNORECASE)
    return bool(
        name or _WORKFLOWS.search(text) or _SKILL_HISTORY.search(text) or _STORE.search(text)
    )


def code_refusal(code: str, *, cwd: str | None = None) -> dict[str, Any] | None:
    """The refusal for Python source that names them or their directory, or runs a
    command that may change them, else None. The text does not say what it does
    with a name, so a snippet that only reads is refused too. Reads the disk, as
    :func:`command_refusal` does."""
    places = _places()
    kinds = _kinds(_STRING_LITERAL.findall(code), cwd or str(Path.cwd()), places)
    if kinds & {"file", "directory"} or _says(code, places, near="above" in kinds):
        return _refused()
    refusals = (command_refusal(command, cwd=cwd) for command in _commands(code))
    return next(filter(None, refusals), None)


def _commands(code: str) -> Iterator[str]:
    """What Python source that starts commands may start: each text in it, and each
    list of words. A value put into a text at run time is ``$x``."""
    try:
        tree = ast.parse(code if _RUNS.search(code) else "")
    except (SyntaxError, ValueError):
        return  # it does not run either
    for node in ast.walk(tree):
        if isinstance(node, ast.List | ast.Tuple):
            yield shlex.join(filter(None, map(_text, node.elts)))
        elif text := _text(node):
            yield text


def _text(node: ast.AST) -> str:
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(part) or "$x" for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
