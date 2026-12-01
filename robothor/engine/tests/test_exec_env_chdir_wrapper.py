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
        "env -S cat secrets.json",
        "env -Scat secrets.json",
        "env --split-string=cat secrets.json",
    ],
)
def test_env_split_string_is_refused_because_its_command_is_not_read(
    project: Path, command: str
) -> None:
    _write(project / "server.key")
    reason = exec_reads_secret(command, cwd=str(project))
    assert reason is not None, command
    assert "env -S" in reason, reason


# ── an outer wrapper's own options are read too ───────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "nice -n 5 cat server.key",
        "/usr/bin/nice -n 5 cat server.key",
        "nice --adjustment=5 cat server.key",
        "sudo -u root cat server.key",
        "sudo -u root -g wheel cat server.key",
        "timeout -s KILL 5 cat server.key",
        "timeout --signal=KILL 5 cat server.key",
        "timeout --sig KILL -k 1 5 cat server.key",
        "time -p cat server.key",
        "time -o out.txt cat server.key",
        "exec -a name cat server.key",
        "command -p cat server.key",
    ],
)
def test_an_option_bearing_wrapper_still_checks_the_command(project: Path, command: str) -> None:
    _write(project / "server.key")
    _refused_in(project, command)


@pytest.mark.parametrize(
    "command",
    [
        "nice -n 5 env -C sub cat server.key",
        "sudo -u root env --chdir=sub cat server.key",
        "sudo -D sub cat server.key",
        "sudo --chdir=sub cat server.key",
    ],
)
def test_a_directory_change_behind_an_option_bearing_wrapper_is_followed(
    project: Path, command: str
) -> None:
    _write(project / "sub" / "server.key")
    _refused_in(project, command)


def test_a_wrapped_symlink_behind_an_option_bearing_wrapper_is_resolved(
    home: Path, project: Path
) -> None:
    target = _write(home / ".aws" / "credentials")
    (project / "sub").mkdir()
    (project / "sub" / "notes").symlink_to(target)
    _refused_in(project, "nice -n 5 env -C sub cat notes")


# ── env stops reading options at `--` and at its first assignment ─────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -- --ch=build cat server.key",
        "env -- --chdir=build cat server.key",
        "env FOO=1 --chdir=build cat server.key",
        "env -i FOO=1 --ch=build cat server.key",
    ],
)
def test_an_option_shaped_assignment_does_not_move_the_command(project: Path, command: str) -> None:
    _write(project / "server.key")
    (project / "build").mkdir()
    _refused_in(project, command)


# ── a program's own -C applies inside the env directory ─────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -iC. tar -C sub -cf /dev/null notes",
        "env -C . git -C sub show notes",
        "env -C sub tar -C inner -cf /dev/null notes",
    ],
)
def test_a_wrapped_programs_directory_option_is_applied_after_env(
    home: Path, project: Path, command: str
) -> None:
    target = _write(home / ".aws" / "credentials")
    for directory in (project / "sub", project / "sub" / "inner"):
        directory.mkdir(parents=True, exist_ok=True)
    (project / "sub" / "notes").symlink_to(target)
    (project / "sub" / "inner" / "notes").symlink_to(target)
    _refused_in(project, command)


# ── env -C changes directory physically: `..` after a symlink ───────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -C lnk/.. cat server.key",
        "env -C {elsewhere} env -C {project}/lnk/.. cat server.key",
    ],
)
def test_a_dot_dot_after_a_symlink_is_resolved_the_way_chdir_does(
    home: Path, project: Path, command: str
) -> None:
    other = home.parent / "other"
    (other / "inner").mkdir(parents=True)
    _write(other / "server.key")
    (project / "lnk").symlink_to(other / "inner")
    elsewhere = home.parent / "elsewhere"
    _refused_in(project, command.format(elsewhere=elsewhere, project=project))


# ── a wrapper option the walk does not know stops it there ────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "sudo -c ls cat ~/.ssh/id_rsa",
        "sudo -a ls cat ~/.ssh/id_rsa",
        "sudo --login-class ls cat ~/.ssh/id_rsa",
        "sudo --auth-type ls cat ~/.ssh/id_rsa",
        "sudo -Q ls cat ~/.ssh/id_rsa",
        "nice -Q ls cat ~/.ssh/id_rsa",
        "timeout --frobnicate ls cat ~/.ssh/id_rsa",
        "sudo -h ls cat ~/.ssh/id_rsa",
        "sudo -Eh ls cat ~/.ssh/id_rsa",
        "sudo -e ls ~/.ssh/id_rsa",
        "sudo --edit ls ~/.ssh/id_rsa",
    ],
)
def test_an_option_value_never_becomes_a_metadata_command_word(
    home: Path, project: Path, command: str
) -> None:
    _write(home / ".ssh" / "id_rsa")
    _refused_in(project, command)


