"""Views a person kept, and the draft the assistant is showing them.

A view belongs to one person. A draft is only ever theirs. A saved one is
private or shared with the company: everyone there may open a shared view (each
sees only the records they may), its owner or an owner/admin may change it.

Another tenant's view, another person's private one and a missing one are the
same answer, ``ViewNotFound``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection
from robothor.rooms.keys import canonical_uuid
from robothor.views.errors import InvalidView, StaleRevision, ViewForbidden, ViewNotFound
from robothor.views.sources import ADMIN_ROLES, HUMAN_ROLES, WORKING_ROLES
from robothor.views.spec import validate_spec

if TYPE_CHECKING:
    from robothor.rooms.access import Actor

Visibility = Literal["private", "shared"]

#: Drafts kept per person: enough to go back a few steps, not a history.
MAX_DRAFTS = 20
MAX_SAVED = 200

_COLUMNS = (
    "v.id::text AS id, v.owner_id::text AS owner_id, v.title, v.spec, v.visibility, v.state, "
    "v.rev, v.created_at, v.updated_at, u.display_name AS owner_name"
)
_FROM = "saved_views v LEFT JOIN user_accounts u ON u.id = v.owner_id AND u.tenant_id = v.tenant_id"
#: What the caller may see: their own, and what the company shares.
_VISIBLE = "v.tenant_id = %s AND (v.owner_id = %s::uuid OR v.visibility = 'shared')"


def view_link(view_id: str) -> str:
    return f"/?v=chat&view={view_id}"


def _person(actor: Actor) -> str:
    user_id = canonical_uuid(actor.user_id)
    if actor.is_service or user_id is None or actor.role not in HUMAN_ROLES:
        raise ViewForbidden("Views belong to a person who is signed in.")
    return user_id


def _can_edit(actor: Actor, row: dict[str, Any]) -> bool:
    if row["state"] == "saved" and actor.role not in WORKING_ROLES:
        return False
    return row["owner_id"] == canonical_uuid(actor.user_id) or (
        row["visibility"] == "shared" and actor.role in ADMIN_ROLES
    )


def _json(actor: Actor, row: dict[str, Any], *, spec: bool = True) -> dict[str, Any]:
    out = {
        "id": row["id"],
        "title": row["title"],
        "visibility": row["visibility"],
        "state": row["state"],
        "rev": row["rev"],
        "ownerId": row["owner_id"],
        "ownerName": row["owner_name"],
        "mine": row["owner_id"] == canonical_uuid(actor.user_id),
        "canEdit": _can_edit(actor, row),
        "canSave": actor.role in WORKING_ROLES,
        "createdAt": row["created_at"].isoformat(),
        "updatedAt": row["updated_at"].isoformat(),
        "link": view_link(row["id"]),
    }
    if spec:
        out["spec"] = row["spec"]
    return out


def _fetch(cur: Any, actor: Actor, view_id: Any, *, lock: bool = False) -> dict[str, Any]:
    user_id, wanted = _person(actor), canonical_uuid(view_id)
    if wanted is None:
        raise ViewNotFound(str(view_id))
    cur.execute(
        f"SELECT {_COLUMNS} FROM {_FROM} WHERE {_VISIBLE} AND v.id = %s"
        + (" FOR UPDATE OF v" if lock else ""),
        (actor.tenant_id, user_id, wanted),
    )
    row = cur.fetchone()
    if row is None:
        raise ViewNotFound(wanted)
    return dict(row)


def list_views(actor: Actor) -> list[dict[str, Any]]:
    """The caller's saved views and the shared ones, by title. No specs."""
    user_id = _person(actor)
    with get_connection(read_only=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM {_FROM} WHERE {_VISIBLE} AND v.state = 'saved' "
            "ORDER BY lower(v.title), v.id LIMIT 500",
            (actor.tenant_id, user_id),
        )
        return [_json(actor, dict(r), spec=False) for r in cur.fetchall()]


