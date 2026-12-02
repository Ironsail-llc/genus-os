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
from typing import TYPE_CHECKING, Any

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
    (ws / "sub" / "sublink.txt").symlink_to(home / ".aws" / "credentials")
    (ws / "notes.txt").write_text("notes\n")
    (ws / "server.key").write_text(FAKE + "\n")
    (ws / "link.txt").symlink_to(home / ".aws" / "credentials")
    (ws / "emptydir").mkdir()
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


# ── an env -C the command does not run through still moves the lookup ──────


@pytest.mark.parametrize(
    "command",
    [
        "cat env -C emptydir server.key",
        "cat server.key env --chdir=emptydir",
        "head -n 1 env -Cemptydir server.key",
        "env -u -Cemptydir cat server.key",
        "env -u -Cemptydir cat link.txt",
    ],
)
def test_an_env_chdir_the_command_does_not_run_through_is_refused(
    project: Path, command: str
) -> None:
    assert _refused(project, command), command


def test_a_search_for_the_word_env_before_its_context_option_is_refused(project: Path) -> None:
    reason = exec_reads_secret("grep env -C 3 notes.txt", cwd=str(project))
    assert reason is not None
    assert "grep -C 3 env" in reason, reason


@pytest.mark.parametrize("command", ["grep -C 3 env notes.txt", "grep -rn env -- notes.txt"])
def test_a_search_for_the_word_env_with_the_option_first_is_allowed(
    project: Path, command: str
) -> None:
    assert not _refused(project, command), command


# ── an env option's value is not the command ─────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -a x cat server.key",
        "env --argv0 x cat server.key",
        "env -ia x cat server.key",
        "/usr/bin/env -a x cat server.key",
        "sudo env -a x cat sub/only.key",
        "env -iu FOO cat server.key",
        "env --un FOO cat server.key",
    ],
)
def test_the_command_after_an_env_option_value_is_judged(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize(
    "command", ["env -u FOO ls", "env -uFOO ls", "env --unset=FOO ls", "env -i ls"]
)
def test_an_env_option_value_with_a_harmless_command_is_allowed(
    project: Path, command: str
) -> None:
    assert not _refused(project, command), command


# ── env spelled with quotes or a backslash is still env ──────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "cat e''nv -C emptydir server.key",
        "cat e\\nv -C emptydir server.key",
        'cat "e"nv -C emptydir server.key',
        "cat 'en'v --chdir=emptydir server.key",
        'cat en""v -Cemptydir link.txt',
        "e''nv -u -Cemptydir cat server.key",
        "e\\nv -u -Cemptydir cat server.key",
        '"e"nv -iCsub cat only.key',
        "e''nv -iCsub cat sublink.txt",
        "e\\nv -C emptydir -C . cat server.key",
        "e\\nv -u FOO -C sub cat only.key",
    ],
)
def test_a_quoted_or_escaped_env_is_judged_like_env(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize(
    "command",
    [
        "env -S 'cat server.key'",
        "env -S'cat server.key'",
        "env --split-string='cat server.key'",
        "env --sp 'cat server.key'",
        "e''nv -S 'cat server.key'",
        "e\\nv -S 'cat server.key'",
        "\"e\"nv --split-string='cat server.key'",
        "'env' -S 'cat server.key'",
        "env '-S' 'cat server.key'",
        "en\"\"v -vS'cat server.key'",
    ],
)
def test_env_split_string_is_refused_for_what_it_is(project: Path, command: str) -> None:
    reason = exec_reads_secret(command, cwd=str(project))
    assert reason is not None, command
    assert "--split-string" in reason, reason


# ── an env option after another option's value is still read ────────────────


@pytest.mark.parametrize(
    "command", ["env -u FOO -P /bin cat server.key", "env -u FOO -a x cat server.key"]
)
def test_an_option_after_a_value_is_still_an_env_option(project: Path, command: str) -> None:
    assert _refused(project, command), command


def test_an_option_after_a_value_with_a_harmless_command_is_allowed(project: Path) -> None:
    assert not _refused(project, "env -u FOO -i ls")
    # `-a` is an option the guard does not read, whatever command follows.
    assert _refused(project, "env -u FOO -a x ls")


# ── the rewritten reading never raises where the written one does not ────────


def test_a_rewrite_the_inner_gate_cannot_read_is_a_refusal(project: Path) -> None:
    command = "~'''/usr/bin/env)--\x00>"
    roots = credential_roots(str(project))
    secret_paths._exec_names_credential(command, roots=roots)  # the written text reads
    assert exec_names_credential(command, roots=roots) is not None
    assert exec_reads_secret(command, cwd=str(project)) is not None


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


# ── a comment is a comment around a path-spelled wrapper ─────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "# Let's look at the key\n/usr/bin/env cat sub/only.key\n# That's all",
        "ls  # don't care\n/usr/bin/sudo cat sub/only.key\necho ok  # that's it",
        "/usr/bin/env cat sub/only.key  # it's here",
    ],
)
def test_apostrophes_in_comments_do_not_hide_a_wrapped_reader(project: Path, command: str) -> None:
    assert _refused(project, command), command


