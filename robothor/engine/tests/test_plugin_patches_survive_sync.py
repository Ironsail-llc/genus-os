"""A plugin's patch onto another plugin's agent survives that agent's re-render.

One plugin (the *owner*) ships an agent; another (a *patcher*) appends tools
to it through ``patches:``. Sync applies plugins in name order, and the owner
re-renders its agent from its template whenever the file on disk differs from
the render -- which a patched agent always does. Before this fix the owner's
render dropped every foreign patch, so an owner that sorted after its patcher
lost the patch on every sync, and reinstalling the patcher alone did not help
(the same sync re-ran the owner after it).

What is pinned here: once the agent exists, after any sync, install or upgrade
-- of one plugin or of all of them, in either name order -- every installed,
enabled patcher's patch is in effect, in name order; a patch the owner's
render refuses fails strict sync; removal still detaches only what the remover
added; ``genus plugin sync --check`` reports a patch a sync would still write;
and an agent no plugin patches is written byte for byte as before. A patch
whose agent does not exist yet, and upgrade and removal bookkeeping, behave as
before this change.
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


def _owner_installed(fleet: Fleet, owner: str, **kwargs) -> None:
    """The owner plugin installed and synced, so its agent exists."""
    fleet.put(_owner(owner, **kwargs))
    assert fleet.sync_all() == 0


@pytest.mark.parametrize(
    ("owner", "patcher"),
    [("alpha-owner", "omega-patcher"), ("omega-owner", "alpha-patcher")],
    ids=["owner-sorts-first", "owner-sorts-last"],
)
def test_every_sync_keeps_the_patch_in_either_name_order(fleet, capsys, owner, patcher) -> None:
    _owner_installed(fleet, owner)
    fleet.put(_patcher(patcher, ["card_lookup", "log_contact"]))
    for _ in range(3):
        assert fleet.sync_all() == 0, capsys.readouterr().err
        assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]


def test_a_second_sync_writes_nothing_when_the_patch_is_in_place(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    manifest = fleet.ws / AGENT_YAML
    before = (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    capsys.readouterr()
    assert fleet.sync_all() == 0
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before
    assert f"agent    {AGENT}" not in capsys.readouterr().out


def test_upgrading_the_owner_alone_keeps_the_patch_and_takes_the_new_release(fleet) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.put(_owner("omega-owner", version="1.1.0", description="Watches the desk closely"))
    fleet.sync_one("omega-owner")
    data = yaml.safe_load((fleet.ws / AGENT_YAML).read_text())
    assert data["description"] == "Watches the desk closely"
    assert data["tools_allowed"] == [*BASE, "card_lookup"]


def test_reinstalling_the_patcher_alone_restores_a_lost_patch(fleet) -> None:
    _owner_installed(fleet, "omega-owner")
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
    _owner_installed(fleet, "middle-owner")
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
    _owner_installed(fleet, "middle-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0
    assets.retire("alpha-patcher")
    fleet.drop("alpha-patcher")
    assert fleet.tools() == [*BASE, "ledger_read"]
    assert fleet.sync_all() == 0  # the owner's re-render does not bring it back
    fleet.sync_one("middle-owner")
    assert fleet.tools() == [*BASE, "ledger_read"]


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


# --- order: the owner's re-render decides it, whoever installs last ---------


def test_installing_an_earlier_sorting_patcher_last_keeps_name_order(fleet, capsys) -> None:
    _owner_installed(fleet, "middle-owner")
    fleet.put(_patcher("omega-patcher", ["ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")  # what `genus plugin install alpha-patcher` writes
    assert fleet.tools() == [*BASE, "card_lookup", "ledger_read"]


def test_installing_a_patcher_last_leaves_items_the_owner_ships_in_place(fleet, capsys) -> None:
    """An item a later plugin only upserted (the owner already ships it) keeps
    its place; only what plugins added moves into name order."""
    _owner_installed(fleet, "middle-owner")
    fleet.put(_patcher("omega-patcher", ["list_tasks", "ledger_read"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    fleet.sync_one("alpha-patcher")
    expected = ["list_tasks", "create_note", "card_lookup", "ledger_read"]
    assert fleet.tools() == expected
    fleet.sync_one("middle-owner")  # the owner's replay agrees
    assert fleet.tools() == expected


def test_an_owner_that_starts_shipping_a_patched_item_settles_and_checks_clean(
    fleet, capsys
) -> None:
    """omega added ``ledger_read``; the owner's next release ships it itself.
    Installing an earlier-sorting patcher then gives the owner's replay order,
    a second sync writes nothing, and the check passes."""
    _owner_installed(fleet, "middle-owner")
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


def test_installing_a_patcher_never_retires_an_owner_whose_manifest_is_unreadable(
    fleet, capsys
) -> None:
    _owner_installed(fleet, "omega-owner")
    (fleet.root / "omega-owner-1.0.0" / "omega_owner" / "genus-plugin.yaml").unlink()
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    report = fleet.sync_one("alpha-patcher")
    assert (fleet.ws / AGENT_YAML).is_file()
    assert not (fleet.ws / "docs" / "agents" / "retired" / f"{AGENT}.yaml").exists()
    assert fleet.tools() == [*BASE, "card_lookup"]
    assert any("omega-owner" in w for w in report.warnings)


def test_a_sync_that_re_renders_the_owner_later_does_not_warn_it_is_unsynced(fleet, capsys) -> None:
    _owner_installed(fleet, "zeta-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    fleet.put(_owner("zeta-owner", version="1.1.0", description="Watches the desk closely"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup", "log_contact"], version="2.0.0"))
    capsys.readouterr()
    assert fleet.sync_all() == 0
    out = capsys.readouterr().out
    assert "has not been synced yet" not in out, out
    assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]


def test_reconciling_the_owner_keeps_a_patcher_discovery_cannot_see_yet(fleet) -> None:
    """An install into a plugin directory can be invisible to this process's
    metadata discovery; the patch it just wrote must survive the re-render."""
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    declared = assets.declaration_from_distribution(fleet.dists["alpha-patcher"])
    fleet.drop("alpha-patcher")
    assets.apply(declared, "alpha-patcher", "1.0.0")
    assert fleet.tools() == [*BASE, "card_lookup"]


# --- the loader's gate: disabled and removed patchers -----------------------


def test_the_owner_does_not_replay_a_disabled_patchers_patch(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    assert fleet.disable("alpha-patcher") == 0
    fleet.put(_owner("omega-owner", version="1.1.0", description="Watches the desk closely"))
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == BASE


def test_the_owner_does_not_replay_a_patch_whose_plugin_is_gone(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.drop("alpha-patcher")
    fleet.put(_owner("omega-owner", version="1.1.0", description="Watches the desk closely"))
    fleet.sync_all()
    assert fleet.tools() == BASE


def test_reinstalling_a_disabled_patcher_does_not_put_its_patch_back(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    assert fleet.disable("alpha-patcher") == 0
    assert fleet.sync_all() == 0
    assert fleet.tools() == BASE
    declared = assets.declaration_from_distribution(fleet.dists["alpha-patcher"])
    fleet.drop("alpha-patcher")  # reinstalled into the plugin directory, not yet discoverable
    assets.apply(declared, "alpha-patcher", "1.0.0")
    assert fleet.tools() == BASE


# --- strict sync: a patch the owner's render refuses ------------------------


@pytest.mark.parametrize(
    ("owner", "patcher"),
    [("alpha-owner", "omega-patcher"), ("omega-owner", "alpha-patcher")],
    ids=["owner-sorts-first", "owner-sorts-last"],
)
def test_a_refused_patch_fails_strict_sync_in_either_name_order(
    fleet, capsys, owner, patcher
) -> None:
    """The owner's next release drops the allowlist the patch appends to: the
    append is refused, and strict sync says so whichever plugin a sync reaches
    first."""
    _owner_installed(fleet, owner)
    fleet.put(_patcher(patcher, ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.put(_owner(owner, version="1.1.0", allowlist=False))
    assert fleet.sync_all() == 3
    assert "tools_allowed" not in yaml.safe_load((fleet.ws / AGENT_YAML).read_text())


def test_a_refusal_for_a_patch_the_upgrade_dropped_does_not_fail_strict_sync(fleet, capsys) -> None:
    _owner_installed(fleet, "alpha-owner")
    fleet.put(_patcher("omega-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    fleet.put(_owner("alpha-owner", version="1.1.0", allowlist=False))
    fleet.put(_patcher("omega-patcher", ["card_lookup"], target="other-agent", version="2.0.0"))
    assert fleet.sync_all() == 0, capsys.readouterr().out
    assert "tools_allowed" not in yaml.safe_load((fleet.ws / AGENT_YAML).read_text())


# --- sync --check -----------------------------------------------------------


def test_sync_check_reports_a_missing_patch_and_changes_nothing(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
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


def test_sync_check_reports_an_installed_patch_that_was_never_synced(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))  # on the path, not yet synced
    capsys.readouterr()
    assert fleet.check() == 1
    out = capsys.readouterr().out
    assert "alpha-patcher" in out and "out of sync" in out


def test_sync_check_reports_list_items_out_of_name_order(fleet, capsys) -> None:
    _owner_installed(fleet, "middle-owner")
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
    _owner_installed(fleet, "omega-owner")
    fleet.put(spec)
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == [*BASE, "card_lookup", "log_contact"]
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out


def test_sync_check_errors_when_an_installed_manifest_cannot_be_read(fleet, capsys) -> None:
    _owner_installed(fleet, "omega-owner")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    assert fleet.sync_all() == 0
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["tools_allowed"] = list(BASE)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    (fleet.root / "alpha-patcher-1.0.0" / "alpha_patcher" / "genus-plugin.yaml").unlink()
    assert fleet.check() == 2


def test_sync_check_passes_after_sync_when_a_plugin_re_appends_an_owner_item(fleet, capsys) -> None:
    """Two patch files: the first appends a new tool, the second one the owner
    already ships. Apply's own steps move that item; the owner's re-render puts
    it back. The check compares what the sync leaves, so it is clean."""
    spec = _patcher("alpha-patcher", ["card_lookup"])
    spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/second.patch.yaml\n"
    spec["files"]["alpha_patcher/patches/second.patch.yaml"] = (
        "install:\n  append:\n    tools_allowed:\n      - list_tasks\n"
    )
    _owner_installed(fleet, "omega-owner")
    fleet.put(spec)
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == [*BASE, "card_lookup"]
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out


def test_an_owner_patch_file_that_cannot_be_read_does_not_abort_a_patcher_install(
    fleet, capsys
) -> None:
    owner = _owner("omega-owner")
    owner["manifest"] = owner["manifest"].replace("contract_version: 1", "contract_version: 2")
    owner["manifest"] += "patches:\n  - agent: other-agent\n    file: patches/other.patch.yaml\n"
    owner["files"]["omega_owner/patches/other.patch.yaml"] = "install:\n  set:\n    note: a\n"
    fleet.put(owner)
    assert fleet.sync_all() == 0, capsys.readouterr().err
    unreadable = fleet.root / "omega-owner-1.0.0" / "omega_owner" / "patches" / "other.patch.yaml"
    unreadable.write_bytes(b"install:\n  set:\n    note: \xff\xfe\n")
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    report = fleet.sync_one("alpha-patcher")
    assert fleet.tools() == [*BASE, "card_lookup"]
    assert any("omega-owner" in w for w in report.warnings)


def _re_appender() -> dict:
    """One plugin, two patch files on the agent: the first appends a new tool,
    the second one the owner already ships."""
    spec = _patcher("alpha-patcher", ["card_lookup"])
    spec["manifest"] += f"  - agent: {AGENT}\n    file: patches/second.patch.yaml\n"
    spec["files"]["alpha_patcher/patches/second.patch.yaml"] = (
        "install:\n  append:\n    tools_allowed:\n      - list_tasks\n"
    )
    return spec



def test_sync_check_reports_a_list_a_patch_sets_outright_in_another_order(fleet, capsys) -> None:
    """A patch that sets a whole list decides its order (a fallback list is
    tried first to last), so the check compares that list's order exactly."""
    spec = _patcher("alpha-patcher", [])
    spec["files"]["alpha_patcher/patches/agent.patch.yaml"] = (
        "install:\n  set:\n    model:\n      fallbacks:\n        - model-b\n        - model-a\n"
    )
    _owner_installed(fleet, "omega-owner")
    fleet.put(spec)
    assert fleet.sync_all() == 0, capsys.readouterr().err
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    assert data["model"]["fallbacks"] == ["model-b", "model-a"]
    data["model"]["fallbacks"] = ["model-a", "model-b"]
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    capsys.readouterr()
    assert fleet.check() == 1, capsys.readouterr().out
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert yaml.safe_load(path.read_text())["model"]["fallbacks"] == ["model-b", "model-a"]
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out


