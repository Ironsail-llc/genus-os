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


# --- patch files matched by name, a narrow owner reconcile, pending removals -


def _file_patcher(version: str, files: dict[str, str]) -> dict:
    """alpha-patcher with one patch file per entry, each a raw patch body."""
    spec = _patcher("alpha-patcher", [], version=version)
    spec["manifest"] = spec["manifest"].split("patches:")[0] + "patches:\n"
    spec["files"] = {}
    for name, body in files.items():
        spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/{name}\n"
        spec["files"][f"alpha_patcher/patches/{name}"] = body
    return spec


_OPT_IN = "install:\n  append:\n    tools_opt_in:\n      - card_lookup\n"
_ESCALATION = (
    "install:\n  set:\n    escalation:\n      channel: ops\nremove:\n  delete:\n    - escalation\n"
)


def _operator_agent(fleet) -> None:
    (fleet.ws / AGENT_YAML).write_text(
        _AGENT_MANIFEST.format(version="1.0.0", description="Hand made")
    )


def test_dropping_the_first_of_two_patch_files_keeps_the_second_in_effect(fleet) -> None:
    _operator_agent(fleet)
    fleet.put(_file_patcher("1.0.0", {"a.yaml": _OPT_IN, "b.yaml": _ESCALATION}))
    fleet.sync_one("alpha-patcher")
    fleet.put(_file_patcher("2.0.0", {"b.yaml": _ESCALATION}))
    fleet.sync_one("alpha-patcher")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert data.get("escalation") == {"channel": "ops"}
    assert "card_lookup" not in (data.get("tools_opt_in") or [])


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


# --- retiring a dropped patch never takes what a surviving patch claims -----
#
# One plugin ships two patch files on an operator-owned agent; its next
# release drops R and keeps S. R's `remove:` (or the detach of what it
# appended) must not delete, overwrite or narrow anything S still claims,
# and must never leave the agent with a broader tool set. Each case names
# R's removal op x S's claim, and whether the key is the same, a parent or
# child, or a sibling.

_TABLE_AGENT = f"""\
id: {AGENT}
name: Desk Monitor
description: Hand made
version: "1.0.0"
department: custom
instruction_file: brain/agents/{AGENT}.md
tools_allowed:
  - list_tasks
  - create_note
delivery:
  mode: none
  channel: main
heartbeat:
  heartbeat_tools_allowed:
    - list_tasks
"""


def _y(text: str) -> str:
    return text.strip("\n") + "\n"


