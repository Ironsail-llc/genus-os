"""What a person is shown of the changes the Assistant asks to make, and of what it did.

Pure. Every word comes from the stored row: the app's name, the tool's own name
and the very arguments that will be sent. The model's description of a change is
nowhere in it, and an argument that has no column is in the detail.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MOST_COLUMNS = 3
_COLUMN_CHARS = 80
_TITLE_CHARS = 200
_TITLES = ("title", "name", "subject", "summary")

#: What a tool's name may start with, and how it reads once done.
_VERBS = {
    "add": "Added", "approve": "Approved", "archive": "Archived", "assign": "Assigned",
    "book": "Booked", "cancel": "Cancelled", "change": "Changed", "close": "Closed",
    "complete": "Completed", "copy": "Copied", "create": "Created", "delete": "Deleted",
    "edit": "Edited", "invite": "Invited", "make": "Made", "mark": "Marked", "merge": "Merged",
    "move": "Moved", "post": "Posted", "publish": "Published", "remove": "Removed",
    "rename": "Renamed", "reopen": "Reopened", "reply": "Replied", "restore": "Restored",
    "run": "Ran", "save": "Saved", "schedule": "Scheduled", "send": "Sent", "set": "Set",
    "share": "Shared", "start": "Started", "stop": "Stopped", "submit": "Submitted",
    "update": "Updated", "upload": "Uploaded", "write": "Wrote",
}  # fmt: skip
_ARTICLES = {"a", "an", "the"}
#: Everything a reader, or ``str.splitlines``, takes for the end of a line.
_BREAK = re.compile(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
#: Starts each further line of a value. Not spaces: a page drops those.
_MORE = "│ "
#: How much of an earlier change's arguments the model is told again.
_TOLD_CHARS = 500
_BEING_MADE = {"approved", "running"}
#: How a change can have gone. ``cancelled`` is said of the whole set.
_OVER = {"done", "failed", "unknown", "skipped"}


def _plural(noun: str) -> str:
    if re.search(r"[^aeiou]y$", noun):
        return noun[:-1] + "ies"
    return noun + ("es" if re.search(r"(s|x|z|ch|sh)$", noun) else "s")


def _words(row: Mapping[str, Any]) -> tuple[str, str] | None:
    """The tool's name as ``(verb, noun)``, when it is one that reads that way."""
    for name in (row["label"], row["tool"]):
        spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
        words = [w for w in re.split(r"[\W_]+", spaced.lower()) if w and w not in _ARTICLES]
        # A longer name says more than "verb noun" can; it is shown in full instead.
        if 2 <= len(words) <= 3 and words[0] in _VERBS and not words[-1].endswith("s"):
            return words[0], " ".join(words[1:])
    return None


def _phrase(row: Mapping[str, Any]) -> tuple[str, str]:
    return _words(row) or ("make", "change")


def _count(rows: Sequence[Any], noun: str) -> str:
    return f"{len(rows)} {noun if len(rows) == 1 else _plural(noun)}"


def _value(value: Any) -> str:
    if value is None or value in ("", {}, []):
        return "empty"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _name(key: Any) -> str:
    """An argument's name, which cannot look like a line of its own or of a value."""
    return _BREAK.sub(r"\\n", str(key)).replace("│", "|")


def _flat(value: Any, path: str) -> list[tuple[str, str]]:
    """Every value inside, each with the path to it."""
    inside: list[tuple[Any, Any]] = []
    if isinstance(value, dict):
        inside = list(value.items())
    elif isinstance(value, list):
        inside = list(enumerate(value, 1))
    if not inside:
        return [(path, _value(value))]
    return [pair for key, v in inside for pair in _flat(v, f"{path}.{_name(key)}")]


def _title_key(arguments: Mapping[str, Any]) -> str | None:
    for key in _TITLES:
        value = arguments.get(key)
        if (
            isinstance(value, str)
            and value.strip()
            and len(value) <= _TITLE_CHARS
            and not _BREAK.search(value)
        ):
            return key
    return None


def _fits(value: Any) -> bool:
    if isinstance(value, (dict, list)):
        return False
    text = _value(value)
    return len(text) <= _COLUMN_CHARS and not _BREAK.search(text)


