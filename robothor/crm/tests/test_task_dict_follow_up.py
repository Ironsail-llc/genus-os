"""``task_to_dict`` returns the task's follow-up time as ``followUpAt``.

The run finalizer reads it through ``get_task`` to decide whether a completed
run leaves the task open.
"""

from datetime import UTC, datetime

from robothor.crm.models import task_to_dict

NOW = datetime(2024, 6, 15, 12, 0, 0, tzinfo=UTC)


def test_follow_up_time_is_returned():
    row = {"id": "t", "follow_up_at": NOW, "updated_at": None, "created_at": None}
    assert task_to_dict(row)["followUpAt"] == NOW.isoformat()


def test_no_follow_up_time_is_none():
    row = {"id": "t", "updated_at": None, "created_at": None}
    assert task_to_dict(row)["followUpAt"] is None
