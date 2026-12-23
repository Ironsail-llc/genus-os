"""A newly published flaw gets a deadline; a change that adds a flaw is blocked."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from scripts import advisory_policy as policy
from scripts import check_npm_audit, check_pip_audit

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
GHSA = "GHSA-aaaa-bbbb-cccc"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Lockfiles for the base branch and this change, and a fake advisory service."""

    class World:
        severity = "HIGH"
        age_days = 1.0
        reachable = True

        def uv(self, **versions: str) -> str:
            return "".join(
                f'[[package]]\nname = "{n.replace("_", "-")}"\nversion = "{v}"\n'
                for n, v in versions.items()
            )

        def npm(self, **versions: str) -> str:
            packages = {f"node_modules/{n}": {"version": v} for n, v in versions.items()}
            return json.dumps({"packages": {"": {"version": "1.0.0"}, **packages}})

        def locks(self, base: str, head: str) -> None:
            monkeypatch.setattr(policy, "read_lock", lambda ref, name: base if ref else head)

        def pip(self, name: str, version: str) -> int:
            vuln = {"id": "CVE-2026-1", "aliases": [GHSA], "fix_versions": ["9.9"]}
            return self.pip_report(
                {"dependencies": [{"name": name, "version": version, "vulns": [vuln]}]}
            )

        def pip_report(self, report: object) -> int:
            path = tmp_path / "pip.json"
            path.write_text(json.dumps(report))
            return check_pip_audit.main(["x", str(path), "--base", "main"])

        def npm_audit(self, name: str) -> int:
            via = {"severity": "high", "title": "t", "url": f"https://x/{GHSA}"}
            report = {
                "vulnerabilities": {name: {"via": [via], "nodes": [f"node_modules/{name}"]}},
                "metadata": {},
            }
            (tmp_path / "npm.json").write_text(json.dumps(report))
            (tmp_path / "allow.json").write_text("[]")
            return check_npm_audit.main(
                [
                    "x",
                    str(tmp_path / "npm.json"),
                    "--allowlist",
                    str(tmp_path / "allow.json"),
                    "--base",
                    "main",
                ]
            )

    w = World()

    def fetch(advisory_id: str) -> dict:
        if not w.reachable:
            raise OSError("no route to host")
        assert advisory_id == GHSA, "the GitHub id is the one that carries a severity"
        seen = (NOW - timedelta(days=w.age_days)).isoformat().replace("+00:00", "Z")
        return {
            "published": "2020-01-01T00:00:00Z",
            "database_specific": {"severity": w.severity, "github_reviewed_at": seen},
        }

    monkeypatch.setattr(policy, "fetch_advisory", fetch)
    monkeypatch.setattr(policy, "now", lambda: NOW)
    return w


def test_a_flaw_this_change_adds_blocks(world, capsys):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="2.0"))

    assert world.pip("pdf-lib", "2.0") == 1
    assert "added by this change" in capsys.readouterr().out


def test_a_new_flaw_already_on_main_warns_with_its_deadline(world, capsys):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="1.0"))

    assert world.pip("pdf-lib", "1.0") == 0
    out = capsys.readouterr().out
    assert "::warning::" in out
    assert "2026-06-21" in out  # seen on the 14th, high severity: 7 days


@pytest.mark.parametrize(
    ("severity", "days"), [("CRITICAL", 3), ("HIGH", 7), ("MODERATE", 30), ("LOW", 30)]
)
def test_a_flaw_on_main_blocks_after_its_deadline(world, severity, days):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="1.0"))
    world.severity = severity

    world.age_days = days - 0.1
    assert world.pip("pdf-lib", "1.0") == 0
    world.age_days = days + 0.1
    assert world.pip("pdf-lib", "1.0") == 1


def test_an_unknown_severity_gets_the_shortest_deadline(world):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="1.0"))
    world.severity = ""
    world.age_days = 3.1

    assert world.pip("pdf-lib", "1.0") == 1


def test_a_ci_tool_outside_the_lockfile_gets_the_deadline_too(world):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="1.0"))

    assert world.pip("pip", "25.0") == 0


def test_an_unreachable_advisory_service_blocks(world, capsys):
    world.locks(base=world.uv(pdf_lib="1.0"), head=world.uv(pdf_lib="1.0"))
    world.reachable = False

    assert world.pip("pdf-lib", "1.0") == 1
    assert "could not look up" in capsys.readouterr().out


@pytest.mark.parametrize("report", [{}, [], {"dependencies": None}])
def test_an_unreadable_pip_report_blocks(world, report):
    world.locks(base="", head="")

    assert world.pip_report(report) == 1


def test_a_clean_pip_report_passes(world):
    world.locks(base="", head="")

    assert world.pip_report({"dependencies": [{"name": "a", "version": "1", "vulns": []}]}) == 0


def test_npm_follows_the_same_rule(world):
    world.locks(base=world.npm(kit="1.0.0"), head=world.npm(kit="1.0.0"))
    assert world.npm_audit("kit") == 0

    world.age_days = 8
    assert world.npm_audit("kit") == 1

    world.age_days = 1
    world.locks(base=world.npm(kit="0.9.0"), head=world.npm(kit="1.0.0"))
    assert world.npm_audit("kit") == 1
