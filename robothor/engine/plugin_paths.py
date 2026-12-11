"""Which files decide what code the engine imports, so no agent tool writes them.

Everything under ``ROBOTHOR_PLUGIN_DIR`` is on the engine's import path: a
``sitecustomize.py`` there runs at the next engine start, and a
``*.dist-info/entry_points.txt`` naming a ``genus.*`` group is imported on the
next plugin reload. Inside the engine that code holds what the exec scrub keeps
away from agent subprocesses: the database and signing credentials and the
vault key. The plugin lockfile and the files beside it (the grants cache, the
owner marker) decide which of those distributions may load.

The deployment mounts the plugin directory read-only and installs through an
install Job, so this is the second wall, for an engine whose directory is
writable anyway. It follows :mod:`robothor.engine.secret_paths`: the rule is
about PATHS, decided before anything is opened, and an ``exec`` command that
names one of them anywhere is refused unless every part of it only reads.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
from pathlib import Path, PurePosixPath

logger = logging.getLogger(__name__)

__all__ = ["REFUSAL", "exec_writes_managed", "is_managed_path"]

REFUSAL = "Refused: the plugin directory is managed by the install Job; agents cannot write it."

#: Files beside the lockfile that it is read together with.
_LOCK_COMPANIONS = (".grants.json", ".tenant")


def _expanduser(path: str | os.PathLike[str]) -> str:
    """``~`` expanded; a ``~word`` that names no user stays as written.

    ``Path.expanduser`` raises ``RuntimeError`` for one (``~40%``), and an exec
    gate must answer every command rather than crash on its text.
    """
    return os.path.expanduser(str(path))  # noqa: PTH111 - Path.expanduser raises


def _resolve(path: str | os.PathLike[str]) -> Path:
    """Absolute, ``..`` and symlinks resolved, a missing tail allowed."""
    return Path(_expanduser(path)).resolve(strict=False)


def _managed() -> tuple[list[Path], list[Path]]:
    """(directories, files) no agent tool may write, resolved."""
    from robothor.plugins.installer import _plugin_target_dir

    dirs: list[Path] = []
    files: list[Path] = []
    plugin_dir = _plugin_target_dir()
    if plugin_dir:
        dirs.append(_resolve(plugin_dir))
    try:
        from robothor.plugins.lockfile import lockfile_path

        lock = lockfile_path()
    except Exception as exc:  # noqa: BLE001 - no lockfile path means none to guard
        logger.debug("Plugin lockfile: path unavailable (%s)", type(exc).__name__)
        lock = None
    if lock is not None:
        resolved = _resolve(lock)
        files.append(resolved)
        files.extend(resolved.with_name(resolved.name + suffix) for suffix in _LOCK_COMPANIONS)
    return dirs, files


def _is_managed(resolved: Path, dirs: list[Path], files: list[Path]) -> bool:
    return resolved in files or any(resolved == d or resolved.is_relative_to(d) for d in dirs)


def is_managed_path(path: str | os.PathLike[str]) -> bool:
    """True when writing *path* would change what the engine imports."""
    dirs, files = _managed()
    if not dirs and not files:
        return False
    return _is_managed(_resolve(path), dirs, files)


# ─── exec ───────────────────────────────────────────────────────────────────

#: Commands that only read, so naming a managed path in them is harmless.
#: Everything else -- copiers, archivers, interpreters, package managers, a
#: verb this list has never heard of -- counts as a writer (fail closed).
_READERS = frozenset(
    {
        "ls",
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "stat",
        "file",
        "wc",
        "du",
        "tree",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "sha256sum",
        "sha1sum",
        "md5sum",
        "diff",
        "cmp",
        "realpath",
        "readlink",
        "basename",
        "dirname",
        "echo",
        "printf",
        "test",
        "[",
        "true",
        "false",
        "pwd",
        "find",
        "genus",
    }
)

#: ``find`` actions that change the filesystem.
_FIND_WRITES = frozenset(
    {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
)

#: ``genus`` verbs that write the plugin directory or the lockfile.
_GENUS_PLUGIN_WRITES = frozenset({"install", "remove", "sync", "enable", "disable"})

_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_STRING_LITERAL = re.compile(r"""['"]([^'"\s]+)['"]""")
_GLOB_CHARS = frozenset("*?[")


def _expand_variables(word: str, cwd: str) -> str:
    from robothor.plugins.installer import _plugin_target_dir
    from robothor.settings.env import process_env_get

    def value(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name == "PWD":
            return cwd
        if name == "ROBOTHOR_PLUGIN_DIR":
            return _plugin_target_dir()
        return process_env_get(name, "") or ""

    return _VARIABLE.sub(value, word)


def _candidates(token: str) -> list[str]:
    """The path spellings one shell word may carry."""
    out = [token]
    out.extend(_STRING_LITERAL.findall(token))
    # `of=/x`, `--target=/x`, `a:b`
    for sep in ("=", ":"):
        for word in list(out):
            if sep in word:
                out.extend(part for part in word.split(sep) if part)
    # A redirect glued to its target: `>file`, `2>>file`.
    out.extend(word.lstrip("0123456789&>") for word in list(out) if ">" in word)
    return out


#: Names that turn a shell's leading-dot rule off, or carry options into a
#: child shell: the options themselves, and the variables bash and sh read
#: their options or a startup file from.
_DOTFILE_GLOBBING = re.compile(
    r"dotglob|GLOBIGNORE|glob_?dots|BASHOPTS|SHELLOPTS|BASH_ENV", re.IGNORECASE
)
#: Words that set shell options or run text this gate has not read.
_OPTION_SETTERS = frozenset({"shopt", "setopt", "eval", "source"})
#: `bash -O <option>` and `set -o <option>`: an option flag counts only in a
#: segment that runs a shell or `set`, so `curl -o out.json` is not one.
_OPTION_FLAGS = frozenset({"-O", "+O", "-o", "+o"})
_OPTION_TAKERS = frozenset({"set", "sh", "bash", "dash", "zsh", "ksh"})


def _may_glob_dotfiles(command: str, segments: list[list[str]]) -> bool:
    """True unless the command is plain enough to know the leading-dot rule holds.

    This fails closed. A wildcard is narrowed to non-dot names only for a
    command whose every word is written out; anything else is judged as before,
    with each wildcard taken at its widest:

    - any ``$`` or backtick. A name can be assembled at run time
      (``declare GLOB${x}IGNORE=1``, ``$'\x49'``, ``$(...)``), so no expansion
      at all is trusted;
    - an option or option-carrying variable named anywhere, in the raw text, in
      the de-quoted words (``shopt -s dot''glob`` only spells it there) or in a
      brace expansion (``declare GLOB{IGNORE,X}=1``);
    - a word that sets options or runs unread text (``shopt``, ``setopt``,
      ``eval``, ``source``, a leading ``.``), an ``ENV=`` assignment, or an
      option flag on a shell or on ``set``.
    """
    from robothor.engine.secret_paths import _expand_braces

    if "$" in command or "`" in command or _DOTFILE_GLOBBING.search(command):
        return True
    for segment in segments:
        names = [tok.rsplit("/", 1)[-1] for tok in segment]
        if names[:1] == ["."]:
            return True
        takes_options = any(name in _OPTION_TAKERS for name in names)
        for token, name in zip(segment, names, strict=True):
            if name in _OPTION_SETTERS or token.startswith("ENV="):
                return True
            if takes_options and token in _OPTION_FLAGS:
                return True
            if any(_DOTFILE_GLOBBING.search(word) for word in _expand_braces(token)):
                return True
    return False


def _component_matches(name: str, pattern: str, dotfiles: bool) -> bool:
    """One path component against one glob component, the way a shell matches.

    A wildcard does not match a leading dot: ``*`` in a directory names
    ``notes`` and never ``.robothor``, so ``count(*)`` in a query or ``rm *.tmp``
    in the workspace names no managed path. ``fnmatch`` has no such rule, which
    refused every command that held an asterisk anywhere above a managed
    dot-directory. The dot has to be written (``.*``, ``.plug*``) unless the
    command may turn that rule off (:func:`_may_glob_dotfiles`), in which case
    every wildcard is taken at its widest.
    """
    if not dotfiles and name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, pattern)


def _glob_names(pattern: str, targets: list[Path], *, dotfiles: bool = False) -> bool:
    """True when a glob could match a managed path or something under one."""
    parts = PurePosixPath(pattern).parts
    for target in targets:
        tparts = target.parts
        n = min(len(parts), len(tparts))
        if n and all(_component_matches(tparts[i], parts[i], dotfiles) for i in range(n)):
            return True
    return False


def _names_managed(
    token: str,
    bases: list[str],
    dirs: list[Path],
    files: list[Path],
    cwd: str,
    *,
    dotfiles: bool = False,
) -> bool:
    from robothor.engine.secret_paths import _expand_braces

    for raw in _candidates(token):
        expanded = _expand_variables(raw.strip("'\""), cwd)
        if not expanded:
            continue
        for word in _expand_braces(expanded):
            path = Path(_expanduser(word))
            spellings = [path] if path.is_absolute() else [Path(b) / path for b in bases]
            for spelled in spellings:
                normal = os.path.normpath(spelled)
                if any(ch in normal for ch in _GLOB_CHARS):
                    if _glob_names(normal, [*dirs, *files], dotfiles=dotfiles):
                        return True
                    continue
                if _is_managed(_resolve(normal), dirs, files):
                    return True
    return False


def _only_reads(word: str | None, args: list[str]) -> bool:
    if word is None:
        return True
    if word not in _READERS:
        return False
    if word == "find":
        return not any(a in _FIND_WRITES for a in args)
    if word == "genus":
        return not (args[:1] == ["plugin"] and any(a in _GENUS_PLUGIN_WRITES for a in args[1:]))
    return True


#: How deep ``sh -c '…'`` scripts are opened. Past it the command is refused.
_MAX_NESTING = 4


def exec_writes_managed(
    command: str, *, cwd: str | None = None, _depth: int = 0, _dotfiles: bool = False
) -> str | None:
    """The refusal for a shell command that may write a managed path, else None.

    A command is refused when any word in it names the plugin directory (or
    something under it) or a lockfile, through a relative path, a ``cd``, a
    variable, a brace or a glob, AND any part of it writes: an output
    redirect, or a command that is not a known reader.
    """
    dirs, files = _managed()
    if not dirs and not files:
        return None
    from robothor.engine.secret_paths import (
        _changed_directories,
        _command_word,
        _segments,
    )

    shell_cwd = cwd or str(Path.cwd())
    segments = _segments(command)
    # Carried into a wrapped script too: `bash -O dotglob -c 'rm -rf *'` sets it
    # outside the word that globs.
    dotfiles = _dotfiles or _may_glob_dotfiles(command, segments)
    bases = [shell_cwd]
    for target in _changed_directories(segments):
        expanded = Path(_expanduser(_expand_variables(target, shell_cwd)))
        bases.extend([os.path.normpath(Path(base) / expanded) for base in bases])

    if any(_runs_a_plugin_write(seg) for seg in segments):
        return REFUSAL
    # A word holding whitespace may be a whole script (`sh -c '…'`, `bash -lc
    # "…"`), which shlex hands over as one token: judge it as a command too.
    for tok in (t for seg in segments for t in seg if any(ch.isspace() for ch in t)):
        if _depth >= _MAX_NESTING:
            return REFUSAL
        if exec_writes_managed(tok, cwd=shell_cwd, _depth=_depth + 1, _dotfiles=dotfiles):
            return REFUSAL
    named = any(
        _names_managed(tok, bases, dirs, files, shell_cwd, dotfiles=dotfiles)
        for seg in segments
        for tok in seg
    )
    if not named:
        return None
    # A redirect's target is split off as a segment of its own, so it reads as
    # a command word no reader has: `> file` counts as a write by itself. The
    # sinks that cannot hold a file (`2>/dev/null`, `2>&1`) are not one.
    writes = not all(_only_reads(*_command_word(seg)) for seg in segments if not _is_sink(seg))
    return REFUSAL if writes else None


#: The platform CLI's names, and the module it runs as with ``python -m``.
_CLI_NAMES = frozenset({"genus", "genusos", "robothor", "robothor.cli"})


def _runs_a_plugin_write(segment: list[str]) -> bool:
    """``genus plugin install|remove|sync|enable|disable``, however spelled.

    The CLI finds the plugin directory and the lockfile from settings, which
    reach the command's environment, so it names no path for the rule above
    to see.
    """
    names = [tok.rsplit("/", 1)[-1] for tok in segment]
    for i, name in enumerate(names):
        if name in _CLI_NAMES and names[i + 1 : i + 2] == ["plugin"]:
            return any(verb in _GENUS_PLUGIN_WRITES for verb in names[i + 2 : i + 3])
    return False


def _is_sink(segment: list[str]) -> bool:
    return len(segment) == 1 and (segment[0] in _SINKS or segment[0].isdigit())


_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})
