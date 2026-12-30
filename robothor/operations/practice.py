"""Practice mode: a proposal a plugin records to be watched, not decided.

A plugin that is learning a job can run in practice mode. It proposes what it
*would* have done, so people can compare that with what they did, and nobody is
asked to approve anything. Such a proposal is activity. It is never listed as a
decision, never counted, never reminded about, and a person cannot approve it.

The rule names no plugin. A payload is practice when it is an **envelope** that
says so, all of:

- ``mode`` is exactly the string ``"observe"``;
- ``plugin`` is a non-empty string;
- it has a ``payload`` key (the proposal the envelope wraps).

A payload with ``mode`` alone is somebody's data, not an envelope, and stays a
decision: hiding a real decision is the worse mistake. Plugin authors:
``docs/PLUGINS.md``, "Practice mode".
"""

from __future__ import annotations

from typing import Any

__all__ = ["ENVELOPE_SQL", "PRACTICE_MODE", "PRACTICE_SQL", "is_envelope", "is_practice"]

PRACTICE_MODE = "observe"

#: The same rules in SQL, over ``operation_actions a``. Never NULL.
ENVELOPE_SQL = (
    "COALESCE(jsonb_typeof(a.payload) = 'object' "
    "AND jsonb_typeof(a.payload->'plugin') = 'string' AND btrim(a.payload->>'plugin') <> '' "
    "AND a.payload ? 'payload', false)"
)
#: The containment test stands alone so that the partial index of migration 210
#: (``idx_operation_actions_practice``) answers it: practice rows are few among
#: every action a tenant ever proposed.
PRACTICE_SQL = f"""(a.payload @> '{{"mode": "{PRACTICE_MODE}"}}'::jsonb AND {ENVELOPE_SQL})"""


def is_envelope(payload: Any) -> bool:
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("plugin"), str)
        and bool(payload["plugin"].strip())
        and "payload" in payload
    )


def is_practice(payload: Any) -> bool:
    return is_envelope(payload) and payload.get("mode") == PRACTICE_MODE
