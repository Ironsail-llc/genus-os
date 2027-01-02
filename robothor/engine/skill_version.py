"""Identify the skill bodies used by a completed step without retaining the text."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from robothor.engine.skills import SkillDefinition


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def lookup_key(tenant: str, agent: str, name: str, *, view: bool) -> str:
    parts = [tenant, agent, name]
    return _digest([*parts, "skill_view"] if view else parts)


def receipt(
    tenant: str, agent: str, name: str, catalog: dict[str, SkillDefinition], *, view: bool = False
) -> str | None:
    """No invocation arguments, rendered text or mutable usage counters in the receipt."""
    from robothor.engine.config import file_identity

    if not tenant or not agent or name not in catalog:
        return None
    versions = []
    try:
        # Viewing shows a definition. Invocation also includes prerequisite bodies.
        sources = (name,) if view else (name, *catalog[name].depends_on)
        for key in sources:
            definition = catalog.get(key)
            if definition is None:
                return None
            version = file_identity(Path(definition.path))
            if version is None:
                return None
            # A concurrent replacement cannot validate a different body from
            # the one just used. An identical restore has a new file identity.
            versions.append((asdict(definition), version))
        return f"i:{lookup_key(tenant, agent, name, view=view)}:{_digest(versions)}"
    except (TypeError, ValueError, OSError, RecursionError):
        return None