_RETIREMENT_TABLE = [
    # (id, R body, S body, check(data))
    (
        "delete-top-vs-append-item",  # Orion 4761635012: the file replacement
        _y("""
install:
  set:
    tools_allowed: [list_tasks, create_note]
remove:
  delete: [tools_allowed]
"""),
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        lambda d: d.get("tools_allowed") == ["list_tasks", "create_note", "card_lookup"],
    ),
    (
        "delete-top-vs-set-child",
        _y("""
install:
  set:
    delivery: {channel: ops}
remove:
  delete: [delivery]
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: (d.get("delivery") or {}).get("mode") == "announce",
    ),
    (
        "delete-child-vs-set-same-child",
        _y("""
install:
  set:
    delivery: {mode: announce}
remove:
  delete: [delivery.mode]
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: (d.get("delivery") or {}).get("mode") == "announce",
    ),
    (
        "delete-child-vs-set-sibling",  # independent: R's delete still runs
        _y("""
install:
  set:
    delivery: {channel: ops}
remove:
  delete: [delivery.channel]
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: d.get("delivery") == {"mode": "announce"},
    ),
    (
        "set-sibling-vs-set-sibling",  # Orion 4761635026
        _y("""
install:
  set:
    delivery: {channel: ops}
remove:
  set:
    delivery: {channel: main}
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: d.get("delivery") == {"mode": "announce", "channel": "main"},
    ),
    (
        "set-parent-vs-set-child",
        _y("""
install:
  set:
    delivery: {mode: announce, channel: ops}
remove:
  set:
    delivery: {mode: none, channel: main}
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: d.get("delivery") == {"mode": "announce", "channel": "main"},
    ),
    (
        "set-list-vs-append-item",
        _y("""
install:
  set:
    tools_allowed: [list_tasks, create_note, log_contact]
remove:
  set:
    tools_allowed: [list_tasks, create_note]
"""),
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        lambda d: "card_lookup" in (d.get("tools_allowed") or []),
    ),
    (
        "detach-item-vs-append-same-item",
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        lambda d: "card_lookup" in (d.get("tools_allowed") or []),
    ),
    (
        "detach-item-vs-set-whole-list",
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        _y("""
install:
  set:
    tools_allowed: [list_tasks, create_note, card_lookup]
"""),
        lambda d: d.get("tools_allowed") == ["list_tasks", "create_note", "card_lookup"],
    ),
    (
        "append-item-vs-detach-same-item",  # R's removal would re-add what S takes out
        _y("""
install:
  detach:
    tools_allowed: [create_note]
remove:
  append:
    tools_allowed: [create_note]
"""),
        _y("""
install:
  detach:
    tools_allowed: [create_note]
"""),
        lambda d: d.get("tools_allowed") == ["list_tasks"],
    ),
    (
        "set-top-vs-delete-same-key",  # R's removal would restore what S deletes
        _y("""
install:
  delete: [delivery]
remove:
  set:
    delivery: {mode: none, channel: main}
"""),
        _y("""
install:
  delete: [delivery]
"""),
        lambda d: "delivery" not in d,
    ),
]


_HB = "heartbeat_tools_allowed"
_RETIREMENT_TABLE += [
    (
        "delete-child-vs-set-parent-scalar",
        _y("""
install:
  set:
    delivery: {channel: ops}
remove:
  delete: [delivery.channel]
"""),
        _y("""
install:
  set:
    delivery: none
"""),
        lambda d: d.get("delivery") == "none",
    ),
    (
        "delete-list-vs-set-whole-list",
        _y("""
install:
  set:
    tools_allowed: [list_tasks, create_note, log_contact]
remove:
  delete: [tools_allowed]
"""),
        _y("""
install:
  set:
    tools_allowed: [list_tasks, card_lookup]
"""),
        lambda d: d.get("tools_allowed") == ["list_tasks", "card_lookup"],
    ),
    (
        "explicit-detach-vs-append-same-item",
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
remove:
  detach:
    tools_allowed: [card_lookup]
"""),
        _y("""
install:
  append:
    tools_allowed: [card_lookup]
"""),
        lambda d: "card_lookup" in d.get("tools_allowed"),
    ),
    (
        "append-item-vs-set-whole-list",  # R's removal would widen S's list
        _y("""
install:
  detach:
    tools_allowed: [create_note]
remove:
  append:
    tools_allowed: [create_note, log_contact]
"""),
        _y("""
install:
  set:
    tools_allowed: [list_tasks]
"""),
        lambda d: d.get("tools_allowed") == ["list_tasks"],
    ),
    (
        "set-scalar-over-mapping-vs-set-child",
        _y("""
install:
  set:
    delivery: {mode: announce}
remove:
  set:
    delivery: none
"""),
        _y("""
install:
  set:
    delivery: {mode: announce}
"""),
        lambda d: (d.get("delivery") or {}).get("mode") == "announce",
    ),
    (
        "set-nested-list-vs-append-nested-item",
        _y(f"""
install:
  set:
    heartbeat: {{{_HB}: [list_tasks, log_contact]}}
remove:
  set:
    heartbeat: {{{_HB}: [list_tasks]}}
"""),
        _y(f"""
install:
  append:
    heartbeat.{_HB}: [card_lookup]
"""),
        lambda d: d["heartbeat"][_HB] == ["list_tasks", "card_lookup"],
    ),
    (
        "delete-nested-list-vs-append-nested-item",
        _y(f"""
install:
  append:
    heartbeat.{_HB}: [log_contact]
remove:
  delete: [heartbeat.{_HB}]
"""),
        _y(f"""
install:
  append:
    heartbeat.{_HB}: [card_lookup]
"""),
        lambda d: "card_lookup" in (d.get("heartbeat") or {}).get(_HB, []),
    ),
    (
        "delete-parent-vs-append-nested-item",
        _y("""
install:
  set:
    heartbeat: {interval: 30}
remove:
  delete: [heartbeat]
"""),
        _y(f"""
install:
  append:
    heartbeat.{_HB}: [card_lookup]
"""),
        lambda d: d["heartbeat"] == {_HB: ["list_tasks", "card_lookup"]},
    ),
]


@pytest.mark.parametrize(
    ("r_body", "s_body", "check"),
    [case[1:] for case in _RETIREMENT_TABLE],
    ids=[case[0] for case in _RETIREMENT_TABLE],
)
def test_retiring_a_dropped_patch_leaves_what_a_surviving_patch_claims(
    fleet, r_body, s_body, check
) -> None:
    (fleet.ws / AGENT_YAML).write_text(_TABLE_AGENT)
    fleet.put(_file_patcher("1.0.0", {"r.yaml": r_body, "s.yaml": s_body}))
    fleet.sync_one("alpha-patcher")
    fleet.put(_file_patcher("2.0.0", {"s.yaml": s_body}))
    fleet.sync_one("alpha-patcher")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert data.get("tools_allowed"), "the agent must never lose its allowlist"
    assert check(data), {k: data.get(k) for k in ("tools_allowed", "delivery")}
    assert fleet.check() == 0


def test_a_ledger_without_file_names_pairs_each_patch_with_its_own_record(fleet) -> None:
    """An older ledger has no ``file``; the surviving patch takes the record
    whose recorded ``install`` is its own, so the dropped one is retired."""
    _operator_agent(fleet)
    a = _y("""
install:
  set:
    escalation: {channel: ops}
remove:
  delete: [escalation]
""")
    b = "install:\n  append:\n    tools_allowed:\n      - card_lookup\n"
    fleet.put(_file_patcher("1.0.0", {"a.yaml": a, "b.yaml": b}))
    fleet.sync_one("alpha-patcher")
    ledger = fleet.ws / ".robothor" / "plugin-assets.yaml"
    document = yaml.safe_load(ledger.read_text())
    for entry in (document.get("plugins") or document).values():
        for recorded in (entry.get("patches") if isinstance(entry, dict) else None) or []:
            recorded.pop("file", None)
    ledger.write_text(yaml.safe_dump(document))
    fleet.put(_file_patcher("2.0.0", {"b.yaml": b}))
    fleet.sync_one("alpha-patcher")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert "escalation" not in data
    assert data["tools_allowed"] == [*BASE, "card_lookup"]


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
