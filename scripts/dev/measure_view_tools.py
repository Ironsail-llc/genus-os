#!/usr/bin/env python3
"""How well a real model draws views: 20 everyday requests, scored by the rows.

``--saving 3`` adds three rounds of saving, sharing and renaming a view, scored
by what the database then holds.

    ROBOTHOR_DB_NAME=robothor_test python scripts/dev/measure_view_tools.py \
        --base-url http://127.0.0.1:11434/v1 --model gpt-oss:120b

It writes made-up records under a tenant of its own (test databases only), gives
the model the main agent's real tool schemas and canvas prompt, runs the real
view and search handlers, and reads the drawn view back as the person. A
request passes when the drawn view holds the right rows, in the right component,
with the columns and order that were asked for. Not for CI: it needs a model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

if TYPE_CHECKING:
    from collections.abc import Callable

NOW = datetime.now(UTC)
VIEW_CALLS = ("view_show", "view_update", "view_read", "view_save")
#: Tools that run for real. Any other says it is not available.
REAL = {*VIEW_CALLS, "view_list", "search_records", "list_my_tasks", "get_task"}
AGENTS = [
    ("mail-helper", "Mail helper", "Support", 3),
    ("report-writer", "Report writer", "Finance", 0),
    ("lead-finder", "Lead finder", "Sales", 1),
    ("night-watch", "Night watch", "Operations", 0),
]
COMPANIES = [
    ("Example Company 2", "Bergen", 40),
    ("Example Company 21", "Oslo", 120),
    ("Example Company 7", "Oslo", 15),
    ("Example Company 8", "Oslo", 300),
    ("Example Company 9", "Paris", 60),
]
TITLES = ("Nurse", "Creator", "Manager", "Accountant", "Engineer")
FIRST = ("Ada", "Ben", "Cleo", "Dana", "Eli", "Fay", "Gus", "Hana", "Ivo", "June")
LAST = ("Stone", "Vale", "Reed", "Marsh", "Holt", "Birch", "Lake")
PEOPLE = [
    {
        "name": f"{FIRST[i % 10]} {LAST[(i * 3) % 7]}",
        "last": LAST[(i * 3) % 7],
        "job": TITLES[(i // 5 + i) % 5],
        "company": COMPANIES[i % 5][0],
        "dnc": i % 9 == 0,
    }
    for i in range(30)
]
STATUSES = ("TODO", "IN_PROGRESS", "REVIEW", "DONE")
PRIORITIES = ("low", "normal", "high", "urgent")
TASKS = [
    {
        "title": f"Task {i:02d}",
        "status": STATUSES[i % 4],
        "priority": PRIORITIES[(i // 4) % 4],
        # Half are due: some past, some this week, some later. None on a border.
        "due": None if i % 2 else (-20, -3, 2, 4, 30)[i % 5],
        "done": (5, 12, 20, 33, 47, 90)[i // 4] if i % 4 == 3 else None,
        "needs": i % 7 == 1 and i % 4 != 3,
    }
    for i in range(24)
]
ROOMS = [("Weekly sales", False), ("Hiring", True), ("Launch plan", True), ("Support", False)]


def seed(tenant: str) -> str:
    """The made-up company; the id of its owner."""
    from robothor.db.connection import get_connection
    from robothor.rooms.access import room_session_key

    owner = str(uuid.uuid4())
    with get_connection() as conn, conn.cursor() as cur:

        def insert(table: str, **values: Any) -> str:
            row = {"id": str(uuid.uuid4()), "tenant_id": tenant, **values}
            if table == "agent_schedules":
                del row["id"]
            cur.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",  # noqa: S608
                tuple(row.values()),
            )
            return str(row.get("id", ""))

        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,))
        insert(
            "user_accounts", id=owner, email=f"owner@{tenant}.example",
            display_name="Sam Owner", role="owner",
        )  # fmt: skip
        firms = {
            name: insert(
                "crm_companies", name=name, address_city=city, employees=size,
                domain_name=f"{name.lower().replace(' ', '-')}.example",
            )
            for name, city, size in COMPANIES
        }  # fmt: skip
        for i, p in enumerate(PEOPLE):
            first, last = p["name"].split(" ")
            insert(
                "crm_people", first_name=first, last_name=last, job_title=p["job"],
                company_id=firms[p["company"]], do_not_contact=p["dnc"], phone=f"555-01{i:02d}",
                email=f"{first}.{last}{i}@mail.example".lower(),
            )  # fmt: skip
        for t in TASKS:
            insert(
                "crm_tasks", title=t["title"], status=t["status"], priority=t["priority"],
                due_at=None if t["due"] is None else NOW + timedelta(days=t["due"]),
                resolved_at=None if t["done"] is None else NOW - timedelta(days=t["done"]),
                requires_human=t["needs"], assigned_to_agent="mail-helper",
                question_for_operator="Go ahead?" if t["needs"] else None,
            )  # fmt: skip
        for title, paused in ROOMS:
            room = str(uuid.uuid4())
            insert(
                "rooms", id=room, kind="report", title=title, agent_id="main", paused=paused,
                session_key=room_session_key("main", room), created_by=owner, last_activity_at=NOW,
            )  # fmt: skip
        for agent, _, _, failures in AGENTS:
            insert(
                "agent_schedules", agent_id=agent, cron_expr="0 8 * * *",
                last_run_at=NOW - timedelta(hours=3), next_run_at=NOW + timedelta(hours=9),
                last_status="failed" if failures else "completed",
            )  # fmt: skip
            for n in range(failures + 4):
                insert(
                    "agent_runs", agent_id=agent, trigger_type="cron",
                    status="failed" if n < failures else "completed",
                    started_at=NOW - timedelta(hours=5 + n * 7), duration_ms=1000 * (n + 1),
                )  # fmt: skip
        conn.commit()
    return owner


# ─── what a right answer holds ───────────────────────────────────────────


def tasks(test: Callable[[dict[str, Any]], bool]) -> set[str]:
    return {t["title"] for t in TASKS if test(t)}


def people(test: Callable[[dict[str, Any]], bool]) -> set[str]:
    return {p["name"] for p in PEOPLE if test(p)}


def counted(rows: list[Any]) -> dict[str, float]:
    return {str(k): float(rows.count(k)) for k in set(rows)}


def is_open(t: dict[str, Any]) -> bool:
    return t["status"] != "DONE"


def week(t: dict[str, Any]) -> bool:
    return t["due"] in (2, 4)


def important(t: dict[str, Any]) -> bool:
    return is_open(t) and t["priority"] in ("high", "urgent")


def at_21(p: dict[str, Any]) -> bool:
    return p["company"] == "Example Company 21"


def makers(p: dict[str, Any]) -> bool:
    return at_21(p) and p["job"] in ("Nurse", "Creator")


TABLE = ("render_data_table",)
CHART = ("render_bar_chart", "render_pie_chart", "render_line_chart")
#: Each conversation is a list of ``(request, what one block must be)``.
CONVERSATIONS: list[list[tuple[str, dict[str, Any]]]] = [
    [
        (
            "Show me open tasks as a board by status.",
            {"in": ("render_task_board",), "rows": tasks(is_open)},
        ),
        (
            "Only the high and urgent ones.",
            {"in": ("render_task_board",), "rows": tasks(important)},
        ),
        (
            "Put the owner and the due date on the cards.",
            {
                "in": ("render_task_board",),
                "rows": tasks(important),
                "columns": {"owner", "due_at"},
            },
        ),
    ],
    [
        (
            "Show me the people who work at Example Company 21 in a table.",
            {"in": TABLE, "rows": people(at_21)},
        ),
        (
            "Only the ones with the job title Nurse or Creator.",
            {"in": TABLE, "rows": people(makers)},
        ),
        (
            "Add their phone numbers and sort by last name.",
            {
                "in": TABLE,
                "rows": people(makers),
                "columns": {"phone"},
                "sort": ("last_name", "asc"),
            },
        ),
    ],
    [
        (
            "How many people do we have at each company? Draw a chart.",
            {"in": CHART, "values": counted([p["company"] for p in PEOPLE])},
        )
    ],
    [
        (
            "How many open tasks are overdue? Just show me the number.",
            {
                "in": ("render_metric_card",),
                "total": len(tasks(lambda t: is_open(t) and (t["due"] or 0) < 0)),
            },
        )
    ],
    [
        (
            "List our companies in Oslo, the ones with the most employees first.",
            {
                "in": TABLE,
                "rows": {n for n, city, _ in COMPANIES if city == "Oslo"},
                "sort": ("employees", "desc"),
            },
        ),
        (
            "Show their websites too.",
            {
                "in": TABLE,
                "rows": {n for n, city, _ in COMPANIES if city == "Oslo"},
                "columns": {"domain"},
            },
        ),
    ],
    [
        (
            "Open the record of Dana Reed.",
            {"in": ("render_record",), "rows": {"Dana Reed"}},
        )
    ],
    [
        (
            "Chart how many tasks we finished per week over the last 60 days.",
            {
                "in": ("render_line_chart", "render_bar_chart"),
                "bucket": "week",
                "sum": len(tasks(lambda t: (t["done"] or 99) <= 60)),
            },
        )
    ],
    [
        (
            "Which agents had failures this week?",
            {"in": TABLE, "rows": {name for _, name, _, failed in AGENTS if failed}},
        ),
        (
            "Add their department and model.",
            {
                "in": TABLE,
                "rows": {name for _, name, _, failed in AGENTS if failed},
                "columns": {"department", "model"},
            },
        ),
    ],
    [
        (
            "Show me the workspaces that are paused.",
            {"in": TABLE, "rows": {title for title, paused in ROOMS if paused}},
        )
    ],
    [
        (
            "Which tasks are due in the next 7 days? Soonest first.",
            {"in": TABLE, "rows": tasks(week), "sort": ("due_at", "asc")},
        ),
        (
            "Add a pie chart of them by priority.",
            {
                "in": ("render_pie_chart",),
                "values": counted([t["priority"] for t in TASKS if week(t)]),
                "kept": True,
            },
        ),
    ],
    [
        (
            "Show the people we must not contact, with their email and phone.",
            {"in": TABLE, "rows": people(lambda p: p["dnc"]), "columns": {"email", "phone"}},
        )
    ],
    [
        (
            "Show the last 3 agent runs that failed.",
            {"in": TABLE, "count": 3, "column": ("status", {"failed"}), "sort_time": True},
        )
    ],
    [
        (
            "Which tasks are waiting for a person? I want the title, the owner and the question.",
            {
                "in": TABLE,
                "rows": tasks(lambda t: t["needs"]),
                "columns": {"title", "owner", "question"},
            },
        )
    ],
]


JOBS = {"in": CHART, "values": counted([p["job"] for p in PEOPLE])}
#: ``held``: the state, visibility and title the view must then have.
SAVING: list[list[tuple[str, dict[str, Any]]]] = [
    [
        ("How many people do we have per job title? Draw a chart.", JOBS),
        (request, JOBS | {"held": held}),
    ]
    for request, held in (
        ("Save this.", ("saved", "private", None)),
        ("Save this for the whole company as Job titles.", ("saved", "shared", "Job titles")),
        ("Rename it to Job titles.", ("draft", "private", "Job titles")),
    )
]


def held_fault(view: dict[str, Any], held: tuple[str, str, str | None]) -> str:
    """What is wrong with how ``view`` is kept, or ""."""
    state, visibility, title = held
    got = (view["state"], view["visibility"], view["title"] if title else None)
    return "" if got == held else f"held as {got}, expected {(state, visibility, title)}"


def fault(actor: Any, extra: Any, block: dict[str, Any], want: dict[str, Any]) -> str:
    """What is wrong with ``block`` as the answer, or ""."""
    from robothor.views.query import run_query
    from robothor.views.sources import SOURCES

    if block["component"] not in want["in"]:
        return f"drawn as {block['component']}"
    if "source" not in block:
        return "fixed figures, not live"
    params = block["source"]["params"]
    found = run_query(actor, block["source"]["name"], params, extra)
    source = SOURCES[block["source"]["name"]]
    cells = [r["cells"] for r in found["rows"]]
    if "rows" in want:
        got = [c[found["titleField"]] for c in cells]
        if set(got) != want["rows"]:
            return f"{len(set(got))} rows, expected {len(want['rows'])}: {json.dumps(params)[:300]}"
    if "count" in want and len(cells) != want["count"]:
        return f"{len(cells)} rows, expected {want['count']}"
    if "column" in want and {c[want["column"][0]] for c in cells} != want["column"][1]:
        return f"rows with another {want['column'][0]}"
    if "total" in want:
        shown = cells[0]["value"] if "group" in params else found["total"]
        if shown != want["total"]:
            return f"shows {shown}, expected {want['total']}: {json.dumps(params)[:300]}"
    if "values" in want or "sum" in want:
        group = params.get("group", {})
        values = {
            str(c[group["field"]]): float(c["value"])
            for c in cells
            if c[group["field"]] is not None and c["value"]
        }
        if "values" in want and values != want["values"]:
            return f"charts {values}, expected {want['values']}"
        if "sum" in want and sum(values.values()) != want["sum"]:
            return f"adds up to {sum(values.values())}, expected {want['sum']}"
        if group.get("bucket") != want.get("bucket", group.get("bucket")):
            return f"by {group.get('bucket')}, not by {want['bucket']}"
    columns = set(block["props"].get("columns") or source.default_columns)
    if missing := want.get("columns", set()) - columns:
        return f"no column {', '.join(sorted(missing))}"
    order = params["sort"] or [{"field": f, "dir": d} for f, d in source.default_sort]
    if "sort" in want and (order[0]["field"], order[0]["dir"]) != want["sort"]:
        return f"sorted by {order[0]}"
    if "sort_time" in want and (
        order[0]["dir"] != "desc" or order[0]["field"] not in ("started_at", "completed_at")
    ):
        return f"sorted by {order[0]}"
    return ""


def canvas_prompt() -> str:
    """The app's own prompt, read out of its source."""
    text = (ROOT / "app/src/lib/system-prompt.ts").read_text()
    found = re.search(r"getVisualCanvasPrompt\(.*?return `(.*?)`;", text, re.DOTALL)
    if not found:
        raise SystemExit("system-prompt.ts has no canvas prompt")
    return re.sub(r"\$\{.*\}", "", found[1], flags=re.DOTALL).replace("\\`", "`")


