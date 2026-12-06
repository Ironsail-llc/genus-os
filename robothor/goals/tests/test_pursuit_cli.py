"""CLI tests for `genus goals` operator commands."""

from __future__ import annotations

import argparse
import json
from unittest.mock import patch

from robothor.cli.pursuit import add_parser, cmd_goals
from robothor.goals.model import GoalUpdate


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    add_parser(sub)
    return parser.parse_args(argv)


def test_reconcile_subcommand_parses_and_updates_with_default_and_custom_note(capsys):
    goal_id = "11111111-1111-4111-8111-111111111111"
    fake_goal = {"id": goal_id, "version": 4, "recovery_required": True, "status": "queued"}
    reconciled_goal = {**fake_goal, "version": 5, "recovery_required": False}

    args_default = _parse(["goals", "--tenant", "test-tenant", "reconcile", goal_id])
    with (
        patch("robothor.goals.store.get", return_value=fake_goal) as mock_get,
        patch("robothor.goals.store.update", return_value=reconciled_goal) as mock_update,
    ):
        rc = cmd_goals(args_default)

    assert rc == 0
    mock_get.assert_called_once_with("test-tenant", goal_id)
    _, _, change, actor = mock_update.call_args.args
    assert isinstance(change, GoalUpdate)
    assert change.action == "reconciled"
    assert change.version == 4
    assert change.note.strip()
    assert actor == "operator:cli"
    assert mock_update.call_args.kwargs == {"operator": True}
    out = json.loads(capsys.readouterr().out)
    assert out["recovery_required"] is False

    args_custom = _parse(
        [
            "goals",
            "--tenant",
            "test-tenant",
            "reconcile",
            goal_id,
            "--note",
            "Verified external state manually",
        ]
    )
    with (
        patch("robothor.goals.store.get", return_value=fake_goal),
        patch("robothor.goals.store.update", return_value=reconciled_goal) as mock_update2,
    ):
        rc2 = cmd_goals(args_custom)

    assert rc2 == 0
    assert mock_update2.call_args.args[2].note == "Verified external state manually"
