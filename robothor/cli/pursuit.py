"""CLI surface for persistent operator goals."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    import argparse


_Parser = TypeVar("_Parser", bound="argparse.ArgumentParser")


def _add_ceilings(command: argparse.ArgumentParser, *, allow_clear: bool = False) -> None:
    """Optional per-goal ceilings, on both `create` and `resume`.

    Goals are unbounded by default: omitting a ceiling on `create` means
    unlimited; omitting one on `resume` leaves it unchanged. ``--token-budget``
    is accepted for legacy compatibility and ignored.
    """
    command.add_argument(
        "--cost-budget-usd",
        type=float,
        help="Optional monetary spending cap in USD (omit for unlimited)",
    )
    command.add_argument("--max-attempts", type=int, help="Optional maximum number of runs")
    command.add_argument(
        "--deadline-seconds", type=int, help="Optional wall-clock deadline in seconds"
    )
    command.add_argument(
        "--token-budget",
        type=int,
        help="Deprecated (ignored; token budgets are not enforced)",
    )
    if allow_clear:
        command.add_argument(
            "--clear-cost-budget",
            action="store_true",
            help="Clear any monetary USD budget cap (make unlimited)",
        )


def add_parser(subparsers: argparse._SubParsersAction[_Parser]) -> None:
    parser = subparsers.add_parser("goals", help="Manage durable short- and long-term goal pursuit")
    parser.add_argument("--tenant")
    commands = parser.add_subparsers(dest="goals_command", required=True)
    commands.add_parser("list")
    for name in ("enable", "disable"):
        commands.add_parser(name)
    create = commands.add_parser("create")
    create.add_argument("objective")
    create.add_argument("--criterion", action="append", required=True)
    create.add_argument("--kind", choices=["short", "long"], default="short")
    create.add_argument("--mode", choices=["finite", "ongoing"], default="finite")
    create.add_argument("--parent-goal-id")
    _add_ceilings(create)
    create.add_argument("--review-seconds", type=int, default=86400)
    create.add_argument("--human-review", action="store_true")
    commands.add_parser("adopt").add_argument("legacy_task_id")
    for name in ("get", "pause", "resume", "cancel", "approve"):
        command = commands.add_parser(name)
        command.add_argument("goal_id")
        if name == "resume":
            _add_ceilings(command, allow_clear=True)
    reconcile = commands.add_parser(
        "reconcile",
        help="Clear recovery state and settle uncertain effects after operator review",
    )
    reconcile.add_argument("goal_id")
    reconcile.add_argument(
        "--note",
        default="Reconciled by operator via CLI",
        help="Audit note describing what was verified",
    )
    update = commands.add_parser("update", help="Apply a versioned GoalUpdate JSON object")
    update.add_argument("goal_id")
    update.add_argument("--file", required=True, help="JSON file, or - for stdin")


def cmd_goals(args: argparse.Namespace) -> int:
    import sys
    from pathlib import Path

    from robothor.constants import DEFAULT_TENANT
    from robothor.goals import store
    from robothor.goals.model import CreateGoal, GoalUpdate

    tenant = args.tenant or DEFAULT_TENANT
    actor = "operator:cli"
    try:
        command = args.goals_command
        if command == "list":
            result = {"goals": store.list_goals(tenant), "enabled": store.enabled(tenant)}
        elif command in {"enable", "disable"}:
            store.set_enabled(tenant, command == "enable", actor)
            result = {"enabled": command == "enable"}
        elif command == "create":
            result = store.create(
                tenant,
                CreateGoal(
                    objective=args.objective,
                    success_criteria=args.criterion,
                    kind=args.kind,
                    mode=args.mode,
                    parent_goal_id=args.parent_goal_id,
                    token_budget=args.token_budget,
                    cost_budget_usd=args.cost_budget_usd,
                    max_attempts=args.max_attempts,
                    deadline_seconds=args.deadline_seconds,
                    review_seconds=args.review_seconds,
                    human_review=args.human_review,
                ),
                actor,
            )
        elif command == "adopt":
            result = store.adopt(tenant, args.legacy_task_id, actor)
        elif command == "get":
            result = store.get(tenant, args.goal_id)
        else:
            if command == "update":
                raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text()
                change = GoalUpdate.model_validate_json(raw)
            else:
                goal = store.get(tenant, args.goal_id)
                action = "reconciled" if command == "reconcile" else command
                update_kwargs: dict[str, object] = {
                    "action": action,
                    "version": goal["version"],
                }
                if command == "reconcile":
                    update_kwargs["note"] = args.note
                if getattr(args, "clear_cost_budget", False):
                    update_kwargs["cost_budget_usd"] = None
                elif getattr(args, "cost_budget_usd", None) is not None:
                    update_kwargs["cost_budget_usd"] = args.cost_budget_usd
                if getattr(args, "max_attempts", None) is not None:
                    update_kwargs["max_attempts"] = args.max_attempts
                if getattr(args, "deadline_seconds", None) is not None:
                    update_kwargs["deadline_seconds"] = args.deadline_seconds
                change = GoalUpdate(**update_kwargs)  # type: ignore[arg-type]
            result = store.update(tenant, args.goal_id, change, actor, operator=True)
        print(json.dumps(result, default=str, indent=2))
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