# ── env launched by xargs or find -exec ─────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "xargs env -S 'cat server.key'",
        "xargs -0 /usr/bin/env -S 'cat server.key'",
        "find . -exec env -S 'cat server.key' ;",
        "find . -name x -exec env --split-string='cat server.key' {} +",
        "find . -ok env -S 'cat server.key' ;",
    ],
)
def test_env_split_string_behind_a_launcher_is_refused(project: Path, command: str) -> None:
    reason = exec_reads_secret(command, cwd=str(project))
    assert reason is not None, command
    assert "--split-string" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "xargs env -iC sub cat only.key",
        "xargs env --ch sub cat only.key",
        "find . -exec env -iC sub cat only.key ;",
        "find . -execdir env --chd=sub cat only.key ;",
        "xargs env -u FOO -C sub cat only.key",
    ],
)
def test_env_chdir_behind_a_launcher_is_refused(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize("command", ["xargs env FOO=1 ls", "find . -exec env -i ls ;"])
def test_a_plain_env_behind_a_launcher_is_allowed(project: Path, command: str) -> None:
    assert not _refused(project, command), command


# ── the directory comes from the option the command runs with ────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -u -C/sub -C sub cat only.key",
        "env --unset -C/sub --chdir=sub cat only.key",
        "env -u -C/sub -C sub cat sublink.txt",
        "env -u --chdir=/sub -C sub cat only.key",
    ],
)
def test_a_chdir_that_is_another_options_value_does_not_decide_the_directory(
    project: Path, command: str
) -> None:
    assert _refused(project, command), command