def test_sync_check_on_a_fresh_workspace_writes_nothing(fleet, capsys) -> None:
    fleet.put(_owner("omega-owner"))
    fleet.put(_patcher("alpha-patcher", ["card_lookup"]))
    before = sorted(p.relative_to(fleet.ws) for p in fleet.ws.rglob("*"))
    fleet.check()
    assert sorted(p.relative_to(fleet.ws) for p in fleet.ws.rglob("*")) == before
    assert not (fleet.ws / ".robothor").exists()


def _operator_edits_the_agent(fleet: Fleet) -> None:
    path = fleet.ws / AGENT_YAML
    data = yaml.safe_load(path.read_text())
    data["description"] = "Edited by the operator"
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.mark.parametrize(
    "owner_state",
    [
        pytest.param(lambda fleet: fleet.disable("omega-owner"), id="owner-disabled"),
        pytest.param(_operator_edits_the_agent, id="agent-edited"),
    ],
)
def test_sync_check_reports_a_reorder_when_the_owner_will_not_re_render(
    fleet, capsys, owner_state
) -> None:
    """Nothing re-renders a disabled owner's agent, or one the operator edited,
    so the order apply's own steps leave is what a sync writes: the check
    compares that order exactly."""
    _owner_installed(fleet, "omega-owner")
    fleet.put(_re_appender())
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == [*BASE, "card_lookup"]
    owner_state(fleet)
    capsys.readouterr()
    assert fleet.check() == 1, capsys.readouterr().out
    assert fleet.sync_all() == 0, capsys.readouterr().err
    assert fleet.tools() == ["create_note", "card_lookup", "list_tasks"]
    capsys.readouterr()
    assert fleet.check() == 0, capsys.readouterr().out
