"""Ties must resolve before a lexical cutoff assigns reciprocal ranks."""

from __future__ import annotations

from uuid import uuid4

import pytest
from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection
from robothor.memory.facts import _keyword_rows


@pytest.mark.integration
@pytest.mark.parametrize("query", ["storage", "storage absentword"])
def test_equal_lexical_scores_keep_newer_ids_across_heap_orders(query):
    # Identical rank and insertion identities, different physical row order.
    # Exercise both the all-terms search and the any-term fallback.
    tenant = str(uuid4())
    with get_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "CREATE TEMP TABLE memory_facts ON COMMIT DROP AS "
            "SELECT * FROM public.memory_facts WITH NO DATA"
        )
        for order in (range(1, 21), range(20, 0, -1)):
            cur.execute("TRUNCATE pg_temp.memory_facts")
            for key in order:
                cur.execute(
                    "INSERT INTO pg_temp.memory_facts (id, tenant_id, fact_text, tsv) "
                    "VALUES (%s, %s, %s, to_tsvector('english', %s))",
                    (key, tenant, f"storage panel {key}", f"storage panel {key}"),
                )
            # Relevance still wins over the tie-break. Unrelated tenants stay out.
            cur.execute(
                "INSERT INTO pg_temp.memory_facts (id, tenant_id, fact_text, tsv) "
                "VALUES (0, %s, 'storage', to_tsvector('english', 'storage')), "
                "(99, %s, 'storage', to_tsvector('english', 'storage'))",
                (tenant, str(uuid4())),
            )
            results = _keyword_rows(cur, query, tenant, "", (), 4)
            assert [row["id"] for row in results] == [0, 20, 19, 18]
            assert results[0]["keyword_score"] > results[1]["keyword_score"]
            assert len({row["keyword_score"] for row in results[1:]}) == 1
