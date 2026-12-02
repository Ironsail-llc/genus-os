"""A plugin's patch onto another plugin's agent survives that agent's re-render.

One plugin (the *owner*) ships an agent; another (a *patcher*) appends tools
to it through ``patches:``. Sync applies plugins in name order, and the owner
re-renders its agent from its template whenever the file on disk differs from
the render -- which a patched agent always does. Before this fix the owner's
render dropped every foreign patch, so an owner that sorted after its patcher
lost the patch on every sync, and reinstalling the patcher alone did not help
(the same sync re-ran the owner after it).

What is pinned here: after any sync, install or upgrade -- of one plugin or of
all of them, in either name order -- every installed patcher's patch is in
effect; removal still detaches only what the remover added; a patch whose
target is not installed is skipped with a warning and takes effect once the
target arrives; ``genus plugin sync --check`` reports a missing patch; and an
agent no plugin patches is written byte for byte as before.
"""

from __future__ import annotations

import argparse
import os
import sys
import zipfile
from importlib import metadata
from typing import TYPE_CHECKING

import pytest
import yaml

from robothor.cli.plugins import cmd_plugin
from robothor.plugins import assets, lockfile

if TYPE_CHECKING:
    from pathlib import Path

AGENT = "desk-monitor"
AGENT_YAML = f"docs/agents/{AGENT}.yaml"

_SETUP = f"""\
agent_id: {AGENT}
version: "{{version}}"
instruction_file_path: brain/agents/{AGENT}.md
variables: {{{{}}}}
"""

_AGENT_MANIFEST = f"""\
id: {AGENT}
name: Desk Monitor
description: {{description}}
version: "{{version}}"
department: custom
instruction_file: brain/agents/{AGENT}.md
tools_allowed:
  - list_tasks
  - create_note
delivery:
  mode: none
"""


def _owner(
    dist: str,
    *,
    version: str = "1.0.0",
    description: str = "Watches a desk",
    allowlist: bool = True,
    ships: list[str] | None = None,
) -> dict:
    pkg = dist.replace("-", "_")
    bundle = f"{pkg}/agents/{AGENT}"
    manifest = _AGENT_MANIFEST.format(version=version, description=description)
    if ships:
        extra = "".join(f"  - {t}\n" for t in ships)
        manifest = manifest.replace("  - create_note\n", f"  - create_note\n{extra}")
    if not allowlist:
        manifest = manifest.replace("tools_allowed:\n  - list_tasks\n  - create_note\n", "")
    return {
        "dist": dist,
        "version": version,
        "manifest": (
            f"name: {dist}\ncontract_version: 1\nhandlers:\n  - {pkg}_probe\n"
            f"agents:\n  - agents/{AGENT}\n"
        ),
        "files": {
            f"{bundle}/setup.yaml": _SETUP.format(version=version),
            f"{bundle}/manifest.template.yaml": manifest,
            f"{bundle}/instructions.template.md": "# Desk Monitor\n\nWatch the desk.\n",
        },
    }


def _patcher(
    dist: str,
    tools: list[str],
    *,
    target: str = AGENT,
    version: str = "1.0.0",
    remove: str = "",
) -> dict:
    pkg = dist.replace("-", "_")
    items = "".join(f"      - {t}\n" for t in tools)
    return {
        "dist": dist,
        "version": version,
        "manifest": (
            f"name: {dist}\ncontract_version: 2\nhandlers:\n  - {pkg}_probe\n"
            f"patches:\n  - agent: {target}\n    file: patches/agent.patch.yaml\n"
        ),
        "files": {
            f"{pkg}/patches/agent.patch.yaml": (
                f"install:\n  append:\n    tools_allowed:\n{items}{remove}"
            ),
        },
    }


