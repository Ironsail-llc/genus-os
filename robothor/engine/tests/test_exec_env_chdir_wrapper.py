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


def _refused(home: Path, command: str) -> None:
    """Either gate refuses, the way `_exec` combines them."""
    ws = str(home / "ws")
    printing = exec_reads_secret(command, cwd=ws)
    named = exec_names_credential(command, roots=credential_roots(ws))
    assert printing is not None or named is not None, command


def _allowed(home: Path, command: str) -> None:
    ws = str(home / "ws")
    assert exec_reads_secret(command, cwd=ws) is None, command
    assert exec_names_credential(command, roots=credential_roots(ws)) is None, command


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
def test_a_key_word_absent_where_env_runs_the_command_is_allowed(
    home: Path, command: str
) -> None:
    _write(home / "ws" / "notes.txt", "plain notes")
    _allowed(home, command.format(elsewhere=home.parent / "elsewhere"))


def test_an_env_option_it_cannot_read_leaves_the_directory_unknown(home: Path) -> None:
    _refused(home, "env --frobnicate cat server.key")
