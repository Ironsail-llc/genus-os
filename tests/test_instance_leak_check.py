"""The gate for CLAUDE.md rule #1 — no instance data in platform code.

It had no tests at all, and on 2026-08-23 it passed a real leak:
infra/tmpfiles/robothor-restart.conf shipped `d /run/robothor/restart-requests
0700 <operator> <operator> -` into git. Two independent holes let that through.

  1. scripts/instance_leak_allowlist.yaml had globally exempted the operator's
     own workspace path (slash-home-slash-<operator>-slash-robothor, not spelled
     literally here or this very file would trip the gate — which the CI run
     that caught the first version of this docstring proved) across the entire
     tracked tree since 2026-05-28.
     The hook ran and passed; it was not bypassed. That is worse.
  2. There was no pattern for a bare POSITIONAL account. tmpfiles.d rows spell
     the user and group as columns 4 and 5 with no `User=` prefix, so neither
     the unit-file convention nor the /home/<user>/ pattern could see them.

And it was a pre-commit hook only, with no CI backstop, so `--no-verify` or a
commit made through the web UI skipped it entirely.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_instance_leak.py"


def _module():
    spec = importlib.util.spec_from_file_location("check_instance_leak", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CIL = _module()


def check(path: str, content: str, allowlist: set[str] | None = None) -> list[str]:
    return CIL._check_file(path, content, allowlist if allowlist is not None else set())


def real_allowlist() -> set[str]:
    return CIL._load_allowlist()


# ── The positional-account hole ──────────────────────────────────────────────


def test_a_bare_account_in_a_tmpfiles_row_is_a_leak():
    warnings = check("infra/tmpfiles/x.conf", "d /run/x 0700 alice alice -\n")
    assert len(warnings) == 2, warnings
    assert "user column" in warnings[0]
    assert "group column" in warnings[1]


def test_the_placeholder_account_is_clean():
    assert check("infra/tmpfiles/x.conf", "d /run/robothor/r 0700 robothor robothor -\n") == []


@pytest.mark.parametrize("account", ["postgres", "root", "nobody", "-"])
def test_real_system_accounts_are_permitted(account: str):
    assert check("infra/tmpfiles/x.conf", f"d /var/lib/x 0755 {account} {account} -\n") == []


def test_the_word_robothor_elsewhere_is_not_an_account():
    """The repo says `robothor` everywhere; only the account COLUMNS matter.

    This is why the pattern matches the SHAPE of a tmpfiles row rather than
    the word — a word-based rule would drown in false positives.
    """
    for line in (
        'p = Path("/run/robothor/restart-requests")\n',
        "WantedBy=multi-user.target\n",
        "Run `robothor init` in /opt/robothor to start.\n",
        "drwxrwxr-x 4 robothor robothor 4096 May 28 15:18 agents\n",
    ):
        assert check("robothor/engine/x.py", line) == [], line


def test_a_unit_user_line_naming_an_instance_account_is_a_leak():
    assert len(check("infra/systemd/x.service", "User=alice\n")) == 1


def test_a_python_group_assignment_is_not_a_unit_account():
    """Scoping the User=/Group= rule to unit-shaped files exists to prevent
    exactly this false positive."""
    assert check("robothor/models.py", "Group = None\n") == []


# ── The allowlist hole ───────────────────────────────────────────────────────


def test_the_allowlist_does_not_whitelist_an_operator_home():
    """Only the template placeholder may be exempt.

    The username is derived from the file rather than hardcoded — writing
    /home/<operator> into a test would itself be the leak this gate exists to
    stop.
    """
    text = (REPO_ROOT / "scripts" / "instance_leak_allowlist.yaml").read_text()
    homes = set(re.findall(r"/home/[A-Za-z0-9._-]+", text))
    assert homes <= {"/home/robothor"}, f"operator home allowlisted: {sorted(homes)}"


def test_tracked_infra_files_are_clean():
    """End-to-end, against the real allowlist and the real tree."""
    allowlist = real_allowlist()
    tracked = subprocess.run(
        ["git", "ls-files", "--", "infra/"],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    ).stdout.splitlines()
    for rel in tracked:
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        assert check(rel, content, allowlist) == [], rel


# ── The missing CI backstop ──────────────────────────────────────────────────


def test_the_leak_gate_runs_in_ci():
    """A pre-commit hook is bypassable with --no-verify and never runs on a
    commit made through the web UI."""
    wf = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    runs = [step.get("run", "") for job in wf["jobs"].values() for step in job.get("steps", [])]
    assert any("check_instance_leak.py" in r for r in runs), (
        "no CI job runs scripts/check_instance_leak.py"
    )


def test_the_leak_gate_job_has_full_history():
    """--ci diffs against the merge base; a shallow checkout has none."""
    wf = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    for job in wf["jobs"].values():
        steps = job.get("steps", [])
        if not any("check_instance_leak.py" in s.get("run", "") for s in steps):
            continue
        checkout = next(s for s in steps if "actions/checkout" in s.get("uses", ""))
        assert checkout.get("with", {}).get("fetch-depth") == 0
        return
    pytest.fail("no job runs the leak gate")


class TestPhonePatternPrecision:
    """The US-phone regex fired inside UUID-shaped test fixtures
    ('00000000-0000-0000-0000-…' contains 000-000 0000), which made the CI
    gate flag any PR that merely TOUCHED a file with a UUID literal — the
    first victim was the runner decomposition, for retargeting a patch in a
    test whose fixtures it never changed. A gate that cries wolf on fixtures
    gets bypassed; precision is part of the control."""

    def test_uuid_fixture_ids_are_not_phone_numbers(self):
        for line in (
            'id="00000000-0000-0000-0000-0000000000rv",\n',
            'run_id = "00000000-0000-0000-0000-00000006cb7e"\n',
            "correlation: 123e4567-e89b-12d3-a456-426614174000\n",
        ):
            assert check("robothor/engine/tests/x.py", line) == [], line

    def test_a_real_phone_number_is_still_caught(self):
        # Assembled at runtime so THIS source file's own line is not
        # phone-shaped — the gate scans changed files, this one included, and
        # its first CI run flagged its own fixtures. (555 = reserved block.)
        number = "-".join(["415", "555", "2671"])
        assert check("robothor/notes.py", f"call me at {number}\n"), (
            "the boundary guards must not blind the gate to real numbers"
        )

    def test_parenthesized_phone_is_still_caught(self):
        number = "(" + "212" + ") " + "867" + "-" + "5309"
        assert check("robothor/notes.py", f"office: {number}\n")

    def test_the_reserved_example_tld_is_fixture_data(self):
        """RFC 2606 reserves the whole `.example` TLD, not just example.com.

        `alice@spam-domain.example` in the benchmark sandbox fixtures made the
        gate red on any PR that merely touched that file — the same
        cry-wolf failure the UUID guard above exists to prevent."""
        assert check("robothor/engine/tests/x.py", 'to = "alice@spam-domain.example"\n') == []

    def test_a_real_looking_domain_is_still_caught(self):
        # Assembled at runtime, like the phone fixtures above: the gate scans
        # changed files, this one included, and a literal address here would
        # make the file flag itself.
        address = "alice" + "@" + "spam-domain" + "." + "io"
        assert check("robothor/engine/tests/x.py", f'to = "{address}"\n'), (
            "widening for the reserved .example TLD must not blind the gate"
        )


# ── Retired / instance-only vendors ─────────────────────────────────────────


class TestRetiredVendorNames:
    """A vendor removed from core leaves prose behind, and the prose is what
    makes the next reader think the integration is still supported.
    ``tests/test_core_instance_boundary.py`` is the same gate at whole-tree
    scope; this is the pre-commit half, so the name never lands."""

    @pytest.mark.parametrize(
        "line",
        [
            "    # ── Apollo.io contact enrichment & search ──\n",
            "    # ── Princess Freya (PF) vessel tools ──\n",
            'IMPETUS_ONE_URL = os.getenv("IMPETUS_ONE_BASE_URL", "")\n',
            "    CONNECTOR_BASE_URL  required, e.g. https://app.impetusone.com\n",
        ],
    )
    def test_a_vendor_name_in_core_is_a_leak(self, line: str):
        assert check("robothor/engine/tools/schemas.py", line), line

    @pytest.mark.parametrize("path", ["docs/workflows/x.yaml", "docs/agents/x.yaml"])
    def test_a_vendor_name_in_a_shipped_workflow_or_agent_is_a_leak(self, path: str):
        """The engine runs these files, so they are not history."""
        assert check(path, "# Apollo.io contact enrichment\n")

    def test_the_word_freya_is_bounded(self):
        """``\\bfreya\\b`` must not fire inside an unrelated identifier."""
        assert check("robothor/x.py", "freyable = 1\n") == []

    @pytest.mark.parametrize(
        "path",
        ["docs/OBSERVABILITY.md", "scripts/claude_usage_report.py", "CHANGELOG.md"],
    )
    def test_history_outside_the_platform_roots_is_left_alone(self, path: str):
        """Dated write-ups and probe records name these vendors as historical
        fact. Rewriting history is not the goal — keeping core clean is."""
        assert check(path, "the Apollo outage ran 14 days\n") == []

    def test_the_roots_match_the_boundary_test(self):
        """Two gates, one boundary. A root added to one must reach the other."""
        import tests.test_core_instance_boundary as boundary

        assert tuple(r.rstrip("/") for r in CIL.VENDOR_SCANNED_ROOTS) == boundary.PLATFORM_ROOTS


# ── Names this repository shows only in one place ───────────────────────────


class TestOwnNames:
    """This repository's public address names its organization, and that is all
    it may name. Elsewhere the same word is a private repository, a host, a
    namespace or a secret path. An example workflow listed real repositories
    and nothing stopped it: there was no pattern for them, and the shipped
    agents were skipped as instance data."""

    ORG = "Ironsail-llc"
    NAME = ORG.split("-")[0].lower()

    @pytest.mark.parametrize(
        "line",
        [
            f"REPOS='{ORG}/genus-os,{ORG}/example-repo'\n",
            f"https://github.com/{ORG}/example-repo/blob/main/README.md\n",
            f"repo: {ORG}/genus-os-example\n",
            f"https://dashboard.{NAME}.example\n",
            f"path: {NAME}-example/genus-os/database\n",
        ],
    )
    def test_any_other_use_of_the_name_is_a_leak(self, line: str):
        # The real allowlist: its `github.com/` entry must not hide the address
        # of a private repository.
        warnings = check("docs/workflows/x.yaml", line, real_allowlist())
        assert len(warnings) == 1, warnings
        assert "public address" in warnings[0]

    @pytest.mark.parametrize(
        "path",
        [
            "README.md",
            "changelog.d/1.operators.md",
            "docs/agents/x.yaml",
            "templates/agents/x/manifest.template.yaml",
            "agents/jobs.example.json",
            "examples/x/docker-compose.yml",
            "helm/genus-os/values.yaml",
            "helm/genus-os/templates/x.tpl",
        ],
    )
    def test_every_document_and_example_is_covered(self, path: str):
        assert not CIL._is_instance_path(path)
        assert len(check(path, f"see {self.ORG}/example-repo\n")) == 1

    @pytest.mark.parametrize(
        "line",
        [
            f"git clone https://github.com/{ORG}/genus-os.git\n",
            f"image: ghcr.io/{ORG.lower()}/genus-os/engine:v1.2.3\n",
            f"helm pull oci://ghcr.io/{ORG.lower()}/charts/genus-os\n",
            f"https://{ORG.lower()}.github.io/genus-os/quickstart/\n",
        ],
    )
    def test_the_public_address_is_clean(self, line: str):
        assert check("docs/x.md", line) == []

    def test_a_ticket_id_is_a_leak(self):
        # The key ends every commit subject, so naming it here gives nothing away.
        line = "**The criterion.** GEN-0 asks for a gain\n"
        assert any("ticket" in w for w in check("docs/x.md", line))
        assert check("docs/x.md", "end the subject with `(KEY-N)`\n") == []

    def test_what_the_repository_ships_is_clean(self):
        tracked = subprocess.run(
            ["git", "ls-files", "--", "*.md", "docs", "templates", "agents", "examples", "helm"],
            capture_output=True,
            text=True,
            check=True,
            cwd=REPO_ROOT,
        ).stdout.splitlines()
        hits = []
        for rel in tracked:
            if CIL._is_instance_path(rel):
                continue
            try:
                content = (REPO_ROOT / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            hits += [w for w in check(rel, content) if "public address" in w or "ticket" in w]
        assert not hits, "\n".join(hits)