def complete(base: str, body: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - the address the caller gave
        f"{base}/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=600) as answer:  # noqa: S310
        return dict(json.loads(answer.read()))


async def run_tool(name: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    from robothor.engine.tools.dispatch import builtin_handlers

    if name not in REAL:
        return {"error": f"{name} is not available in this conversation."}
    try:
        return dict(await builtin_handlers()[name](args, ctx))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def measure(options: argparse.Namespace) -> list[dict[str, Any]]:
    from robothor.db.connection import tenant_scope
    from robothor.engine.models import AgentConfig, TriggerType
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.registry import ToolRegistry
    from robothor.engine.toolset_prep import _view_eager
    from robothor.rooms.access import Actor
    from robothor.views import store
    from robothor.views.context import turn_note
    from robothor.views.sources import Extra

    tools = ToolRegistry().build_for_agent(
        AgentConfig(id="main", name="Main"),
        eager=_view_eager(TriggerType.WEBCHAT, str(uuid.uuid4())),
    )
    tools = [t for t in tools if t["function"]["name"] not in options.without]
    tenant = f"test-views-{uuid.uuid4().hex[:8]}"
    extra = Extra(
        agents=lambda _: [
            {"id": i, "name": n, "department": d, "model": "example-model"} for i, n, d, _ in AGENTS
        ]
    )
    out: list[dict[str, Any]] = []
    with tenant_scope(tenant):
        owner = seed(tenant)
        actor = Actor(owner, "owner", tenant)
        ctx = ToolContext(
            agent_id="main", run_id="run-1", tenant_id=tenant, user_id=owner, user_role="owner"
        )
        system = (
            "You are the main assistant of a small company. You are direct and brief. "
            f"Today is {NOW:%A, %Y-%m-%d}."
        )
        opening = [
            {"role": "system", "content": system},
            {"role": "system", "content": canvas_prompt()},
        ]
        talks = [] if options.only_saving else CONVERSATIONS
        for talk in [*talks, *SAVING * options.saving]:
            history: list[dict[str, Any]] = []
            view_id = ""
            for text, want in talk:
                row: dict[str, Any] = {"n": len(out) + 1, "request": text, "view_calls": 0}
                row.update(asked=[], refused=[], other=[], tokens=0, why="", shown=None)
                started = time.monotonic()
                # As in the app: earlier turns as text, and a note of what is on screen.
                note = turn_note(actor, {"place": "chat", "viewId": view_id}) if view_id else ""
                turn: list[dict[str, Any]] = [{"role": "user", "content": text + note}]
                reply, drawn = "", ""
                for _ in range(options.steps):
                    body = {
                        "model": options.model,
                        "messages": [*opening, *history, *turn],
                        "tools": tools,
                        "temperature": 0,
                        "seed": options.seed,
                    }
                    try:
                        answer = complete(options.base_url, body)
                    except OSError as exc:
                        detail = exc.read().decode()[:200] if hasattr(exc, "read") else ""
                        row["why"] = f"model error: {exc} {detail}"
                        break
                    row["tokens"] = max(row["tokens"], answer["usage"]["prompt_tokens"])
                    message = answer["choices"][0]["message"]
                    calls = message.get("tool_calls") or []
                    turn.append(
                        {"role": "assistant", "content": message.get("content") or ""}
                        | ({"tool_calls": calls} if calls else {})
                    )
                    if not calls:
                        reply = message.get("content") or ""
                        break
                    for call in calls:
                        name = call["function"]["name"]
                        try:
                            args = json.loads(call["function"]["arguments"] or "{}")
                        except ValueError:
                            args = {}
                        if name == "tool_call" and isinstance(args, dict):  # the meta-tool
                            inner = args.get("arguments") or args.get("args") or {}
                            name, args = str(args.get("name")), inner
                        args = args if isinstance(args, dict) else {}
                        result = asyncio.run(run_tool(name, args, ctx))
                        if name in VIEW_CALLS:
                            row["view_calls"] += 1
                            row["asked"].append({"tool": name, "args": args})
                            if "error" in result:
                                row["refused"].append({"args": args, "error": result["error"]})
                            elif result.get("shown"):
                                drawn = result["view_id"]
                        else:
                            row["other"].append(name)
                        turn.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.get("id", ""),
                                "content": json.dumps(result, default=str)[:8000],
                            }
                        )
                # What is on screen now: a change that was already there needs no call.
                view_id = drawn or view_id
                if view_id:
                    view = store.get_view(actor, view_id)
                    blocks = view["spec"]["blocks"]
                    row["shown"] = blocks
                    # Every block of the kind asked for, so a table left standing
                    # beside its corrected copy is not a right answer.
                    asked = [b for b in blocks if b["component"] in want["in"]]
                    faults = [fault(actor, extra, b, want) for b in asked or blocks]
                    row["why"] = "; ".join(f for f in faults if f)
                    if want.get("kept") and len(blocks) < 2:
                        row["why"] = "the table is gone"
                    if "held" in want:
                        row["why"] = row["why"] or held_fault(view, want["held"])
                elif not row["why"]:
                    row["why"] = "no view was drawn"
                row["passed"] = not row["why"]
                row["seconds"] = round(time.monotonic() - started, 1)
                row["reply"] = reply
                # A marker after a view draws over it.
                row["covered"] = bool(drawn) and "[RENDER:" in reply
                history += [
                    {"role": "user", "content": text},
                    {"role": "assistant", "content": reply or "(no answer)"},
                ]
                out.append(row)
                print(
                    f"{row['n']:>2} {'pass' if row['passed'] else 'FAIL'} "
                    f"views={row['view_calls']} refused={len(row['refused'])} "
                    f"other={len(row['other'])} {row['seconds']}s  {text}"
                    + (f"\n     {row['why']}" if row["why"] else "")
                    + (f"\n     {reply}" if "held" in want else ""),
                    flush=True,
                )
    good = [r for r in out if r["passed"]]
    print(
        f"{options.model}: {len(good)}/{len(out)} right, "
        f"{sum(r['view_calls'] <= 2 for r in good)} of them in at most 2 view calls; "
        f"{sum(len(r['refused']) for r in out)} refusals, "
        f"{sum(len(r['other']) for r in out)} other calls, "
        f"{sum(r['covered'] for r in out)} views covered by a marker"
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else "")
    parser.add_argument("--base-url", required=True, help="An OpenAI-compatible /v1 address")
    parser.add_argument("--model", required=True)
    parser.add_argument("--without", action="append", default=[], help="A tool to leave out")
    parser.add_argument("--steps", type=int, default=12, help="Model calls per request")
    parser.add_argument("--saving", type=int, default=0, help="Rounds of saving requests")
    parser.add_argument("--only-saving", action="store_true", help="Leave the 20 requests out")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", help="Write every call and view as JSON here")
    options = parser.parse_args()
    if not os.environ.get("ROBOTHOR_DB_NAME", "").endswith("_test"):
        raise SystemExit("set ROBOTHOR_DB_NAME to a database whose name ends in _test")
    rows = measure(options)
    if options.out:
        Path(options.out).write_text(json.dumps(rows, indent=1, default=str))


if __name__ == "__main__":
    main()