def _distribution(root: Path, spec: dict) -> metadata.Distribution:
    """*spec* as pip leaves it on a plugin path, RECORD included."""
    dist, version = spec["dist"], spec["version"]
    pkg = dist.replace("-", "_")
    site = root / f"{dist}-{version}"
    info = f"{pkg}-{version}.dist-info"
    members = {
        f"{pkg}/__init__.py": "PLUGIN = {}\n",
        f"{pkg}/genus-plugin.yaml": spec["manifest"],
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {dist}\nVersion: {version}\n",
        f"{info}/entry_points.txt": f"[genus.tools]\nx = {pkg}:PLUGIN\n",
        **spec["files"],
    }
    whl = root / f"{dist}-{version}.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    with zipfile.ZipFile(whl) as zf:
        zf.extractall(site)
    record = [f"{n},," for n in members] + [f"{info}/RECORD,,"]
    (site / info / "RECORD").write_text("\n".join(record) + "\n")
    return metadata.PathDistribution(site / info)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    (workspace / "docs" / "agents").mkdir(parents=True)
    (workspace / "brain" / "agents").mkdir(parents=True)
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(workspace))
    monkeypatch.setenv("ROBOTHOR_PLUGIN_LOCKFILE", str(tmp_path / "plugins.lock"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ROBOTHOR_PLUGIN_MANIFEST_MODE", raising=False)
    from robothor.settings import reset_settings

    reset_settings()
    lockfile.forget_warnings()
    yield workspace
    reset_settings()
    for name, module in list(sys.modules.items()):
        origin = getattr(getattr(module, "__spec__", None), "origin", None) or ""
        if origin.startswith(f"{tmp_path}{os.sep}"):
            del sys.modules[name]


class Fleet:
    """The installed plugins, and the two ways an operator syncs them."""

    def __init__(self, ws: Path, monkeypatch) -> None:
        self.ws = ws
        self.root = ws.parent / "plugins"
        self.root.mkdir()
        self.dists: dict[str, metadata.Distribution] = {}
        monkeypatch.setattr(lockfile, "installed_distributions", lambda: dict(self.dists))
        monkeypatch.setattr(
            lockfile, "entry_point_groups", lambda: dict.fromkeys(self.dists, {"genus.tools"})
        )

    def put(self, spec: dict) -> None:
        self.dists[spec["dist"]] = _distribution(self.root, spec)

    def drop(self, dist: str) -> None:
        self.dists.pop(dist)

    def sync_all(self) -> int:
        """`genus plugin sync`: every installed plugin, in name order."""
        return cmd_plugin(argparse.Namespace(plugin_command="sync", force=False, strict=True))

    def sync_one(self, dist: str) -> assets.Report:
        """What an install, reinstall or upgrade of one plugin does to the workspace."""
        found = self.dists[dist]
        return assets.apply(assets.declaration_from_distribution(found), dist, str(found.version))

    def disable(self, dist: str) -> int:
        return cmd_plugin(argparse.Namespace(plugin_command="disable", name=dist))

    def check(self) -> int:
        return cmd_plugin(argparse.Namespace(plugin_command="sync", check=True, strict=False))

    def tools(self) -> list[str]:
        return yaml.safe_load((self.ws / AGENT_YAML).read_text()).get("tools_allowed") or []


@pytest.fixture
def fleet(ws, monkeypatch) -> Fleet:
    return Fleet(ws, monkeypatch)


BASE = ["list_tasks", "create_note"]


@pytest.mark.parametrize(
    ("owner", "patcher"),
    [("alpha-owner", "omega-patcher"), ("omega-owner", "alpha-patcher")],
    ids=["owner-sorts-first", "owner-sorts-last"],
)
def test_every_sync_keeps_the_patch_in_either_name_order(fleet, capsys, owner, patcher) -> None:
    fleet.put(_owner(owner))
    fleet.put(_patcher(patcher, ["card_lookup", "log_contact"]))
    for _ in range(3):
        assert fleet.sync_all() == 0, capsys.readouterr().err
        assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]


def test_a_second_sync_writes_nothing_when_the_patch_is_in_place(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    manifest = fleet.ws / AGENT_YAML
    before = (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    capsys.readouterr()
    assert fleet.sync_all() == 0
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before
    assert f"agent    {AGENT}" not in capsys.readouterr().out


def test_upgrading_the_owner_alone_keeps_the_patch_and_takes_the_new_release(fleet) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.put(_owner("omega-owner", version="1.1.0", description="Watches the desk closely"))
    fleet.sync_one("omega-owner")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert data["description"] == "Watches the desk closely"
    assert data["tools_allowed"] == [*BASE, "card_lookup"]


def test_reinstalling_the_patcher_alone_restores_a_lost_patch(fleet) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    # The patch was lost somehow (an older engine, a hand edit of the list).
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = list(BASE)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    fleet.sync_one("omega-owner")  # and the owner after it does not drop it again
    assert fleet.tools() == [*BASE, "card_lookup"]


def test_two_patchers_on_one_agent_both_survive_in_a_stable_order(fleet, capsys) -> None:
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    expected = [*BASE, "card_lookup", "ledger_read"]
    assert fleet.tools() == expected
    fleet.sync_one("middle-owner")
    assert fleet.tools() == expected
    fleet.sync_one("omega-patcher")
    fleet.sync_one("middle-owner")
    assert fleet.tools() == expected


def test_removing_one_patcher_detaches_only_its_own_items(fleet) -> None:
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0
    assets.retire("alpha-patcher")
    fleet.drop("alpha-patcher")
    assert fleet.tools() == [*BASE, "ledger_read"]
    assert fleet.sync_all() == 0  # the owner's re-render does not bring it back
    fleet.sync_one("middle-owner")
    assert fleet.tools() == [*BASE, "ledger_read"]


def test_a_patch_whose_target_is_not_installed_is_skipped_then_applied_when_it_arrives(
    fleet, capsys
) -> None:
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    report = fleet.sync_one("alpha-patcher")
    assert any("skipped" in w and AGENT in w for w in report.warnings)
    assert not (fleet.ws / AGENT_YAML).exists()
    fleet.put(_owner("omega-owner"))
    fleet.sync_one("omega-owner")  # the owner alone: the waiting patch takes effect
    assert fleet.tools() == [*BASE, "card_lookup"]


def test_sync_check_reports_a_missing_patch_and_changes_nothing(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    capsys.readouterr()
    assert fleet.check() == 0
    assert "out of sync" not in capsys.readouterr().out

    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = list(BASE)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    before = path.read_bytes()
    assert fleet.check() == 1
    out = capsys.readouterr().out
    assert AGENT in out and "alpha-patcher" in out and "out of sync" in out
    assert path.read_bytes() == before


def test_an_agent_no_plugin_patches_is_written_exactly_as_before(fleet, capsys) -> None:
    """Regression: the owner's render is the file, byte for byte."""
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    rendered = assets._render(  # what the template installer writes for this agent
        assets.declaration_from_distribution(fleet.dists["omega-owner"]).agents[0],
        "omega-owner",
        "1.0.0",
        fleet.ws,
        fleet.ws / ".robothor",
    )
    assert (fleet.ws / AGENT_YAML).read_text() == rendered.manifest_text
    manifest = fleet.ws / AGENT_YAML
    before = (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    assert fleet.sync_all() == 0
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before


def test_a_waiting_patch_backs_up_an_operator_agent_the_first_time_it_writes(fleet) -> None:
    """A patch recorded while its target was missing still keeps the
    original of a manifest it did not create the first time it changes it."""
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    original = "# The operator's own agent. Keep me.\n" + _AGENT_MANIFEST.format(
        version="1.0.0", description="Hand made"
    )
    (fleet.ws / AGENT_YAML).write_text(original)
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    backup = fleet.ws / f"{AGENT_YAML}.pre-alpha-patcher"
    assert backup.read_text() == original


# --- a waiting patch: undo, gate, backup, strict, check and order -----------

_REMOVE_ESCALATION = "remove:\n  delete:\n    - escalation\n"


def test_removing_a_patcher_whose_patch_never_ran_leaves_the_operator_agent_alone(fleet) -> None:
    """A patch recorded while its target was missing never wrote anything, so
    its ``remove:`` must not run against the agent the operator made since."""
    fleet.put(_patcher("alpha-patcher", ["card_lookup"], remove=_REMOVE_ESCALATION))
    fleet.sync_one("alpha-patcher")
    original = _AGENT_MANIFEST.format(version="1.0.0", description="Hand made") + (
        "escalation:\n  channel: ops\n"
    )
    (fleet.ws / AGENT_YAML).write_text(original)
    assets.retire("alpha-patcher")
    assert (fleet.ws / AGENT_YAML).read_text() == original


def test_a_patch_applied_by_the_owner_replay_is_undone_on_removal(fleet, capsys) -> None:
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    fleet.put(_owner("omega-owner"))
    fleet.sync_one("omega-owner")
    assert fleet.tools() == [*BASE, "card_lookup"]
    assets.retire("alpha-patcher")
    assert fleet.tools() == BASE


def test_the_owner_does_not_replay_a_disabled_patchers_waiting_patch(fleet, capsys) -> None:
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    assert fleet.disable("alpha-patcher") == 0
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == BASE
    fleet.sync_one("omega-owner")
    assert fleet.tools() == BASE


def test_the_owner_does_not_replay_a_patch_whose_plugin_is_gone(fleet, capsys) -> None:
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.drop("alpha-patcher")
    fleet.put(_owner("omega-owner"))
    fleet.sync_all()
    assert fleet.tools() == BASE


def test_sync_check_reports_an_installed_patch_that_was_never_synced(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 0
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))  # on the path, not yet synced
    capsys.readouterr()
    assert fleet.check() == 1
    out = capsys.readouterr().out
    assert "alpha-patcher" in out and "out of sync" in out


def test_the_owner_backs_up_its_render_before_first_replaying_a_waiting_patch(fleet) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    assert fleet.tools() == [*BASE, "card_lookup"]
    backup = fleet.ws / f"{AGENT_YAML}.pre-alpha-patcher"
    assert backup.is_file()
    assert yaml.safe_load(backup.read_text())["tools_allowed"] == BASE


@pytest.mark.parametrize(
    ("owner", "patcher"),
    [("alpha-owner", "omega-patcher"), ("omega-owner", "alpha-patcher")],
    ids=["owner-sorts-first", "owner-sorts-last"],
)
def test_a_refused_patch_fails_strict_sync_in_either_name_order(
    fleet, capsys, owner, patcher
) -> None:
    """An allowlist append onto an agent with no allowlist is refused; strict
    sync must say so whichever plugin a sync reaches first."""
    fleet.put(_owner(owner, allowlist=False))
    fleet.put(_patcher(patcher, ["card_lookup"]))
    assert fleet.sync_all() == 3
    assert "tools_allowed" not in yaml.safe_load((fleet.ws / AGENT_YAML).read_text())


def test_installing_an_earlier_sorting_patcher_last_keeps_name_order(fleet, capsys) -> None:
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")  # what `genus plugin install alpha-patcher` writes
    assert fleet.tools() == [*BASE, "card_lookup", "ledger_read"]


# --- order, retired refusals, and the check's inputs -------------------------


def test_installing_a_patcher_last_leaves_items_the_owner_ships_in_place(fleet, capsys) -> None:
    """An item a later plugin only upserted (the owner already ships it) keeps
    its place; only what plugins added moves into name order."""
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("omega-patcher", ["list_tasks", "ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    expected = ["list_tasks", "create_note", "card_lookup", "ledger_read"]
    assert fleet.tools() == expected
    fleet.sync_one("middle-owner")  # the owner's replay agrees
    assert fleet.tools() == expected


def test_a_refusal_for_a_patch_the_upgrade_dropped_does_not_fail_strict_sync(fleet, capsys) -> None:
    fleet.put(_patcher("omega-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0  # waiting: its agent is not installed
    fleet.put(_owner("alpha-owner", allowlist=False))
    fleet.put(_patcher("omega-patcher", ["card_lookup"], target="other-agent", version="2.0.0"))
    assert fleet.sync_all() == 0, capsys.readouterr().out
    assert "tools_allowed" not in yaml.safe_load((fleet.ws / AGENT_YAML).read_text())


def test_sync_check_reports_list_items_out_of_name_order(fleet, capsys) -> None:
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = [*BASE, "ledger_read", "card_lookup"]  # an older engine's order
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    capsys.readouterr()
    assert fleet.check() == 1
    assert "out of sync" in capsys.readouterr().out


def test_sync_check_passes_after_sync_when_one_plugin_patches_an_agent_twice(fleet, capsys) -> None:
    spec = _patcher("alpha-patcher", ["card_lookup"])
    spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/second.patch.yaml\n"
    spec["files"]["alpha_patcher/patches/second.patch.yaml"] = (
        "install:\n  append:\n    tools_allowed:\n      - log_contact\n"
    )
    fleet.put(_owner("omega-owner"))
    fleet.put(spec)
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out


def test_sync_check_errors_when_an_installed_manifest_cannot_be_read(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = list(BASE)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    (fleet.root / "alpha-patcher-1.0.0" / "alpha_patcher" / "genus-plugin.yaml").unlink()
    assert fleet.check() == 2


# --- shared items, a dropped second patch, an outstanding refused write -----


def test_an_owner_that_starts_shipping_a_patched_item_settles_and_checks_clean(
    fleet, capsys
) -> None:
    """omega added ``ledger_read``; the owner's next release ships it itself.
    Installing an earlier-sorting patcher then gives the owner's replay order,
    a second sync writes nothing, and the check passes."""
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_owner("middle-owner", version="1.1.0", ships=["ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    expected = [*BASE, "ledger_read", "card_lookup"]
    assert fleet.tools() == expected
    assert fleet.sync_all() == 0
    manifest = fleet.ws / AGENT_YAML
    before = (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    assert fleet.sync_all() == 0
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before
    assert fleet.tools() == expected
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out


def _two_file_patcher(version: str, files: dict[str, list[str]]) -> dict:
    spec = _patcher("alpha-patcher", [], version=version)
    spec["manifest"] = spec["manifest"].split("patches:")[0] + "patches:\n"
    spec["files"] = {}
    for name, tools in files.items():
        spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/{name}\n"
        items = "".join(f"      - {t}\n" for t in tools)
        spec["files"][f"alpha_patcher/patches/{name}"] = (
            f"install:\n  append:\n    tools_allowed:\n{items}"
        )
    return spec


@pytest.mark.parametrize(
    ("v2_files", "expected"),
    [
        ({"a.yaml": ["card_lookup"]}, [*BASE, "card_lookup"]),
        ({"a.yaml": ["card_lookup", "log_contact"]}, [*BASE, "card_lookup", "log_contact"]),
    ],
    ids=["second-file-dropped", "item-moved-into-the-first-file"],
)
def test_an_upgrade_that_drops_one_of_two_patches_on_an_agent_retires_its_items(
    fleet, v2_files, expected
) -> None:
    (fleet.ws / AGENT_YAML).write_text(
        _AGENT_MANIFEST.format(version="1.0.0", description="Hand made")
    )
    fleet.put(_two_file_patcher("1.0.0", {"a.yaml": ["card_lookup"], "b.yaml": ["log_contact"]}))
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]
    fleet.put(_two_file_patcher("2.0.0", v2_files))
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == expected


def test_strict_sync_fails_while_a_refused_replay_is_still_outstanding(fleet, capsys) -> None:
    """The owner's first replay of a waiting patch is refused (its backup path
    is a symlink); the patch is not in effect, so strict sync fails."""
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0  # waiting for its agent
    elsewhere = fleet.ws.parent / "elsewhere.yaml"
    elsewhere.write_text("x: 1\n")
    (fleet.ws / f"{AGENT_YAML}.pre-alpha-patcher").symlink_to(elsewhere)
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 3
    assert fleet.tools() == BASE


def test_a_ledger_from_an_earlier_release_keeps_owner_items_in_place(fleet, capsys) -> None:
    """Records written before this release say only what a patch appended,
    not what it added; an item the owner ships still keeps its place."""
    fleet.put(_owner("middle-owner"))
    fleet.put(_patcher("omega-patcher", ["list_tasks", "ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    ledger = fleet.ws / ".robothor" / "plugin-assets.yaml"
    document = yaml.safe_load(ledger.read_text())
    for entry in (document.get("plugins") or document).values():
        for recorded in (entry.get("patches") if isinstance(entry, dict) else None) or []:
            recorded.pop("added", None)
    ledger.write_text(yaml.safe_dump(document))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == ["list_tasks", "create_note", "card_lookup", "ledger_read"]


# --- a narrow owner reconcile, and a check that sees a dropped patch -------


def _file_patcher(version: str, files: dict[str, str]) -> dict:
    """alpha-patcher with one patch file per entry, each a raw patch body."""
    spec = _patcher("alpha-patcher", [], version=version)
    spec["manifest"] = spec["manifest"].split("patches:")[0] + "patches:\n"
    spec["files"] = {}
    for name, body in files.items():
        spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/{name}\n"
        spec["files"][f"alpha_patcher/patches/{name}"] = body
    return spec


def _operator_agent(fleet) -> None:
    (fleet.ws / AGENT_YAML).write_text(
        _AGENT_MANIFEST.format(version="1.0.0", description="Hand made")
    )


def test_installing_a_patcher_never_retires_an_owner_whose_manifest_is_unreadable(
    fleet, capsys
) -> None:
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    (fleet.root / "omega-owner-1.0.0" / "omega_owner" / "genus-plugin.yaml").unlink()
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    report = fleet.sync_one("alpha-patcher")
    assert (fleet.ws / AGENT_YAML).is_file()
    assert not (fleet.ws / "docs" / "agents" / "retired" / f"{AGENT}.yaml").exists()
    assert fleet.tools() == [*BASE, "card_lookup"]
    assert any("omega-owner" in w for w in report.warnings)


def test_sync_check_reports_a_patch_an_upgrade_will_retire(fleet, capsys) -> None:
    _operator_agent(fleet)
    v1 = {
        "a.yaml": "install:\n  append:\n    tools_allowed:\n      - card_lookup\n",
        "b.yaml": "install:\n  append:\n    tools_allowed:\n      - log_contact\n",
    }
    fleet.put(_file_patcher("1.0.0", v1))
    fleet.sync_one("alpha-patcher")
    fleet.put(_file_patcher("2.0.0", {"a.yaml": v1["a.yaml"]}))
    capsys.readouterr()
    assert fleet.check() == 1
    assert "alpha-patcher" in capsys.readouterr().out
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    assert fleet.check() == 0


def test_a_sync_that_re_renders_the_owner_later_does_not_warn_it_is_unsynced(fleet, capsys) -> None:
    fleet.put(_owner("zeta-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_owner("zeta-owner", version="1.1.0", description="Watches the desk closely"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup", "log_contact"], version="2.0.0"))
    capsys.readouterr()
    assert fleet.sync_all() == 0
    out = capsys.readouterr().out
    assert "has not been synced yet" not in out, out
    assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]


# --- each waiting patch keeps its own state; replay follows the release -----


def _one_file(dist: str, body: str, *, target: str = AGENT, version: str = "1.0.0") -> dict:
    """*dist* with one patch file onto *target*, its body given raw."""
    spec = _patcher(dist, [], target=target, version=version)
    spec["files"] = {f"{dist.replace('-', '_')}/patches/agent.patch.yaml": body}
    return spec


def test_each_waiting_patch_keeps_its_own_state_through_removal(fleet) -> None:
    """Two patches wait for the agent; once it exists the first writes and the
    second is a no-op. An unchanged sync must not hand the first the second's
    'never ran' state, or removing the plugin would leave its tool behind."""
    fleet.put(
        _file_patcher(
            "1.0.0",
            {
                "a.yaml": "install:\n  append:\n    tools_allowed:\n      - card_lookup\n",
                "b.yaml": "install:\n  set:\n    delivery:\n      mode: none\n",
            },
        )
    )
    fleet.sync_one("alpha-patcher")  # both wait: the agent is not installed
    _operator_agent(fleet)
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    fleet.sync_one("alpha-patcher")  # unchanged
    assets.retire("alpha-patcher")
    assert fleet.tools() == BASE


def test_the_owner_does_not_replay_a_waiting_patch_the_installed_release_dropped(
    fleet, capsys
) -> None:
    fleet.put(_one_file("omega-patcher", "install:\n  delete:\n    - tools_allowed\n"))
    assert fleet.sync_all() == 0  # waiting: its agent is not installed
    fleet.put(
        _one_file(
            "omega-patcher",
            "install:\n  append:\n    tools_allowed:\n      - card_lookup\n",
            target="other-agent",
            version="2.0.0",
        )
    )
    fleet.put(_owner("alpha-owner"))  # sorts before the patcher
    assert fleet.sync_all() == 0, capsys.readouterr().out
    assert fleet.tools() == BASE


def test_reconciling_the_owner_keeps_a_patcher_discovery_cannot_see_yet(fleet) -> None:
    """An install into a plugin directory can be invisible to this process's
    metadata discovery; the patch it just wrote must survive the re-render."""
    fleet.put(_owner("omega-owner"))
    assert fleet.sync_all() == 0
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    declared = assets.declaration_from_distribution(fleet.dists["alpha-patcher"])
    fleet.drop("alpha-patcher")
    assets.apply(declared, "alpha-patcher", "1.0.0")
    assert fleet.tools() == [*BASE, "card_lookup"]


def test_an_upgrade_does_not_detach_what_a_patch_that_never_ran_declared(fleet) -> None:
    """A waiting patch never wrote its item; when the agent arrives already
    holding it and an upgrade drops the item, the agent keeps it."""
    deny = "install:\n  append:\n    tools_denied:\n      - {tool}\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": deny.format(tool="send_email")}))
    fleet.sync_one("alpha-patcher")  # waiting
    (fleet.ws / AGENT_YAML).write_text(
        _AGENT_MANIFEST.format(version="1.0.0", description="Hand made")
        + "tools_denied:\n  - send_email\n"
    )
    fleet.put(_file_patcher("2.0.0", {"a.yaml": deny.format(tool="web_fetch")}))
    fleet.sync_one("alpha-patcher")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert data["tools_denied"] == ["send_email", "web_fetch"]


# --- one prior history everywhere; disables and unreadable patches ---------


def test_a_changed_patch_does_not_take_a_siblings_waiting_state(fleet) -> None:
    """v1: both patches wait; then a writes and b (already so) stays waiting.
    v2 changes a's install so it writes nothing new; a must keep its own
    'took effect' state, so removal still takes its tool back."""
    a1 = "install:\n  append:\n    tools_allowed:\n      - card_lookup\n"
    b = "install:\n  set:\n    escalation:\n      channel: ops\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": a1, "b.yaml": b}))
    fleet.sync_one("alpha-patcher")  # both wait
    _operator_agent(fleet)
    path = fleet.ws / AGENT_YAML
    path.write_text(path.read_text() + "escalation:\n  channel: ops\n")
    fleet.sync_one("alpha-patcher")  # a writes; b changes nothing and stays waiting
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = [*BASE, "card_lookup", "log_contact"]  # the operator adds one
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    a2 = "install:\n  append:\n    tools_allowed:\n      - card_lookup\n      - log_contact\n"
    fleet.put(_file_patcher("2.0.0", {"a.yaml": a2, "b.yaml": b}))
    fleet.sync_one("alpha-patcher")  # a's new section changes nothing
    assets.retire("alpha-patcher")
    assert "card_lookup" not in fleet.tools()


def test_reinstalling_a_disabled_patcher_does_not_put_its_patch_back(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    assert fleet.disable("alpha-patcher") == 0
    assert fleet.sync_all() == 0
    assert fleet.tools() == BASE
    declared = assets.declaration_from_distribution(fleet.dists["alpha-patcher"])
    fleet.drop("alpha-patcher")  # reinstalled into the plugin directory, not yet discoverable
    assets.apply(declared, "alpha-patcher", "1.0.0")
    assert fleet.tools() == BASE


def test_an_upgrade_detaches_what_an_earlier_patch_actually_added(fleet) -> None:
    """Both files append card_lookup; the first wrote it, the second waited
    as a no-op. v2 keeps both files and drops the tool from both."""
    both = "install:\n  append:\n    tools_allowed:\n      - card_lookup\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": both, "b.yaml": both}))
    fleet.sync_one("alpha-patcher")  # both wait
    _operator_agent(fleet)
    fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    other = "install:\n  append:\n    tools_allowed:\n      - {tool}\n"
    fleet.put(
        _file_patcher(
            "2.0.0",
            {
                "a.yaml": other.format(tool="log_contact"),
                "b.yaml": other.format(tool="ledger_read"),
            },
        )
    )
    fleet.sync_one("alpha-patcher")
    assert "card_lookup" not in fleet.tools()
    assert fleet.check() == 0


def test_planning_an_upgrade_ignores_what_a_waiting_patch_declared(fleet, capsys) -> None:
    v1 = "install:\n  append:\n    requires_human_tags:\n      - review\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": v1}))
    fleet.sync_one("alpha-patcher")  # waiting
    _operator_agent(fleet)
    path = fleet.ws / AGENT_YAML
    path.write_text(path.read_text() + "requires_human_tags: review\n")
    v2 = "install:\n  set:\n    requires_human_tags: review\n"
    fleet.put(_file_patcher("2.0.0", {"a.yaml": v2}))
    capsys.readouterr()
    assert fleet.check() == 0
    fleet.sync_one("alpha-patcher")  # planning must not try to detach from the scalar
    assert yaml.safe_load(path.read_text())["requires_human_tags"] == "review"


def test_an_unreadable_waiting_patch_does_not_stop_the_owner_installing(fleet, capsys) -> None:
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0  # waiting
    patch_file = (
        fleet.root / "alpha-patcher-1.0.0" / "alpha_patcher" / "patches" / "agent.patch.yaml"
    )
    patch_file.write_bytes(b"install:\n  append:\n    tools_allowed: [\xff\xfe]\n")
    fleet.put(_owner("omega-owner"))
    fleet.sync_one("omega-owner")
    assert (fleet.ws / AGENT_YAML).is_file()
    assert fleet.tools() == BASE


# --- a patch's own effect, and the release's explicit lists, come first -----


def test_cleanup_for_a_sibling_never_marks_a_waiting_patch_as_applied(fleet) -> None:
    """Orion 4770437252: the escalation patch only ever matched the
    operator's value; cleaning up the other file's dropped tool must not
    make it 'applied', or a later release would delete the operator's key."""
    tool = "install:\n  append:\n    tools_allowed:\n      - {tool}\n"
    esc = "install:\n  set:\n    escalation:\n      channel: ops\nremove:\n  delete:\n    - escalation\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": tool.format(tool="card_lookup"), "b.yaml": esc}))
    fleet.sync_one("alpha-patcher")  # both wait
    _operator_agent(fleet)
    path = fleet.ws / AGENT_YAML
    path.write_text(path.read_text() + "escalation:\n  channel: ops\n")
    fleet.sync_one("alpha-patcher")  # a adds its tool; b matches the operator and stays waiting
    fleet.put(_file_patcher("2.0.0", {"b.yaml": esc, "a.yaml": tool.format(tool="log_contact")}))
    fleet.sync_one("alpha-patcher")
    assets.retire("alpha-patcher")  # b never took effect: its removal must not run
    assert yaml.safe_load(path.read_text())["escalation"] == {"channel": "ops"}