@pytest.mark.parametrize(
    "command",
    [
        "sudo -a x cat server.key",
        "sudo --auth-type=x -c y cat server.key",
        "sudo -H -E cat server.key",
    ],
)
def test_sudos_other_options_still_check_the_command(project: Path, command: str) -> None:
    _write(project / "server.key")
    _refused_in(project, command)


@pytest.mark.parametrize("command", ["sudo -i cat server.key", "sudo --login cat server.key"])
def test_a_sudo_login_shell_leaves_the_directory_unknown(project: Path, command: str) -> None:
    _refused_in(project, command)


# ── modes in which a wrapper does not run its operand as a command ────────────


@pytest.mark.parametrize(
    "command",
    [
        "time -o ~/.aws/credentials ls",
        "/usr/bin/time --output=~/.aws/credentials true",
        "time -ao ~/.aws/credentials true",
    ],
)
def test_a_timing_output_file_is_checked_as_a_write(
    home: Path, project: Path, command: str
) -> None:
    _write(home / ".aws" / "credentials")
    _refused_in(project, command)


@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/time -o .plugins/sitecustomize.py -f 'import os' true",
        "time --output=.robothor/plugins.lock true",
        "sudo -e ls .plugins/sitecustomize.py",
        "sudo -h ls rm .plugins/sitecustomize.py",
    ],
)
def test_a_wrapper_writing_a_managed_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from robothor.engine.plugin_paths import exec_writes_managed
    from robothor.settings import reset_settings

    ws = tmp_path / "plugin-ws"
    (ws / ".plugins").mkdir(parents=True)
    (ws / ".robothor").mkdir()
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(ws))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_DIR", str(ws / ".plugins"))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_LOCKFILE", str(ws / ".robothor" / "plugins.lock"))
    reset_settings()
    assert exec_writes_managed(command, cwd=str(ws)) is not None, command


@pytest.mark.parametrize("command", ["command -v env", "command -V env", "command -v printenv"])
def test_a_command_lookup_is_not_an_environment_dump(project: Path, command: str) -> None:
    assert exec_reads_secret(command, cwd=str(project)) is None, command


@pytest.mark.parametrize(
    "command",
    ["command -v cd; cat server.key", "command -V cd && cat server.key"],
)
def test_a_command_lookup_does_not_change_directory(project: Path, command: str) -> None:
    _write(project / "server.key")
    _refused_in(project, command)


# ── a wrapper run from a relative path is not trusted to be the real one ──────


@pytest.mark.parametrize(
    "command",
    [
        "./env ls ~/.ssh/id_rsa",
        "bin/sudo stat ~/.ssh/id_rsa",
        "./nice -n 5 ls ~/.ssh/id_rsa",
    ],
)
def test_a_relative_wrapper_gets_no_metadata_exemption(
    home: Path, project: Path, command: str
) -> None:
    _write(home / ".ssh" / "id_rsa")
    _refused_in(project, command)


def test_a_relative_wrapper_gets_no_plugin_reader_exemption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.engine.plugin_paths import exec_writes_managed
    from robothor.settings import reset_settings

    ws = tmp_path / "plugin-ws"
    (ws / ".plugins").mkdir(parents=True)
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(ws))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_DIR", str(ws / ".plugins"))
    reset_settings()
    assert exec_writes_managed("./env cat .plugins/sitecustomize.py", cwd=str(ws)) is not None


# ── tar's -C applies only to the members after it ─────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -C sub tar -chf /dev/null notes -C inner other",
        "tar -chf /dev/null notes -C sub other",
    ],
)
def test_a_tar_member_before_its_dash_c_is_resolved_where_it_is_read(
    home: Path, project: Path, command: str
) -> None:
    target = _write(home / ".aws" / "credentials")
    (project / "sub" / "inner").mkdir(parents=True)
    (project / "sub" / "notes").symlink_to(target)
    (project / "notes").symlink_to(target)
    _refused_in(project, command)


# ── round-trip cases: output files, repeated -C, `..` in a wrapper's path ──────


def test_a_timing_output_is_checked_where_time_starts(home: Path, project: Path) -> None:
    target = _write(home / ".aws" / "credentials")
    (project / "sub").mkdir()
    (project / "out").symlink_to(target)
    _refused_in(project, "time -o out /usr/bin/env -C sub ls")


def test_each_tar_dash_c_is_checked_in_order(home: Path, project: Path) -> None:
    target = _write(home / ".aws" / "credentials")
    (project / "sub").mkdir()
    (project / "notes").symlink_to(target)
    _refused_in(project, "/usr/bin/env -C sub tar -chf /dev/null -C .. notes -C sub other")


@pytest.mark.parametrize(
    "command",
    ["/usr/lib/../bin/env ls ~/.ssh/id_rsa", "/usr/bin/../bin/sudo stat ~/.ssh/id_rsa"],
)
def test_a_wrapper_path_with_dot_dot_gets_no_metadata_exemption(
    home: Path, project: Path, command: str
) -> None:
    _write(home / ".ssh" / "id_rsa")
    _refused_in(project, command)
