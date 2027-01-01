"""The ``assistant`` agent, on an instance that does not have it yet.

Private chats are part of the platform, and an instance set up before they were
has no such agent. So the engine installs the shipped one at startup, as
``genus agent install assistant`` would. One the instance has is left alone.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from robothor.assistant.keys import ASSISTANT_AGENT

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)


def ensure_assistant_agent(workspace: Path, manifest_dir: Path) -> bool:
    """Install the agent when it is missing. Whether it did; never raises. Blocking."""
    if (manifest_dir / f"{ASSISTANT_AGENT}.yaml").exists():
        return False
    try:
        from robothor.engine.config import load_all_manifests

        if any(m.get("id") == ASSISTANT_AGENT for m in load_all_manifests(manifest_dir)):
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
