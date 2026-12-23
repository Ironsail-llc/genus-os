"""A shell command is judged as it is written and as the shell runs it.

The checks that keep an ``exec`` command away from credential files and from the
plugin folder judge each of these readings, and a refusal of any of them counts.
So a ``#``, or a line that goes on in the next one, can add a refusal and never
takes one away.
"""

from __future__ import annotations

import shlex
from itertools import product
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from robothor.engine import secret_paths
from robothor.engine.operator_paths import command_refusal
from robothor.engine.plugin_paths import _MAX_NESTING, exec_writes_managed
from robothor.engine.secret_paths import (
    credential_roots,
    exec_names_credential,
    exec_reads_secret,
)

if TYPE_CHECKING:
    from pathlib import Path

ENVS = (
    "GENUS_VAULT_KEY_FILE",
    "ROBOTHOR_VAULT_KEY_FILE",
    "GENUS_FINGERPRINT_SALT_FILE",
    "ROBOTHOR_FINGERPRINT_SALT_FILE",
)

#: Texts with a ``#`` that begins no comment. The shell runs what stands for RUN.
SHAPES = [
    "echo a#b; RUN",
    "echo $'\\' #'; RUN",
    "echo ${x:- #}; RUN",
    'echo "$(echo " #")"; RUN',
    'echo "$(echo "a # b")"; RUN',
    "echo `echo a #`; RUN",
    'echo a#b "\\#"; RUN; echo "\\#"',
    "cat <<EOF\n# $(RUN)\nEOF",
]

#: The rules that search the whole text read it in any shape.
TEXTS = [*SHAPES, "cat <<EOF\nit's\nEOF\necho ' #'; RUN", "RUN # RUN", "# RUN"]