# ── a wrapper path may hold an equals sign ───────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "/tmp/a=b/env cat sub/only.key",
        "/opt/x=y/sudo cat sub/only.key",
        "'/tmp/a=b/env' cat sub/only.key",
        "/tmp/a=b/env -u FOO cat sub/only.key",
    ],
)
def test_a_wrapper_path_with_an_equals_sign_is_still_a_wrapper(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize("command", ["A=b/env ls", "PATH=/usr/bin/env ls", "a=/env cat notes.txt"])
def test_an_assignment_that_ends_in_a_wrapper_name_is_not_a_wrapper(
    project: Path, command: str
) -> None:
    assert not _refused(project, command), command


# ── a backslash-newline is not a command ─────────────────────────────────────

_CONTINUED = [
    "\\\n /usr/bin/env cat server.key",
    "true && \\\n /usr/bin/env cat server.key",
    "true;\\\n\t/usr/bin/nice cat server.key",
    "nice \\\n /usr/bin/env cat server.key",
    "FOO=1 \\\n /usr/bin/env cat server.key",
    "true && \\\n \\\n /usr/bin/env cat server.key",
    "\\\n /usr/bin/env FOO=1 printenv",
]


@pytest.mark.parametrize("command", _CONTINUED)
def test_a_wrapper_after_a_backslash_newline_is_still_a_wrapper(
    project: Path, command: str
) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize(
    "command", [*_CONTINUED, "/usr/bin/env cat sub/only.key", "ls | /usr/bin/env xargs cat"]
)
def test_the_wrapper_net_alone_refuses_a_path_spelled_wrapper(
    project: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """With the position-aware reading switched off, the reading that drops a
    wrapper's directory wherever it stands still refuses."""
    if command.startswith("ls"):
        command = "ls ~/.ssh | /usr/bin/env xargs cat"
    monkeypatch.setattr(secret_paths, "_respelled", lambda text: text)
    assert _refused(project, command), command


def test_an_eval_behind_a_path_spelled_env_is_still_refused(project: Path) -> None:
    assert _refused(project, "/usr/bin/env -i eval cat only.key")


@pytest.mark.parametrize(
    "command",
    [
        "ls -l /usr/bin/env",
        "cat /usr/bin/env",
        "echo '#!/usr/bin/env python3' > run.py",
        "file /usr/bin/sudo",
        "which /usr/bin/env",
        "head -n 1 /usr/bin/env notes.txt",
    ],
)
def test_naming_a_wrapper_binary_as_data_is_allowed(project: Path, command: str) -> None:
    assert not _refused(project, command), command


# ── the position-free reading: wrapper chains, continuations, comments ──────

_POSITION_FREE = [
    "/usr/bin/nice /usr/bin/env",
    "/usr/bin/env /usr/bin/env",
    "/usr/bin/time /usr/bin/env | grep -c HOME",
    "/usr/bin/nice /usr/bin/env \\\n -i cat server.key",
    "/usr/bin/nice /usr/bin/env \\\n -iCsub cat only.key",
    "/usr/bin/time /usr/bin/env \\\n -S 'cat server.key'",
    "/usr/bin/nice /usr/bin/env # it's here\n -i cat server.key",
    "# don't\n/usr/bin/env cat sub/only.key\n# isn't",
    "/tmp/a=b/env cat sub/only.key",
]


@pytest.mark.parametrize("command", _POSITION_FREE)
def test_the_position_free_reading_refuses(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize("command", _POSITION_FREE)
def test_the_position_free_reading_alone_refuses(
    project: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(secret_paths, "_respelled", lambda text: text)
    assert _refused(project, command), command


def test_the_position_free_reading_is_judged_whenever_its_text_differs(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its text is judged even when it lexes to the same words as the other
    readings: the inner gate also reads the raw text, quotes included."""
    command = "cat notes.txt # don't /usr/bin/env it's"
    respelled = secret_paths._respelled(command)
    unpathed = secret_paths._wrappers_unpathed(command)
    assert unpathed not in (command, respelled)
    assert secret_paths._tokens(unpathed) == secret_paths._tokens(respelled)
    printing: list[str] = []
    naming: list[str] = []
    inner_reads = secret_paths._exec_reads_secret
    inner_names = secret_paths._exec_names_credential

    def reads(text: str, **kwargs: Any) -> str | None:
        printing.append(text)
        return inner_reads(text, **kwargs)

    def names(text: str, **kwargs: Any) -> dict[str, str] | None:
        naming.append(text)
        return inner_names(text, **kwargs)

    monkeypatch.setattr(secret_paths, "_exec_reads_secret", reads)
    monkeypatch.setattr(secret_paths, "_exec_names_credential", names)
    exec_reads_secret(command, cwd=str(project))
    exec_names_credential(command, roots=credential_roots(str(project)))
    assert unpathed in printing
    assert unpathed in naming


# ── an env option the guard does not read is refused ────────────────────────

_COMMENTED = "# Let's check\n{}\n# That's all"


@pytest.mark.parametrize(
    "command",
    [
        _COMMENTED.format("env -a x cat server.key"),
        _COMMENTED.format("/usr/bin/env -a x cat server.key"),
        _COMMENTED.format("ls ~/.ssh | env -a x xargs cat"),
        _COMMENTED.format("env -iu FOO cat server.key"),
        "/tmp/a=b/env -a x cat sub/only.key",
        "/tmp/a=b/env -iu FOO cat sub/only.key",
        "env -a x ls",
        "env --argv0 x ls",
        "env -ax ls",
        "env -iu FOO ls",
        "env -P /bin cat server.key",
        "env --ign ls",
        "env -x ls",
        "stdbuf -oL env -P /bin -C sub cat only.key",
        "find . -exec nice -n 5 env -iCsub cat only.key ;",
        "xargs nice -n 5 env -S 'cat server.key'",
        "/usr/bin/env /a=b/timeout cat server.key",
        "/usr/bin/env /a=b/nice",
    ],
)
def test_an_env_option_the_guard_does_not_read_is_refused(project: Path, command: str) -> None:
    reason = exec_reads_secret(command, cwd=str(project))
    assert reason is not None, command


def test_the_refusal_names_the_env_option(project: Path) -> None:
    reason = exec_reads_secret("env -a x cat notes.txt", cwd=str(project))
    assert reason is not None
    assert "`-a`" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "env FOO=1 ls",
        "env -i ls",
        "env - ls",
        "env -iv ls",
        "env --ignore-environment ls",
        "env -u FOO ls",
        "env -uFOO ls",
        "env --unset FOO ls",
        "env --unset=FOO ls",
        "env -- ls",
        "env -C sub cat notes.txt",
        "/usr/bin/env python3 script.py",
        "/usr/bin/env -i FOO=1 ls",
    ],
)
def test_env_options_the_guard_reads_are_allowed(project: Path, command: str) -> None:
    assert not _refused(project, command), command


# ── a backslash inside a path-spelled wrapper's name ─────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "/tmp/a=b/e\\nv cat sub/only.key",
        "/tmp/a=b/\\env cat sub/only.key",
        "/opt/x=y/s\\udo cat sub/only.key",
        "/usr/bin/\\env cat server.key",
        "# don't\n/usr/bin/\\env cat sub/only.key\n# isn't",
        "ls ~/.ssh | /tmp/a=b/\\env xargs cat",
    ],
)
def test_a_backslash_in_a_wrapper_name_does_not_hide_it(project: Path, command: str) -> None:
    assert _refused(project, command), command


@pytest.mark.parametrize(
    "command",
    [
        "echo 'x/env\\' ; /tmp/a=b/env cat sub/only.key ; echo \\'",
        "echo 'x/env\\' '#'; /tmp/a=b/env cat sub/only.key",
        "/tmp/a=b/e\\nv cat notes.txt",
        'echo "a/b/e\\nv" && ls',
    ],
)
def test_a_path_spelled_wrapper_with_a_backslash_is_refused(project: Path, command: str) -> None:
    """The position-free reading does not know whether a backslash sits inside
    single quotes, so a wrapper word with a directory and a backslash is
    refused outright."""
    assert exec_reads_secret(command, cwd=str(project)) is not None, command
    assert secret_paths._backslashed_wrapper(command), command


def test_the_backslash_refusal_says_why(project: Path) -> None:
    reason = exec_reads_secret("/tmp/a=b/e\\nv cat notes.txt", cwd=str(project))
    assert reason is not None
    assert "backslash" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "echo '#!/usr/bin/env python3' > run.py",
        "ls -l /usr/bin/env",
        "grep -rn '\\benv\\b' src/",
        "sed -i 's|/usr/bin/env|/bin/env|' f",
        "echo 'a\\b' /usr/bin/env",
    ],
)
def test_a_backslash_elsewhere_is_not_refused_for_it(project: Path, command: str) -> None:
    assert not _refused(project, command), command


# ── a small multiple of the inner gate's time ────────────────────────────────
#
# Only ratios, measured back to back in the same test, best of five: a shared
# or slow runner slows both sides alike, so no limit is in seconds.


def _long(unit: str, prefix: str = "", suffix: str = "", size: int = 20_000) -> str:
    return prefix + unit * (size // len(unit)) + suffix


_ADVERSARIAL = {
    "assignments ending in env": _long("a=/env ", prefix="xargs "),
    "many env -C": _long("-C d1 ", prefix="env ", suffix="cat notes.txt"),
    "many env -C words": _long("env -C d1 ", suffix="cat notes.txt"),
    "many path wrappers": _long("/usr/bin/sudo /bin/env ", suffix="cat notes.txt"),
    "quoted path wrappers": _long("\"/usr/bin/env\" '-i' ", suffix="cat notes.txt"),
    "unbalanced quote after path wrappers": _long("/usr/bin/env cat notes.txt; ", suffix="'"),
}

#: The most the public gate may take, as a multiple of the inner gate.
_MULTIPLE = 10


def _ratio(outer, outer_text: str, inner, inner_text: str) -> tuple[float, float]:
    """Best-of-five times of *outer* on *outer_text* and *inner* on
    *inner_text*, each round measuring both back to back."""
    best_outer = best_inner = float("inf")
    for _ in range(5):
        started = time.perf_counter()
        outer(outer_text)
        best_outer = min(best_outer, time.perf_counter() - started)
        started = time.perf_counter()
        inner(inner_text)
        best_inner = min(best_inner, time.perf_counter() - started)
    return best_outer, best_inner


@pytest.mark.parametrize(
    ("path_unit", "bare_unit"),
    [
        ("/usr/bin/env ", "env "),
        ("/usr/bin/env -i ", "env -i "),
        ("/usr/bin/sudo /usr/bin/env -i ", "sudo env -i "),
    ],
)
def test_a_path_spelled_chain_costs_a_small_multiple_of_the_same_chain_bare(
    project: Path, path_unit: str, bare_unit: str
) -> None:
    """Rewriting a path-spelled wrapper only produces text anyone could type
    bare, so the gate on a path-spelled chain is bounded by the inner gate on
    the same chain written bare."""
    count = 20_000 // len(path_unit)
    outer, inner = _ratio(
        lambda c: exec_reads_secret(c, cwd=str(project)),
        path_unit * count + "cat notes.txt",
        lambda c: secret_paths._exec_reads_secret(c, cwd=str(project)),
        bare_unit * count + "cat notes.txt",
    )
    assert outer <= _MULTIPLE * inner, (outer, inner)


@pytest.mark.parametrize("shape", sorted(_ADVERSARIAL))
def test_the_printing_gate_costs_a_small_multiple_of_the_inner_gate(
    project: Path, shape: str
) -> None:
    command = _ADVERSARIAL[shape]
    outer, inner = _ratio(
        lambda c: exec_reads_secret(c, cwd=str(project)),
        command,
        lambda c: secret_paths._exec_reads_secret(c, cwd=str(project)),
        command,
    )
    assert outer <= _MULTIPLE * inner, (shape, outer, inner)


@pytest.mark.parametrize(
    "shape",
    ["many path wrappers", "assignments ending in env", "unbalanced quote after path wrappers"],
)
def test_the_naming_gate_costs_a_small_multiple_of_the_inner_gate(
    project: Path, shape: str
) -> None:
    command = _ADVERSARIAL[shape]
    roots = credential_roots(str(project))
    outer, inner = _ratio(
        lambda c: exec_names_credential(c, roots=roots),
        command,
        lambda c: secret_paths._exec_names_credential(c, roots=roots),
        command,
    )
    assert outer <= _MULTIPLE * inner, (shape, outer, inner)
