"""An edge records who asserted it when its writer says so.

``add_relation`` is the legacy single-edge writer. Nightly relation inference
uses it, and an edge it derives must be written as ``inferred`` so that
trusted-only recall does not walk it. An edge that already exists keeps the
origin it has: a derivation never relabels an edge someone stated.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.memory import entities
from robothor.memory.graph_schema import Origin

TENANT = "test-tenant"


def _conn() -> tuple[MagicMock, MagicMock]:
    cur = MagicMock()
    cur.fetchone.return_value = (11,)
    conn = MagicMock()
    conn.cursor.return_value = cur
    cm = MagicMock()
    cm.__enter__.return_value = conn
    cm.__exit__.return_value = False
    return cm, cur


async def _add(**kw: Any) -> tuple[str, tuple[Any, ...]]:
    cm, cur = _conn()
    with patch.object(entities, "get_connection", return_value=cm):
        assert await entities.add_relation(1, 2, "works_at", 5, 0.6, tenant_id=TENANT, **kw) == 11
    sql, params = cur.execute.call_args[0]
    return " ".join(sql.split()), params


@pytest.mark.asyncio
async def test_an_origin_given_is_written_with_the_edge() -> None:
    sql, params = await _add(origin=Origin.INFERRED)
    assert "origin" in sql.split("VALUES")[0]
    assert params == (1, 2, "works_at", 5, 0.6, TENANT, "inferred")


@pytest.mark.asyncio
async def test_without_one_the_origin_is_left_unset() -> None:
    _sql, params = await _add()
    assert params[-1] is None


@pytest.mark.asyncio
async def test_an_existing_edge_keeps_its_origin() -> None:
    sql, _params = await _add(origin=Origin.INFERRED)
    on_conflict = sql.split("DO UPDATE", 1)[1]
    assert "origin" not in on_conflict


@pytest.mark.asyncio
async def test_an_unknown_origin_is_refused() -> None:
    with pytest.raises(ValueError, match="origin"):
        await _add(origin="made_up")