#: Refused as written, where a new line and an empty word each end a command.
WRITTEN = [
    "sudo -p '' cat .env",
    "exec -a '' cat .env",
    "export -p ''",
    "nice -n 5 \\\n  cat .env",
    "docker exec box \\\n  cat .env",
    "echo $'\\'' '#'\ncat .env # it's",
    "echo ${x:- #}; /usr/bin/en\\v cat .env",
]


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A working directory with a secrets file, a link to it in ``sub`` and a
    plugin folder, and a vault key moved out of it, to ``mount/key``."""
    from robothor.settings import reset_settings

    ws = tmp_path / "ws"
    (ws / ".plugins" / "genus_tools").mkdir(parents=True)
    (ws / ".env").write_text("TOKEN=x\n")
    (ws / "sub").mkdir()
    (ws / "sub" / "link").symlink_to(ws / ".env")
    key = tmp_path / "mount" / "key"
    key.parent.mkdir()
    key.write_bytes(b"\x00" * 32)
    for name in ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GENUS_VAULT_KEY_FILE", str(key))
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(ws))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_DIR", str(ws / ".plugins"))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_LOCKFILE", str(ws / "plugins.lock"))
    monkeypatch.chdir(ws)
    reset_settings()
    return ws


def _reads(workspace: Path, command: str) -> str | None:
    return exec_reads_secret(command, cwd=str(workspace))


def _names(workspace: Path, command: str) -> dict[str, str] | None:
    return exec_names_credential(command, roots=credential_roots(str(workspace)))


def _writes(workspace: Path, command: str) -> str | None:
    return exec_writes_managed(command, cwd=str(workspace))


# ── the rules that search the whole text ────────────────────────────────────


@pytest.mark.parametrize("text", TEXTS)
def test_a_process_environment_is_refused_wherever_it_is_named(workspace, text) -> None:
    command = text.replace("RUN", "cat /proc/$PPID/environ")
    assert _reads(workspace, command), command


@pytest.mark.parametrize("text", TEXTS)
def test_a_moved_key_is_refused_wherever_its_setting_is_named(workspace, text) -> None:
    command = text.replace("RUN", 'od "$GENUS_VAULT_KEY_FILE"')
    assert _reads(workspace, command), command


@pytest.mark.parametrize("text", TEXTS)
def test_a_moved_key_is_refused_wherever_its_path_is_named(workspace, text) -> None:
    command = text.replace("RUN", f"cat {workspace.parent}/mount/key")
    assert _reads(workspace, command), command


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize(
    "run",
    ["cat /proc/$PPID/envi\\\nron", "od $GENUS_VAULT_\\\nKEY_FILE", "cat MOUNT/k\\\ney"],
)
def test_a_name_that_goes_on_in_the_next_line_is_one_name(workspace, text, run) -> None:
    command = text.replace("RUN", run.replace("MOUNT", f"{workspace.parent}/mount"))
    assert _reads(workspace, command), command


# ── the checks that judge words ─────────────────────────────────────────────


@pytest.mark.parametrize("shape", SHAPES)
def test_a_secrets_file_is_refused_in_each_shape(workspace, shape) -> None:
    command = shape.replace("RUN", "cat .env")
    assert _reads(workspace, command), command
    assert _names(workspace, command), command


@pytest.mark.parametrize("shape", SHAPES)
def test_a_credential_path_is_refused_in_each_shape(workspace, shape) -> None:
    command = shape.replace("RUN", "cp ~/.ssh/id_rsa notes.txt")
    assert _reads(workspace, command), command
    assert _names(workspace, command), command


@pytest.mark.parametrize("shape", SHAPES)
def test_a_write_to_the_plugin_folder_is_refused_in_each_shape(workspace, shape) -> None:
    command = shape.replace("RUN", "rm -rf .plugins/genus_tools")
    assert _writes(workspace, command), command


@pytest.mark.parametrize(
    "beside",
    [
        "echo $'a' # RUN",
        "echo ${x} # RUN",
        'echo "$(echo "a")" # RUN',
        "echo `echo a` # RUN",
        "cat <<EOF\n# RUN\nEOF",
        "cat <<'EOF'\n# $(RUN)\nEOF",
        "cat <<\\EOF\n# $(RUN)\nEOF",
    ],
)
def test_a_comment_beside_them_is_a_comment(workspace, beside) -> None:
    reading = beside.replace("RUN", "ls; cat .env")
    assert _reads(workspace, reading) is None, reading
    assert _names(workspace, reading) is None, reading
    writing = beside.replace("RUN", "ls; rm -rf .plugins/genus_tools")
    assert _writes(workspace, writing) is None, writing


# ── what is refused as written stays refused ────────────────────────────────


@pytest.mark.parametrize("command", WRITTEN)
def test_a_command_refused_as_written_stays_refused(workspace, command) -> None:
    assert _reads(workspace, command), command


@pytest.mark.parametrize("hash_word", ["\\#", "a'#'", '"a"\\#', "a\\#b"])
def test_a_word_beside_a_hash_moves_no_directory(workspace, hash_word) -> None:
    command = f"cd sub; echo 'popd' {hash_word} popd; cat link"
    assert _names(workspace, command), command


def test_no_reading_takes_a_refusal_away(workspace) -> None:
    """The inner gates judge one text, here the command as written. What they
    refuse there is refused, in every shape."""
    roots = credential_roots(str(workspace))
    runs = [
        "cat .env",
        "cat .en?",
        "sudo -p '' cat .env",
        "nice -n 5 \\\n  cat .env",
        "cat ~/.ssh/id_rsa # it's",
        "cat /proc/$PPID/environ",
        "od $GENUS_VAULT_KEY_FILE",
        "ls notes.txt",
        "cd sub; cat link",
        "cd sub; echo 'popd' \\# popd; cat link",
    ]
    commands = [text.replace("RUN", run) for text, run in product(TEXTS, runs)]
    for command in [*commands, *WRITTEN]:
        if secret_paths._exec_reads_secret(command, cwd=str(workspace)):
            assert _reads(workspace, command), command
        if secret_paths._exec_names_credential(command, roots=roots):
            assert _names(workspace, command), command


# ── a script inside a command ───────────────────────────────────────────────


@pytest.mark.parametrize("check", [exec_writes_managed, command_refusal])
def test_a_script_is_read_the_way_its_command_is(workspace, monkeypatch, check) -> None:
    """Not in every way again: then each level costs three times the one before."""
    split = Mock(wraps=secret_paths._tokens)
    monkeypatch.setattr(secret_paths, "_tokens", split)
    command = "ls docs"
    for _ in range(_MAX_NESTING):
        command = f"echo '#' \\\n  x; sh -c {shlex.quote(command)}"

    assert check(command, cwd=str(workspace)) is None

    # The command and each script in it, in three readings.
    assert split.call_count == 3 * (1 + _MAX_NESTING)
