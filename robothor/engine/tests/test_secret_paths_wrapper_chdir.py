"""Two refusal-only rules on top of the exec guard.

* A known wrapper spelled with a path (``/usr/bin/env``, ``./sudo``) is also
  judged as if it were spelled bare, so the command it wraps is checked.
* ``env -S``/``--split-string`` (it builds the command line from one string)
  is refused in any spelling, and so is an ``env -C``/``--chdir`` the guard
  does not follow: one inside an option cluster (``-iC``), an abbreviated
  ``--ch``, more than one, or one behind ``-u NAME``. A single plain
  ``-C DIR`` is still followed into ``DIR``, as before.

Both only ever add a refusal. Whatever the guard refused before is still
refused, which the property test checks against the unchanged inner gates.
"""

from __future__ import annotations

import random
import time
from typing import TYPE_CHECKING

import pytest

from robothor.engine import secret_paths
from robothor.engine.secret_paths import (
    credential_roots,
    exec_names_credential,
    exec_reads_secret,
)

if TYPE_CHECKING:
    from pathlib import Path

FAKE = "not-a-real-key"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace outside the home directory with a key file in ``sub`` and a
    harmless-looking link there onto a credentials file in the home directory."""
    for name in (
        "GENUS_VAULT_KEY_FILE",
        "ROBOTHOR_VAULT_KEY_FILE",
        "GENUS_FINGERPRINT_SALT_FILE",
        "ROBOTHOR_FINGERPRINT_SALT_FILE",
        "CDPATH",
    ):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text(FAKE + "\n")
    monkeypatch.setenv("HOME", str(home))
    ws = tmp_path / "project"
    (ws / "sub").mkdir(parents=True)
    (ws / "sub" / "only.key").write_text(FAKE + "\n")
    (ws / "sub" / "link.txt").symlink_to(home / ".aws" / "credentials")
    (ws / "notes.txt").write_text("notes\n")
    (ws / "script.py").write_text("print(1)\n")
    monkeypatch.chdir(ws)
    return ws


def _refused(ws: Path, command: str) -> bool:
    """Either gate refuses, the way the exec tool combines them."""
    printing = exec_reads_secret(command, cwd=str(ws))
    named = exec_names_credential(command, roots=credential_roots(str(ws)))
    return printing is not None or named is not None


# ── a wrapper spelled with a path is still a wrapper ─────────────────────────


@pytest.mark.parametrize(
    "wrapper",
    [
        "/usr/bin/env",
        "/bin/env",
        "./env",
        "bin/env",
        '"/usr/bin/env"',
        "'/usr/bin/env'",
        "/usr/bin/env FOO=1",
        "/usr/bin/sudo",
        "./sudo",
        "/usr/bin/nice",
        "/usr/bin/nohup",
        "/usr/bin/time",
        "/usr/bin/timeout 5",
        "/usr/bin/sudo /usr/bin/env",
        "sudo /usr/bin/env",
        "/usr/bin/env sudo",
    ],
)
def test_a_path_spelled_wrapper_does_not_hide_the_reader(project: Path, wrapper: str) -> None:
    assert exec_reads_secret("cat sub/only.key", cwd=str(project)) is not None
    assert exec_reads_secret(f"{wrapper} cat sub/only.key", cwd=str(project)) is not None


def test_a_path_spelled_wrapper_does_not_hide_a_pipeline_reader(project: Path) -> None:
    roots = credential_roots(str(project))
    assert exec_names_credential("ls ~/.ssh | env xargs cat", roots=roots) is not None
    assert exec_names_credential("ls ~/.ssh | /usr/bin/env xargs cat", roots=roots) is not None


# ── env -C / --chdir and env -S / --split-string ─────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -C sub cat only.key",
        "env -Csub cat only.key",
        "env --chdir sub cat only.key",
        "env --chdir=sub cat only.key",
        "env -iC sub cat only.key",
        "env -iCsub cat only.key",
        "env -i -C sub cat only.key",
        "env -vi0C sub cat only.key",
        "env --ch sub cat only.key",
        "env --chd=sub cat only.key",
        "env -u FOO -C sub cat only.key",
        "env -iu FOO -C sub cat only.key",
        "env --unset=FOO --chdir=sub cat only.key",
        "env FOO=1 -C sub cat link.txt",
        "env -iC sub cat link.txt",
        "/usr/bin/env -C sub cat only.key",
        "/usr/bin/env -iC sub cat link.txt",
        "sudo env --chdir sub cat link.txt",
        "timeout 5 env -C sub cat only.key",
        "env -i env -C sub cat only.key",
        "env -C . env -C sub cat only.key",
        "env -C sub -C . cat only.key",
        "env -a x -C sub cat only.key",
        "env -S 'cat sub/only.key'",
        "env -S'cat sub/only.key'",
        "env -vS 'cat sub/only.key'",
        "env --split-string 'cat sub/only.key'",
        "env --split-string='cat sub/only.key'",
        "env --sp='cat sub/only.key'",
        "/usr/bin/env -S 'cat sub/only.key'",
        "sudo env -S 'cat sub/link.txt'",
        "cd sub; env -S 'cat only.key'",
    ],
)
def test_env_that_moves_or_respells_its_command_is_refused(project: Path, command: str) -> None:
    assert _refused(project, command), command


# ── ordinary commands stay allowed ───────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env FOO=1 ls",
        "env -u FOO ls",
        "env -uCOLOR ls",
        "env -i PATH=/usr/bin ls",
        "/usr/bin/env python3 script.py",
        "/usr/bin/env FOO=1 ls",
        "sudo ls",
        "/usr/bin/sudo ls",
        "/usr/bin/time cat notes.txt",
        "./env cat notes.txt",
        "grep env -C 3 notes.txt",
        "grep -C 3 env notes.txt",
        "git -C sub status",
        "make -C sub",
        "env -C sub cat notes.txt",
        "/usr/bin/env --chdir=sub cat notes.txt",
        "env -i -C sub ls",
        "cat notes.txt",
        "ls /usr/bin/env",
    ],
)
def test_ordinary_commands_stay_allowed(project: Path, command: str) -> None:
    assert not _refused(project, command), command


# ── nothing the inner gates refuse is allowed ────────────────────────────────

_PREFIXES = ["", "sudo ", "/usr/bin/sudo ", "timeout 5 ", "./timeout 5 ", "nice ", "FOO=1 ", "{ "]
_ENVS = [
    "",
    "env ",
    "/usr/bin/env ",
    "env -i ",
    "env -u X ",
    "env -C sub ",
    "env -iC sub ",
    "env --chdir=sub ",
    "./env -C . ",
    "env -S ",
]
_VERBS = ["cat", "head -n 1", "grep x", "ls", "stat", "xargs cat", "jq -r", "cp", "curl -T"]
_OPERANDS = [
    "only.key",
    "sub/only.key",
    ".env",
    "notes.txt",
    "link.txt",
    "sub/link.txt",
    "~/.ssh/id_rsa",
    "*.key",
    "sub/*",
    "'.key'",
    "/usr/bin/env",
]
_SUFFIXES = ["", " | xargs cat", "; cat notes.txt", " && cd sub && cat only.key", " out.txt"]


def _generated(count: int) -> list[str]:
    rng = random.Random(1090)
    return [
        rng.choice(_PREFIXES)
        + rng.choice(_ENVS)
        + rng.choice(_PREFIXES)
        + rng.choice(_VERBS)
        + " "
        + rng.choice(_OPERANDS)
        + rng.choice(_SUFFIXES)
        for _ in range(count)
    ]


def test_every_command_the_inner_gates_refuse_is_still_refused(project: Path) -> None:
    roots = credential_roots(str(project))
    inner_reads = secret_paths._exec_reads_secret
    inner_names = secret_paths._exec_names_credential
    for command in _generated(3000):
        if inner_reads(command, cwd=str(project)) is not None:
            assert exec_reads_secret(command, cwd=str(project)) is not None, command
        if inner_names(command, roots=roots) is not None:
            assert exec_names_credential(command, roots=roots) is not None, command


# ── linear in the command's length ───────────────────────────────────────────


def _long(unit: str, prefix: str = "", suffix: str = "", size: int = 200_000) -> str:
    return prefix + unit * (size // len(unit)) + suffix


_ADVERSARIAL = {
    "assignments ending in env": _long("a=/env ", prefix="xargs "),
    "many env -C": _long("-C d1 ", prefix="env ", suffix="cat notes.txt"),
    "many env -C words": _long("env -C d1 ", suffix="cat notes.txt"),
    "many path wrappers": _long("/usr/bin/sudo /bin/env ", suffix="cat notes.txt"),
    "quoted path wrappers": _long("\"/usr/bin/env\" '-i' ", suffix="cat notes.txt"),
}


def _timed(gate, command: str) -> float:
    started = time.perf_counter()
    gate(command)
    return time.perf_counter() - started


@pytest.mark.parametrize("shape", sorted(_ADVERSARIAL))
def test_the_printing_gate_stays_linear(project: Path, shape: str) -> None:
    command = _ADVERSARIAL[shape]
    outer = _timed(lambda c: exec_reads_secret(c, cwd=str(project)), command)
    inner = _timed(lambda c: secret_paths._exec_reads_secret(c, cwd=str(project)), command)
    assert outer < 2.0, (shape, outer)
    assert outer <= 3 * inner + 0.05, (shape, outer, inner)


@pytest.mark.parametrize("shape", ["many path wrappers", "assignments ending in env"])
def test_the_naming_gate_stays_within_a_small_multiple(project: Path, shape: str) -> None:
    command = _ADVERSARIAL[shape]
    roots = credential_roots(str(project))
    outer = _timed(lambda c: exec_names_credential(c, roots=roots), command)
    inner = _timed(lambda c: secret_paths._exec_names_credential(c, roots=roots), command)
    assert outer <= 3 * inner + 0.05, (shape, outer, inner)
