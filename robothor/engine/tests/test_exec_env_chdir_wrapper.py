"""``env -C``/``--chdir`` moves a command only where ``env`` wraps it.

The printing gate looks a bare key-file word up in the directory its command
runs in, and ``env -C dir cmd`` runs ``cmd`` in ``dir``. The directory used to
be taken from an ``env -C`` anywhere in the segment, so an ``env`` that is only
an argument of the real command moved the lookup somewhere the file is not,
and a secret in the workspace was read. The options were also read loosely: an
``-u``/``-a`` value, a repeated ``-C``, a nested ``env``, a short-option
cluster or an abbreviated long option could each make the gate look in the
wrong directory, or at the wrong command word.

Now the directory comes only from the ``env`` wrappers the command word is
reached through, with their options read the way ``env`` reads them.

A wrapper is recognised by the last component of its word, so one spelled with
a path (absolute, relative, quoted or escaped) is walked through like the bare
name. ``env -S`` runs a command spelled inside one string, which the gates do
not read, so it is refused outright.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from robothor.engine.secret_paths import (
    credential_roots,
    exec_names_credential,
    exec_reads_secret,
)

if TYPE_CHECKING:
    from pathlib import Path

FAKE = "not-a-real-key"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / "ws").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def _write(path: Path, text: str = FAKE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")
    return path


@pytest.fixture
def project(home: Path) -> Path:
    """A workspace outside the home directory, where a key file is not on the
    credential_path list by its location, so the printing gate alone decides."""
    p = home.parent / "project"
    p.mkdir()
    return p


def _refused_in(ws: Path, command: str) -> None:
    """Either gate refuses, the way `_exec` combines them."""
    printing = exec_reads_secret(command, cwd=str(ws))
    named = exec_names_credential(command, roots=credential_roots(str(ws)))
    assert printing is not None or named is not None, command


def _allowed_in(ws: Path, command: str) -> None:
    assert exec_reads_secret(command, cwd=str(ws)) is None, command
    assert exec_names_credential(command, roots=credential_roots(str(ws))) is None, command


def _refused(home: Path, command: str) -> None:
    _refused_in(home / "ws", command)


def _allowed(home: Path, command: str) -> None:
    _allowed_in(home / "ws", command)


# ── an env that is only an argument does not move the command ────────────────


@pytest.mark.parametrize(
    "command",
    [
        "cat server.key env -C {elsewhere}",
        "cat server.key env --chdir={elsewhere}",
        "cat server.key env --chdir {elsewhere}",
        "cat server.key env -C{elsewhere}",
        "cat env -C {elsewhere} server.key",
        "cat server.key -- env -C {elsewhere}",
        "head server.key env -C {elsewhere}",
        "echo hi | cat server.key env -C {elsewhere}",
        "cat server.key env -C {elsewhere} | head",
    ],
)
def test_an_env_argument_does_not_move_a_workspace_key_read(home: Path, command: str) -> None:
    _write(home / "ws" / "server.key")
    _refused(home, command.format(elsewhere=home.parent / "elsewhere"))


# ── env's own options are read the way env reads them ─────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -u -C cat server.key",
        "env --unset -C cat server.key",
        "env --un -C cat server.key",
        "env -C {elsewhere} -C . cat server.key",
        "env -C {elsewhere} env -C {ws} cat server.key",
        "env --ch . cat server.key",
        "env --un X cat server.key",
        "env -a x cat server.key",
        "env -iu X cat server.key",
    ],
)
def test_env_options_do_not_hide_a_workspace_key_read(home: Path, command: str) -> None:
    _write(home / "ws" / "server.key")
    _refused(home, command.format(elsewhere=home.parent / "elsewhere", ws=home / "ws"))


# ── a real env wrapper still moves the command ───────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "timeout 5 env -C ~ cat server.key",
        "sudo env --chdir ~ cat server.key",
        "env -iC ~ cat server.key",
        "env --ch ~ cat server.key",
        "env -C {elsewhere} env -C ~ cat server.key",
        "env -C .. cat server.key",
    ],
)
def test_a_wrapping_env_moves_the_lookup_to_its_directory(home: Path, command: str) -> None:
    _write(home / "server.key")
    _refused(home, command.format(elsewhere=home.parent / "elsewhere"))


@pytest.mark.parametrize(
    "command",
    [
        "env -C {elsewhere} cat server.key",
        "env -i --chdir={elsewhere} cat server.key",
        "cat notes.txt env -C {elsewhere}",
    ],
)
def test_a_key_word_absent_where_env_runs_the_command_is_allowed(home: Path, command: str) -> None:
    _write(home / "ws" / "notes.txt", "plain notes")
    _allowed(home, command.format(elsewhere=home.parent / "elsewhere"))


def test_an_env_option_it_cannot_read_leaves_the_directory_unknown(home: Path) -> None:
    _refused(home, "env --frobnicate cat server.key")


# ── a wrapper spelled with a path is still a wrapper ──────────────────────────

#: Every wrapper the gates walk through, with the words it needs before the command.
_WRAPPER_PREFIXES = {
    "env": "env",
    "sudo": "sudo",
    "nice": "nice",
    "nohup": "nohup",
    "time": "time",
    "timeout": "timeout 5",
    "command": "command",
    "exec": "exec",
    "busybox": "busybox",
}

#: Ways to spell a wrapper's word with a path, each turning ``W`` into a word.
_PATH_SPELLINGS = {
    "absolute": "/usr/bin/{w}",
    "relative": "bin/{w}",
    "dot-slash": "./{w}",
    "dot-dot": "/usr/../usr/bin/{w}",
    "quoted": '"/usr/bin/{w}"',
    "escaped": "/usr/bin/\\{w}",
}


def _path_spelled(wrapper: str, spelling: str) -> str:
    head, _, rest = _WRAPPER_PREFIXES[wrapper].partition(" ")
    word = _PATH_SPELLINGS[spelling].format(w=head)
    return f"{word} {rest}".rstrip()


@pytest.mark.parametrize("spelling", sorted(_PATH_SPELLINGS))
@pytest.mark.parametrize("wrapper", sorted(_WRAPPER_PREFIXES))
def test_a_path_spelled_wrapper_still_checks_the_command_it_wraps(
    project: Path, wrapper: str, spelling: str
) -> None:
    _write(project / "server.key")
    _refused_in(project, f"{_path_spelled(wrapper, spelling)} cat server.key")


@pytest.mark.parametrize("spelling", sorted(_PATH_SPELLINGS))
def test_a_path_spelled_env_moves_the_lookup_with_dash_c(
    home: Path, project: Path, spelling: str
) -> None:
    _write(home / "server.key")
    _refused_in(project, f"{_path_spelled('env', spelling)} -C ~ cat server.key")


def test_a_path_spelled_env_argument_does_not_move_a_workspace_key_read(
    home: Path, project: Path
) -> None:
    _write(project / "server.key")
    elsewhere = home.parent / "elsewhere"
    _refused_in(project, f"cat server.key /usr/bin/env -C {elsewhere}")
    _refused_in(project, f"cat server.key ./env --chdir={elsewhere}")


@pytest.mark.parametrize(
    "command",
    [
        "/usr/local/bin/mytool server.key",
        "./sudoers-report notes.txt",
        "bin/envoy notes.txt",
    ],
)
def test_a_path_spelled_word_that_is_not_a_wrapper_is_judged_as_before(
    project: Path, command: str
) -> None:
    _write(project / "server.key")
    _write(project / "notes.txt", "plain notes")
    _allowed_in(project, command)


def test_a_path_spelled_printer_is_still_refused(project: Path) -> None:
    _write(project / "server.key")
    _refused_in(project, "/bin/cat server.key")


# ── env -S is refused on purpose ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -S 'echo hi'",
        "env -S'echo hi'",
        "env --split-string='echo hi'",
        "env --split 'echo hi'",
        "env -iS 'echo hi'",
        "/usr/bin/env -S 'cat server.key'",
        "sudo env -S 'cat server.key'",
    ],
)
def test_env_split_string_is_refused_because_its_command_is_not_read(
    project: Path, command: str
) -> None:
    _write(project / "server.key")
    reason = exec_reads_secret(command, cwd=str(project))
    assert reason is not None, command
    assert "env -S" in reason, reason