def test_a_release_that_sets_a_list_outright_keeps_every_item_it_sets(fleet) -> None:
    """Orion 4770437238: v2 replaces tools_denied outright; generated
    cleanup of what v1 appended must not take an item back out of it."""
    fleet.put(
        _file_patcher(
            "1.0.0",
            {
                "a.yaml": "install:\n  append:\n    tools_denied:\n      - web_fetch\n",
                "b.yaml": "install:\n  set:\n    plugin_note: v1\n",
            },
        )
    )
    _operator_agent(fleet)
    path = fleet.ws / AGENT_YAML
    path.write_text(path.read_text() + "tools_denied:\n  - send_email\n")
    fleet.sync_one("alpha-patcher")
    fleet.put(
        _file_patcher(
            "2.0.0",
            {
                "a.yaml": "install:\n  set:\n    tools_denied: [send_email, web_fetch, exec]\n",
                "b.yaml": "install:\n  set:\n    plugin_note: v1\n",
            },
        )
    )
    assert fleet.check() == 1
    fleet.sync_one("alpha-patcher")
    assert yaml.safe_load(path.read_text())["tools_denied"] == ["send_email", "web_fetch", "exec"]
    assert fleet.check() == 0


# --- property: generated patch histories -----------------------------------
#
# An operator-owned agent with the operator's own allowlist, denylist and
# escalation. One plugin ships 1-3 patch files over 2-3 releases: items
# appended, dropped and moved between files, lists set outright, a
# plugin-own key set and deleted on removal, and a no-op set of the
# operator's own escalation that deletes it on removal (it never took
# effect, so that must never run). Sometimes the first release waits for the
# agent. Then the plugin is removed.
#
# (a) The operator's own items and settings survive every upgrade and the
#     removal: nothing a patch did not add is ever detached or deleted.
# (b) plan, --check and apply agree: after every sync --check is clean, and
#     when --check is clean before a sync, the sync changes nothing.

