"""The release tooling does not install the npm CLI.

semantic-release depends on @semantic-release/npm, which bundles the whole npm
CLI. A bundled copy cannot be patched from our lockfile, so each advisory in it
blocked CI until someone added an exception. Nothing here is published to npm.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_lockfile_has_no_npm_cli():
    packages = json.loads((ROOT / "package-lock.json").read_text())["packages"]
    assert "node_modules/npm" not in packages
    assert not [name for name in packages if name.startswith("node_modules/npm/")]


def test_the_release_config_does_not_use_the_npm_plugin():
    # The override replaces the plugin with a stand-in that throws when loaded.
    assert "@semantic-release/npm" not in (ROOT / ".releaserc.js").read_text()