def _columns(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    found: list[str] = []
    for row in rows:
        title = _title_key(row["arguments"])
        for key, value in row["arguments"].items():
            if key != title and key not in found and _fits(value):
                found.append(key)
    return found[:MOST_COLUMNS]


def _item(row: Mapping[str, Any], columns: Sequence[str]) -> dict[str, Any]:
    given = row["arguments"]
    tool = _BREAK.sub(" ", row["label"] or row["tool"])
    title = _title_key(given)
    in_columns = {key for key in columns if key in given and _fits(given[key])}
    detail = [] if _words(row) or title is None else [tool]
    for key, value in given.items():
        if key != title and key not in in_columns:
            detail.extend(
                f"{path}: {_BREAK.sub(chr(10) + _MORE, text)}"
                for path, text in _flat(value, _name(key))
            )
    item = {
        "id": row["id"],
        "title": given[title] if title else tool,
        "detail": "\n".join(detail),
        "values": [_value(given[key]) if key in in_columns else "" for key in columns],
    }
    state = row["state"]
    if state in _OVER:
        item["outcome"] = state
    if state in ("done", "skipped"):
        item["result"] = state
    elif state == "failed":
        item |= {"result": "failed", "error": row["answer"] or "The app did not do this."}
    elif state == "unknown":
        item |= {
            "result": "failed",
            "error": "It is not known whether this was done. "
            f"Look in {row['app']} before you ask for it again.",
        }
    return item


def _status(states: set[str]) -> str:
    if "waiting" in states:
        return "waiting"
    if states & _BEING_MADE:
        return "running"
    return "cancelled" if states == {"cancelled"} else "done"


def change_set(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The calls of one tool in one answer, as the chat shows them."""
    first = rows[0]
    verb, noun = _phrase(first)
    columns = _columns(rows)
    return {
        "kind": "changes",
        "id": first["set_id"],
        "title": f"{verb.capitalize()} {_count(rows, noun)}",
        "app": first["app"],
        "account": first["account"],
        "verb": verb.capitalize(),
        "noun": {"one": noun, "many": _plural(noun)},
        "columns": [_name(key) for key in columns],
        "status": _status({row["state"] for row in rows}),
        "items": [_item(row, columns) for row in rows],
    }


def _shortened(arguments: Any) -> Any:
    text = json.dumps(arguments, ensure_ascii=False)
    return arguments if len(text) <= _TOLD_CHARS else f"{text[:_TOLD_CHARS]}… (shortened)"


def for_model(rows: Sequence[Mapping[str, Any]]) -> str:
    """What became of earlier changes, one a line, for the next answer."""
    return "\n".join(
        json.dumps(
            {
                k: _shortened(row[k]) if k == "arguments" else row[k]
                for k in ("app", "tool", "arguments", "state", "answer")
                if row[k]
            },
            ensure_ascii=False,
        )
        for row in rows
    )


def _went(rows: Sequence[Any], together: int, how: str) -> str:
    who = str(len(rows)) if len(rows) < together else "It" if together == 1 else "They"
    return f". {who} {how}"


def deed(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One line of the activity list."""
    app = rows[0]["app"]
    done = [r for r in rows if r["state"] == "done"]
    failed = [r for r in rows if r["state"] == "failed"]
    unknown = [r for r in rows if r["state"] == "unknown"]
    if rows[0]["reads"]:
        text = f"Looked something up in {app}" if done else f"Tried to look something up in {app}"
        text += f" {len(done)} times" if len(done) > 1 else ""
    else:
        verb, noun = _phrase(rows[0])
        text = (
            f"{_VERBS[verb]} {_count(done, noun)} in {app}"
            if done
            else f"Tried to {verb} {_count(rows, noun)} in {app}"
        )
    if failed:
        text += _went(failed, len(rows), "did not work")
    if unknown:
        text += _went(unknown, len(rows), "may not have worked")
    return {
        "id": rows[0]["set_id"],
        "at": max(r["touched_at"] for r in rows).isoformat(),
        "text": text,
    }
