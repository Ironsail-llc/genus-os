"""The ``assistant`` agent, on an instance that does not have it yet.

Private chats are part of the platform, and an instance set up before they were
has no such agent. So the engine installs the shipped one at startup, as
``genus agent install assistant`` would. One the instance has is left alone.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from robothor.assistant.keys import ASSISTANT_AGENT

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

_ITS_ID = re.compile(rf"""^id:\s*["']?{ASSISTANT_AGENT}["']?\s*(#.*)?$""", re.MULTILINE)


def ensure_assistant_agent(workspace: Path, manifest_dir: Path) -> bool:
    """Install the agent when it is missing. Whether it did; never raises. Blocking."""
    if (manifest_dir / f"{ASSISTANT_AGENT}.yaml").exists():
        return False
    try:
        # Read as text: startup parses the manifests once, after this.
        if any(_ITS_ID.search(f.read_text("utf-8")) for f in manifest_dir.glob("*.yaml")):
            return False
        if manifest_dir.resolve() != (workspace / "docs" / "agents").resolve():
            raise ValueError("the manifests are not in the workspace")
        from robothor.templates.catalog import Catalog
        from robothor.templates.installer import install

        template = Catalog().find_template(ASSISTANT_AGENT)
        if template is None:
            raise FileNotFoundError("the template is not shipped here")
        install(
            str(template), auto_yes=True, repo_root=workspace, instance_dir=workspace / ".robothor"
        )
    except Exception as exc:  # noqa: BLE001 - the rest of the engine does not need it
        logger.warning(
            "Private chats will not answer: the assistant agent could not be installed (%s: %s)",
            type(exc).__name__,
            exc,
        )
        return False
    logger.info("Installed the shipped assistant agent")
    return True
