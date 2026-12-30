"""``RecordRef``: how a view, an action and a chat message name one record."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from robothor.rooms.keys import canonical_uuid
from robothor.views.errors import InvalidView

REF_TYPES = (
    "person",
    "company",
    "task",
    "workspace",
    "decision",
    "agent",
    "run",
    "review_item",
)
#: Types whose id is not a UUID: an agent's slug, a decision's ``kind:id``.
_TEXT_IDS = {
    "agent": re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z"),
    "decision": re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z"),
}


@dataclass(frozen=True)
class RecordRef:
    type: str
    id: str

    def json(self) -> dict[str, str]:
        return {"type": self.type, "id": self.id}


def parse_id(ref_type: str, value: Any) -> str | None:
    """``value`` as an id of ``ref_type``, or None when it cannot be one."""
    pattern = _TEXT_IDS.get(ref_type)
    if pattern is None:
        return canonical_uuid(value)
    return value if isinstance(value, str) and pattern.match(value) else None


def parse_ref(value: Any) -> RecordRef:
    if not isinstance(value, dict) or set(value) != {"type", "id"}:
        raise InvalidView("a record is exactly {type, id}")
    ref_type = value["type"]
    if not isinstance(ref_type, str) or ref_type not in REF_TYPES:
        raise InvalidView(f"record type must be one of {', '.join(REF_TYPES)}")
    ref_id = parse_id(ref_type, value["id"])
    if ref_id is None:
        raise InvalidView(f"that is not a {ref_type.replace('_', ' ')} id")
    return RecordRef(ref_type, ref_id)