def get_view(actor: Actor, view_id: Any) -> dict[str, Any]:
    with get_connection(read_only=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        return _json(actor, _fetch(cur, actor, view_id))


def current_draft(actor: Actor) -> dict[str, Any] | None:
    """The draft the assistant last showed the caller, or None."""
    user_id = _person(actor)
    with get_connection(read_only=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM {_FROM} WHERE v.tenant_id = %s AND v.owner_id = %s::uuid "
            "AND v.state = 'draft' ORDER BY v.updated_at DESC, v.id LIMIT 1",
            (actor.tenant_id, user_id),
        )
        row = cur.fetchone()
    return _json(actor, dict(row)) if row else None


def _visibility(value: Any) -> str:
    if value not in ("private", "shared"):
        raise InvalidView("visibility must be private or shared")
    return str(value)


def _shareable(spec: dict[str, Any]) -> None:
    """A live block is read again as whoever opens it. Fixed figures were read
    once, as one person, and would show everyone what that person's role allows."""
    for block in spec["blocks"]:
        if "source" not in block and block["component"] not in ("render_markdown", "render_form"):
            raise InvalidView(
                f"block {block['id']} holds fixed figures, so this view cannot be shared; "
                "use a live source, or keep the view private"
            )


def _titled(spec: dict[str, Any], title: Any) -> dict[str, Any]:
    return spec if title is None else {**spec, "title": title}


def create_view(
    actor: Actor,
    spec: Any,
    *,
    title: Any = None,
    saved: bool = False,
    visibility: Any = "private",
) -> dict[str, Any]:
    """A new view of the caller's: a draft, or kept at once when ``saved``."""
    user_id = _person(actor)
    shown = _visibility(visibility)
    if saved and actor.role not in WORKING_ROLES:
        raise ViewForbidden("Your role can open views but not keep them.")
    if not saved and shown == "shared":
        raise InvalidView("save the view before sharing it")
    if not isinstance(spec, dict):
        raise InvalidView("a view must be an object")
    checked = validate_spec(actor, _titled(spec, title))
    if shown == "shared":
        _shareable(checked)
    with get_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        # One writer per person, so the limits below hold.
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"saved_views:{actor.tenant_id}:{user_id}",),
        )
        if saved:
            _room_to_save(cur, actor, user_id)
        cur.execute(
            "INSERT INTO saved_views (tenant_id, owner_id, title, spec, visibility, state) "
            "VALUES (%s, %s, %s, %s::jsonb, %s, %s) RETURNING id::text AS id",
            (
                actor.tenant_id,
                user_id,
                checked["title"],
                json.dumps(checked),
                shown,
                "saved" if saved else "draft",
            ),
        )
        view_id = cur.fetchone()["id"]
        if not saved:
            cur.execute(
                "DELETE FROM saved_views WHERE tenant_id = %s AND owner_id = %s::uuid "
                "AND state = 'draft' AND id <> %s::uuid AND id NOT IN ("
                "SELECT id FROM saved_views WHERE tenant_id = %s AND owner_id = %s::uuid "
                "AND state = 'draft' AND id <> %s::uuid "
                "ORDER BY updated_at DESC, id LIMIT %s)",
                (actor.tenant_id, user_id, view_id) * 2 + (MAX_DRAFTS - 1,),
            )
        return _json(actor, _fetch(cur, actor, view_id))


def _room_to_save(cur: Any, actor: Actor, user_id: str) -> None:
    cur.execute(
        "SELECT count(*) AS n FROM saved_views "
        "WHERE tenant_id = %s AND owner_id = %s::uuid AND state = 'saved'",
        (actor.tenant_id, user_id),
    )
    if cur.fetchone()["n"] >= MAX_SAVED:
        raise InvalidView(f"you have {MAX_SAVED} saved views; delete one first")


def _expected(row: dict[str, Any], rev: Any) -> None:
    if not isinstance(rev, int) or isinstance(rev, bool):
        raise InvalidView("expectedRev must be the rev you read")
    if row["rev"] != rev:
        raise StaleRevision(row["rev"])


def update_view(
    actor: Actor,
    view_id: Any,
    expected_rev: Any,
    *,
    spec: Any = None,
    title: Any = None,
    visibility: Any = None,
    save: bool = False,
) -> dict[str, Any]:
    """Change a view the caller may change. ``save`` keeps a draft."""
    with get_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        row = _fetch(cur, actor, view_id, lock=True)
        keeping = save and row["state"] == "draft"
        if keeping and actor.role not in WORKING_ROLES:
            raise ViewForbidden("Your role can open views but not keep them.")
        if not _can_edit(actor, row):
            raise ViewForbidden("Only the person who made this view can change it. Save a copy.")
        _expected(row, expected_rev)
        state = "saved" if save else row["state"]
        shown = row["visibility"] if visibility is None else _visibility(visibility)
        if state == "draft" and shown == "shared":
            raise InvalidView("save the view before sharing it")
        if spec is not None and not isinstance(spec, dict):
            raise InvalidView("a view must be an object")
        checked = row["spec"]
        if spec is not None or title is not None:
            checked = validate_spec(actor, _titled(row["spec"] if spec is None else spec, title))
        if shown == "shared":
            _shareable(checked)
        if keeping:
            _room_to_save(cur, actor, row["owner_id"])
        cur.execute(
            "UPDATE saved_views SET title = %s, spec = %s::jsonb, visibility = %s, state = %s, "
            "rev = rev + 1, updated_at = clock_timestamp() "
            "WHERE tenant_id = %s AND id = %s::uuid "
            "RETURNING title, spec, visibility, state, rev, updated_at",
            (checked["title"], json.dumps(checked), shown, state, actor.tenant_id, row["id"]),
        )
        # Not read again: an admin who stops sharing a view no longer sees it.
        return _json(actor, {**row, **cur.fetchone()})


def delete_view(actor: Actor, view_id: Any, expected_rev: Any) -> None:
    with get_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        row = _fetch(cur, actor, view_id, lock=True)
        if not _can_edit(actor, row):
            raise ViewForbidden("Only the person who made this view can delete it.")
        _expected(row, expected_rev)
        cur.execute(
            "DELETE FROM saved_views WHERE tenant_id = %s AND id = %s::uuid",
            (actor.tenant_id, row["id"]),
        )