import random  # noqa: E402

_OP_ALLOWED = ["list_tasks", "create_note"]
_OP_DENIED = ["send_email"]
_OP_ESCALATION = {"channel": "ops"}
_PLUGIN_ALLOWED = ["card_lookup", "log_contact", "ledger_read"]
_PLUGIN_DENIED = ["web_fetch", "exec"]


def _random_file(rng: random.Random) -> str:
    install: dict = {}
    remove: dict = {}
    allowed = rng.sample(_PLUGIN_ALLOWED + _OP_ALLOWED[:1], rng.randint(0, 2))
    if allowed:
        install.setdefault("append", {})["tools_allowed"] = allowed
    kind = rng.choice(["append", "set", "none"])
    if kind == "append":
        install.setdefault("append", {})["tools_denied"] = rng.sample(
            _PLUGIN_DENIED + _OP_DENIED, rng.randint(1, 2)
        )
    elif kind == "set":
        extra = rng.sample(_PLUGIN_DENIED, rng.randint(0, 2))
        install.setdefault("set", {})["tools_denied"] = [*_OP_DENIED, *extra]
    if rng.random() < 0.4:
        install.setdefault("set", {})["plugin_note"] = rng.choice(["a", "b"])
        remove.setdefault("delete", []).append("plugin_note")
    if rng.random() < 0.3:
        install.setdefault("set", {})["escalation"] = dict(_OP_ESCALATION)
        remove.setdefault("delete", []).append("escalation")
    if not install:
        install = {"set": {"plugin_note": "a"}}
    body = {"install": install}
    if remove:
        body["remove"] = remove
    return yaml.safe_dump(body, sort_keys=False)


def _releases(rng: random.Random) -> list[dict[str, str]]:
    names = ["a.yaml", "b.yaml", "c.yaml"]
    out = []
    for _ in range(rng.randint(2, 3)):
        files = rng.sample(names, rng.randint(1, 3))
        out.append({name: _random_file(rng) for name in files})
    return out


def _operator_items_survive(data: dict) -> None:
    allowed = data.get("tools_allowed") or []
    denied = data.get("tools_denied") or []
    assert all(t in allowed for t in _OP_ALLOWED), allowed
    assert all(t in denied for t in _OP_DENIED), denied
    assert data.get("escalation") == _OP_ESCALATION, data.get("escalation")


@pytest.mark.parametrize("seed", range(300))
def test_generated_patch_histories_keep_operator_settings_and_agree(fleet, seed) -> None:
    rng = random.Random(seed)
    releases = _releases(rng)
    path = fleet.ws / AGENT_YAML
    operator_manifest = (
        _AGENT_MANIFEST.format(version="1.0.0", description="Hand made")
        + "tools_denied:\n  - send_email\nescalation:\n  channel: ops\n"
    )
    waits = rng.random() < 0.4
    if not waits:
        path.write_text(operator_manifest)
    for number, files in enumerate(releases, start=1):
        fleet.put(_file_patcher(f"{number}.0.0", files))
        if path.is_file():
            clean_before = fleet.check() == 0
            before = yaml.safe_load(path.read_text())
        fleet.sync_one("alpha-patcher")
        if not path.is_file():
            path.write_text(operator_manifest)  # the operator makes the agent meanwhile
            continue
        data = yaml.safe_load(path.read_text())
        _operator_items_survive(data)
        assert fleet.check() == 0, (seed, number, releases)
        if clean_before:
            assert data == before, (seed, number, releases)
    assets.retire("alpha-patcher")
    _operator_items_survive(yaml.safe_load(path.read_text()))
