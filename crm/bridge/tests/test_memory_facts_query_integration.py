"""What the Memory routes actually do to the database.

Separate from ``test_memory_facts_router.py`` for the reason the runs/fleet
suites are split the same way: the unit lane runs with no database at all, so
the SQL it cannot execute is the half most worth executing somewhere. Every
test here writes real rows into the test database, under tenants it creates and
deletes itself.

The claims that need a real table under them:

* a fact in ANOTHER tenant is a 404, not a 403 and never a row;
* preview changes no row and no ``is_active``;
* forget bounds the fact (``is_active=false``, ``valid_to`` set) and nothing else;
* the second forget is a 409;
* the audit row carries the id and the reason, and never the text;
* an edit keeps the original in ``memory_facts_audit``, marks the row
  operator-confirmed, and refuses to collide with another active fact.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

pytestmark = pytest.mark.integration

FACTS = "/api/memory/facts"

#: Two tenants the operator is NOT: one is the platform tenant the gate admits,
#: the other is where the fact that must be invisible lives.
OTHER_TENANT = "__b14a_other__"


@pytest.fixture
def tenants(db_conn):
    """A throwaway tenant beside the platform one, removed afterwards."""
    from routers._operator import PLATFORM_TENANT

    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (OTHER_TENANT, "B14a other tenant"),
        )
    db_conn.commit()
    yield PLATFORM_TENANT, OTHER_TENANT
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM memory_facts WHERE tenant_id = %s", (OTHER_TENANT,))
        cur.execute("DELETE FROM crm_tenants WHERE id = %s", (OTHER_TENANT,))
    db_conn.commit()


@pytest.fixture
def make_fact(db_conn, tenants):
    """Insert a fact and return its id; every fact made here is deleted after."""
    created: list[int] = []

    def _make(
        text: str,
        *,
        tenant: str,
        entities: list[str] | None = None,
        active: bool = True,
        scope: tuple[str, str | None] = ("shared", None),
    ):
        with db_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO memory_facts (fact_text, category, entities, tenant_id, is_active, "
                "scope_kind, scope_id) VALUES (%s, 'fact', %s, %s, %s, %s, %s) RETURNING id",
                (text, entities or [], tenant, active, scope[0], scope[1]),
            )
            fact_id = int(cur.fetchone()[0])
        db_conn.commit()
        created.append(fact_id)
        return fact_id

    yield _make

    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM memory_episodes WHERE fact_ids && %s", (created,))
        # An edit's history row: the commit below would otherwise keep it
        # after the fact it describes is gone.
        cur.execute("DELETE FROM memory_facts_audit WHERE fact_id = ANY(%s)", (created,))
        cur.execute("DELETE FROM memory_facts WHERE id = ANY(%s)", (created,))
    db_conn.commit()


@pytest.fixture
def live_db(monkeypatch, db_conn, active_teaching_account):
    """Point the router at the test connection.

    Deliberately WITHOUT the commit the real ``get_connection`` does on exit:
    every write a route makes here stays inside ``db_conn``'s transaction, so
    it is visible to the next request in the same test (which is what makes the
    double-forget 409 a real test) and gone at teardown. The rows the fixtures
    above create ARE committed, and they delete them by id afterwards.
    """
    from routers import memory_facts

    @contextmanager
    def _conn():
        yield db_conn

    monkeypatch.setattr(memory_facts, "get_connection", _conn)


@pytest.fixture
def audit_rows(monkeypatch):
    """Every audit event the routes write, captured at the one sink they use."""
    rows: list[dict] = []

    def _log_event(event_type, **kwargs):
        rows.append({"event_type": event_type, **kwargs})

    monkeypatch.setattr("routers._audit.log_event", _log_event)
    return rows


def _row(db_conn, fact_id: int) -> dict:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT is_active, valid_to, fact_text FROM memory_facts WHERE id = %s", (fact_id,)
        )
        is_active, valid_to, fact_text = cur.fetchone()
    return {"is_active": is_active, "valid_to": valid_to, "fact_text": fact_text}


# ── listing ──────────────────────────────────────────────────────────────────


def test_listing_shows_only_the_callers_tenant(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, other = tenants
    marker = uuid.uuid4().hex
    mine = make_fact(f"Alice prefers tea {marker}", tenant=platform)
    make_fact(f"Bob prefers coffee {marker}", tenant=other)

    body = controls_client_as_operator.get(f"{FACTS}?limit=200").json()
    texts = [f["fact_text"] for f in body["facts"]]
    assert any(str(mine) == str(f["id"]) for f in body["facts"])
    assert not any("Bob prefers coffee" in t for t in texts)


def test_listing_is_newest_first_and_pages_by_keyset(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, _ = tenants
    marker = uuid.uuid4().hex
    ids = [make_fact(f"Alice fact {n} {marker}", tenant=platform) for n in range(3)]

    first = controls_client_as_operator.get(f"{FACTS}?limit=1").json()
    assert [f["id"] for f in first["facts"]] == [ids[-1]]
    assert first["next_cursor"] == str(ids[-1])

    second = controls_client_as_operator.get(f"{FACTS}?limit=1&cursor={ids[-1]}").json()
    assert [f["id"] for f in second["facts"]] == [ids[-2]]


def test_active_filter_selects_the_three_populations(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, _ = tenants
    marker = uuid.uuid4().hex
    live = make_fact(f"Alice is here {marker}", tenant=platform)
    dead = make_fact(f"Alice was here {marker}", tenant=platform, active=False)

    def ids(active: str) -> set[int]:
        body = controls_client_as_operator.get(f"{FACTS}?limit=200&active={active}").json()
        return {f["id"] for f in body["facts"]}

    assert live in ids("true") and dead not in ids("true")
    assert dead in ids("false") and live not in ids("false")
    assert {live, dead} <= ids("all")


def test_entity_filter_is_case_insensitive(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, _ = tenants
    marker = uuid.uuid4().hex
    tagged = make_fact(f"Alice ships it {marker}", tenant=platform, entities=["Alice"])

    body = controls_client_as_operator.get(f"{FACTS}?limit=200&entity=alice").json()
    assert tagged in {f["id"] for f in body["facts"]}


def test_a_query_reuses_the_search_ranking_rather_than_inventing_one(
    controls_client_as_operator, live_db, make_fact, tenants, monkeypatch
):
    """``q`` must go through ``robothor.memory.facts.search_facts``.

    A second ranking in the bridge is a second answer to "what does this
    instance consider relevant", and the two would drift the first time either
    was tuned. Asserted by patching the search function itself.
    """
    platform, _ = tenants
    marker = uuid.uuid4().hex
    hit = make_fact(f"Alice runs the standup {marker}", tenant=platform)
    make_fact(f"Bob runs nothing {marker}", tenant=platform)
    seen: dict = {}

    async def _fake_search(query, **kwargs):
        seen.update({"query": query, **kwargs})
        return [{"id": hit}]

    monkeypatch.setattr("robothor.memory.facts.search_facts", _fake_search)
    body = controls_client_as_operator.get(f"{FACTS}?q=standup&limit=5").json()

    assert seen["query"] == "standup"
    assert seen["tenant_id"] == platform
    assert [f["id"] for f in body["facts"]] == [hit]
    assert body["facts"][0]["fact_text"].startswith("Alice runs the standup")


def test_a_query_still_honours_the_entity_filter(
    controls_client_as_operator, live_db, make_fact, tenants, monkeypatch
):
    """A filter the page is still rendering must not be silently dropped.

    The Memory page has an entity chip. Typing a query with the chip set used
    to return facts from every entity under a filter that still looked applied
    — the search arm never saw ``entity`` and the re-read did not filter on it.
    """
    platform, _ = tenants
    marker = uuid.uuid4().hex
    tagged = make_fact(f"Alice runs standup {marker}", tenant=platform, entities=["Alice"])
    untagged = make_fact(f"Bob runs standup {marker}", tenant=platform, entities=["Bob"])

    async def _fake_search(query, **kwargs):
        return [{"id": tagged}, {"id": untagged}]

    monkeypatch.setattr("robothor.memory.facts.search_facts", _fake_search)
    body = controls_client_as_operator.get(f"{FACTS}?q=standup&entity=alice").json()

    assert [f["id"] for f in body["facts"]] == [tagged]


def test_a_query_still_honours_the_tenant_and_active_filters(
    controls_client_as_operator, live_db, make_fact, tenants, monkeypatch
):
    """Whatever ``search_facts`` hands back, the re-read is the gate.

    Asserted with a deliberately over-broad fake: a ranking that returned
    another tenant's fact, or an inactive one under ``active=true``, must not
    put either on the page.
    """
    platform, other = tenants
    marker = uuid.uuid4().hex
    mine = make_fact(f"Alice ships {marker}", tenant=platform)
    inactive = make_fact(f"Alice shipped {marker}", tenant=platform, active=False)
    theirs = make_fact(f"Bob ships {marker}", tenant=other)

    async def _fake_search(query, **kwargs):
        return [{"id": mine}, {"id": inactive}, {"id": theirs}]

    monkeypatch.setattr("robothor.memory.facts.search_facts", _fake_search)
    body = controls_client_as_operator.get(f"{FACTS}?q=ships").json()

    assert [f["id"] for f in body["facts"]] == [mine]


# ── preview ──────────────────────────────────────────────────────────────────


def test_preview_writes_nothing(controls_client_as_operator, live_db, make_fact, tenants, db_conn):
    platform, _ = tenants
    fact_id = make_fact("Alice prefers tea", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM memory_facts")
        before = cur.fetchone()[0]

    body = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget/preview").json()

    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM memory_facts")
        assert cur.fetchone()[0] == before
    assert _row(db_conn, fact_id)["is_active"] is True
    assert body["already_inactive"] is False
    assert body["would_deactivate"] == [fact_id]
    assert body["fact"]["id"] == fact_id


def test_preview_counts_what_cites_the_fact(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    platform, _ = tenants
    marker = uuid.uuid4().hex
    text = f"Alice prefers tea {marker}"
    fact_id = make_fact(text, tenant=platform, entities=["Alice"])
    block = f"__b14a_block_{marker}"
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO memory_episodes "
            "(tenant_id, start_time, end_time, title, summary, fact_ids) "
            "VALUES (%s, now(), now(), 'ep', 'ep', %s)",
            (platform, [fact_id]),
        )
        cur.execute(
            "INSERT INTO agent_memory_blocks (block_name, content, tenant_id) VALUES (%s, %s, %s)",
            (block, f"context: {text}", platform),
        )
    db_conn.commit()
    try:
        body = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget/preview").json()
        assert body["references"]["entities"] == ["Alice"]
        assert body["references"]["episodes"] == 1
        assert body["references"]["blocks"] == [block]
        assert body["references"]["blocks_scanned"] is True
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_memory_blocks WHERE block_name = %s", (block,))
        db_conn.commit()


def test_a_fact_too_short_to_match_anything_meaningfully_is_not_scanned(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    """``strpos(content, '') > 0`` is TRUE for every row.

    So an empty or near-empty ``fact_text`` reported every memory block on the
    instance as citing it — and a two-word fact matched any block containing
    those two words in any order of clauses. The module calls ``blocks`` the
    reference an operator cannot find any other way, and a warning that cries
    wolf is the one that gets ignored.
    """
    platform, _ = tenants
    block = f"__b14a_block_{uuid.uuid4().hex[:8]}"
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_memory_blocks (block_name, content, tenant_id) VALUES (%s, %s, %s)",
            (block, "a block with some content in it", platform),
        )
    db_conn.commit()
    try:
        for text in ("", "   ", "tea"):
            fact_id = make_fact(text, tenant=platform)
            references = controls_client_as_operator.post(
                f"{FACTS}/{fact_id}/forget/preview"
            ).json()["references"]
            assert references["blocks"] == [], text
            assert references["blocks_scanned"] is False, text
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_memory_blocks WHERE block_name = %s", (block,))
        db_conn.commit()


def test_preview_of_an_inactive_fact_says_so(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, _ = tenants
    fact_id = make_fact("Alice moved on", tenant=platform, active=False)
    body = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget/preview").json()
    assert body["already_inactive"] is True
    assert body["would_deactivate"] == []


def test_preview_of_another_tenants_fact_is_404(
    controls_client_as_operator, live_db, make_fact, tenants
):
    _, other = tenants
    fact_id = make_fact("Bob's private note", tenant=other)
    resp = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget/preview")
    assert resp.status_code == 404
    assert "Bob" not in resp.text


# ── forget ───────────────────────────────────────────────────────────────────


def test_forget_bounds_the_fact_and_audits_the_id_not_the_text(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, audit_rows
):
    platform, _ = tenants
    text = "Alice prefers tea, which is nobody else's business"
    fact_id = make_fact(text, tenant=platform)

    resp = controls_client_as_operator.post(
        f"{FACTS}/{fact_id}/forget", json={"reason": "operator asked to forget it"}
    )
    assert resp.status_code == 200

    row = _row(db_conn, fact_id)
    assert row["is_active"] is False
    assert row["valid_to"] is not None
    assert row["fact_text"] == text, "forget bounds a fact; it does not rewrite it"

    assert [r["event_type"] for r in audit_rows] == ["memory.forget"]
    details = audit_rows[0]["details"]
    assert details["fact_id"] == fact_id
    assert details["reason"] == "operator asked to forget it"
    assert "prefers tea" not in str(audit_rows[0])


def test_forget_touches_only_the_named_fact(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    """Supersession chains are not followed: the neighbour stays believed."""
    platform, _ = tenants
    target = make_fact("Alice prefers tea", tenant=platform)
    neighbour = make_fact("Alice prefers tea in the morning", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (target, neighbour))
    db_conn.commit()

    controls_client_as_operator.post(f"{FACTS}/{target}/forget", json={"reason": "duplicate"})
    assert _row(db_conn, neighbour)["is_active"] is True


def test_the_second_forget_is_a_409(controls_client_as_operator, live_db, make_fact, tenants):
    platform, _ = tenants
    fact_id = make_fact("Alice prefers tea", tenant=platform)
    assert (
        controls_client_as_operator.post(
            f"{FACTS}/{fact_id}/forget", json={"reason": "first time"}
        ).status_code
        == 200
    )
    again = controls_client_as_operator.post(
        f"{FACTS}/{fact_id}/forget", json={"reason": "second time"}
    )
    assert again.status_code == 409
    assert again.json()["detail"].strip().endswith(".")


def test_a_replaced_value_can_still_be_forgotten_once(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    """Recall shows a replaced value after the current one, so the operator
    must be able to forget it; the forget keeps its validity bound and marks
    it, and a second forget is still a 409."""
    platform, _ = tenants
    current = make_fact("Alice moved to Denver", tenant=platform)
    earlier = make_fact("Alice lives in Boston", tenant=platform, active=False)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET superseded_by = %s, valid_to = now() - interval '1 day' "
            "WHERE id = %s",
            (current, earlier),
        )
    db_conn.commit()
    before = _row(db_conn, earlier)["valid_to"]

    previous = controls_client_as_operator.get(FACTS, params={"active": "false"}).json()
    prior = next(row for row in previous["facts"] if row["id"] == earlier)
    assert prior["can_forget_replaced"] is True
    assert "decision_context" not in prior and "forgotten" not in prior
    preview = controls_client_as_operator.post(f"{FACTS}/{earlier}/forget/preview").json()
    assert preview["fact"]["read_stamp"] == prior["read_stamp"]
    resp = controls_client_as_operator.post(
        f"{FACTS}/{earlier}/forget",
        json={"reason": "wrong", "read_stamp": preview["fact"]["read_stamp"]},
    )
    assert resp.status_code == 200
    assert resp.json()["fact"]["can_forget_replaced"] is False
    assert resp.json()["fact"]["read_stamp"] != prior["read_stamp"]
    checked = controls_client_as_operator.post(f"{FACTS}/{earlier}/forget/preview").json()
    assert checked["already_inactive"] is True and checked["would_deactivate"] == []
    with db_conn.cursor() as cur:
        cur.execute("SELECT metadata, valid_to FROM memory_facts WHERE id = %s", (earlier,))
        metadata, valid_to = cur.fetchone()
    assert metadata.get("forgotten")
    assert valid_to == before
    assert _row(db_conn, current)["is_active"] is True
    again = controls_client_as_operator.post(
        f"{FACTS}/{earlier}/forget", json={"reason": "forget it again"}
    )
    assert again.status_code == 409


def test_the_preview_lists_a_replaced_value_it_would_forget(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    platform, _ = tenants
    current = make_fact("Alice moved to Denver", tenant=platform)
    earlier = make_fact("Alice lives in Boston", tenant=platform, active=False)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (current, earlier))
    db_conn.commit()
    body = controls_client_as_operator.post(f"{FACTS}/{earlier}/forget/preview").json()
    assert body["would_deactivate"] == [earlier]
    assert body["already_inactive"] is False
    assert body["replaced"] is True


def test_forgetting_another_tenants_fact_is_404_and_changes_nothing(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    _, other = tenants
    fact_id = make_fact("Bob's private note", tenant=other)
    resp = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget", json={"reason": "nosy"})
    assert resp.status_code == 404
    assert _row(db_conn, fact_id)["is_active"] is True


#: A fact private to one person, as the write path scopes it.
PRIVATE = ("user", "person:00000000-0000-0000-0000-0000000000a1")


def test_a_query_finds_a_private_fact_so_it_can_be_forgotten(
    controls_client_as_operator, live_db, make_fact, tenants, monkeypatch
):
    """The real search, not a stand-in: an admin erasing a private fact finds
    it by searching, as browsing already does. Agents never read it."""
    import httpx

    from robothor.memory import facts

    async def _no_embedding(_text: str):
        raise httpx.ConnectError("embedding service down in this test")

    monkeypatch.setattr(facts, "_embed_query", _no_embedding)
    monkeypatch.setenv("MEMORY_RERANK_ENABLED", "0")
    platform, _ = tenants
    marker = uuid.uuid4().hex
    hidden = make_fact(f"Alice's locker combination {marker}", tenant=platform, scope=PRIVATE)

    body = controls_client_as_operator.get(f"{FACTS}?q={marker}&limit=5").json()

    assert hidden in [f["id"] for f in body["facts"]]


def test_forget_bounds_a_private_fact(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, audit_rows
):
    platform, _ = tenants
    fact_id = make_fact("Alice's locker combination", tenant=platform, scope=PRIVATE)

    preview = controls_client_as_operator.post(f"{FACTS}/{fact_id}/forget/preview")
    assert preview.status_code == 200
    resp = controls_client_as_operator.post(
        f"{FACTS}/{fact_id}/forget", json={"reason": "erasure request"}
    )
    assert resp.status_code == 200
    assert _row(db_conn, fact_id)["is_active"] is False
    assert [r["event_type"] for r in audit_rows] == ["memory.forget"]


def test_forgetting_a_fact_that_does_not_exist_is_404(controls_client_as_operator, live_db):
    resp = controls_client_as_operator.post(
        f"{FACTS}/2147483647/forget", json={"reason": "not there"}
    )
    assert resp.status_code == 404


def test_the_forget_is_committed_and_visible_to_another_connection(
    controls_client_as_operator, active_teaching_account, make_fact, tenants
):
    """The one test in this file that does NOT bind ``live_db``.

    Every other test here uses a non-committing stand-in, which is what makes
    the double-forget 409 real — both requests then share one transaction. But
    it also means a regression that dropped the commit would leave this whole
    file green, and the commit is the most consequential statement in the
    module. So this one goes through the module's OWN ``get_connection``, the
    production seam that commits on a clean exit, and reads the row back on a
    SECOND connection, where an uncommitted write is invisible by construction.

    ``make_fact`` deletes the row by id afterwards, so the committed write is
    cleaned up rather than left in the test database.

    The second connection is built from ``get_config().db.dict`` — the SAME
    kwargs ``robothor.db.connection.get_pool`` passes to psycopg2 — and not
    from ``psycopg2.connect(dbname=…)``. Naming only the database left every
    other parameter to libpq's defaults, which on a developer's box means the
    Unix socket and in CI means a socket that is not there at all
    (``connection to server on socket "/var/run/postgresql/.s.PGSQL.5432"``,
    while CI's Postgres listens on TCP). A test that reaches the database a
    different way than the code does is a test about this machine.
    """
    import psycopg2

    from robothor.config import get_config

    platform, _ = tenants
    fact_id = make_fact("Alice prefers tea, and the write must survive", tenant=platform)

    assert (
        controls_client_as_operator.post(
            f"{FACTS}/{fact_id}/forget", json={"reason": "it must persist"}
        ).status_code
        == 200
    )

    elsewhere = psycopg2.connect(**get_config().db.dict)
    try:
        with elsewhere.cursor() as cur:
            cur.execute("SELECT is_active, valid_to FROM memory_facts WHERE id = %s", (fact_id,))
            is_active, valid_to = cur.fetchone()
        assert is_active is False
        assert valid_to is not None
    finally:
        elsewhere.rollback()
        elsewhere.close()


# ── edit ─────────────────────────────────────────────────────────────────────

#: ``memory_facts.embedding`` is ``vector(1024)``.
VECTOR = [0.001] * 1024


@pytest.fixture
def embeddings(monkeypatch):
    """No embedding provider in this lane: a stub that answers ``VECTOR``."""
    calls: list[str] = []

    async def _embed(text, *_args, **_kwargs):
        calls.append(text)
        return VECTOR

    monkeypatch.setattr("robothor.llm.ollama.get_embedding_async", _embed)
    return calls


def _history(db_conn, fact_id: int) -> list[dict]:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT fact_text, reason, snapshot, content_hash_at_snapshot "
            "FROM memory_facts_audit WHERE fact_id = %s ORDER BY snapshot_id",
            (fact_id,),
        )
        return [
            {"fact_text": t, "reason": r, "snapshot": s, "hash_at_snapshot": h}
            for t, r, s, h in cur.fetchall()
        ]


def _edited(db_conn, fact_id: int) -> dict:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT fact_text, entities, content_hash, metadata, updated_at, is_active, tenant_id "
            "FROM memory_facts WHERE id = %s",
            (fact_id,),
        )
        text, entities, content_hash, metadata, updated_at, is_active, tenant = cur.fetchone()
    return {
        "fact_text": text,
        "entities": list(entities or []),
        "content_hash": content_hash,
        "metadata": metadata or {},
        "updated_at": updated_at,
        "is_active": is_active,
        "tenant_id": tenant,
    }


def test_an_edit_keeps_the_original_and_marks_the_row_operator_confirmed(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, audit_rows, embeddings
):
    from robothor.memory.drift import compute_fact_hash

    platform, _ = tenants
    marker = uuid.uuid4().hex[:8]
    original = f"Alice prefers tea {marker}"
    corrected = f"Alice prefers green tea {marker}"
    fact_id = make_fact(original, tenant=platform, entities=["Alice"])

    resp = controls_client_as_operator.patch(
        f"{FACTS}/{fact_id}",
        json={
            "fact_text": corrected,
            "entities": ["Alice", "Tea"],
            "reason": "the extraction dropped a word",
        },
    )
    assert resp.status_code == 200, resp.text

    row = _edited(db_conn, fact_id)
    assert row["fact_text"] == corrected
    assert row["entities"] == ["Alice", "Tea"]
    assert row["is_active"] is True, "an edit corrects a fact; it does not bound it"
    assert row["updated_at"] is not None
    assert row["content_hash"] == compute_fact_hash(corrected, tenant_id=platform, category="fact")
    confirmed = row["metadata"]["operator_confirmed"]
    assert confirmed["by"].startswith("operator:")
    assert confirmed["at"]
    # The vector follows the text: re-embedded in the same edit, not flagged.
    assert "embedding_stale" not in row["metadata"]
    assert embeddings == [corrected]
    with db_conn.cursor() as cur:
        cur.execute("SELECT embedding::text FROM memory_facts WHERE id = %s", (fact_id,))
        stored = cur.fetchone()[0]
    assert stored is not None
    assert stored.startswith("[0.001,")

    [history] = _history(db_conn, fact_id)
    assert history["fact_text"] == original
    assert history["reason"] == "operator_edit"
    assert history["snapshot"]["fact_text"] == original
    assert history["snapshot"]["entities"] == ["Alice"]
    assert history["snapshot"]["actor"] == confirmed["by"]

    fact = resp.json()["fact"]
    assert fact["fact_text"] == corrected
    assert fact["entities"] == ["Alice", "Tea"]
    assert fact["operator_confirmed"] == confirmed

    assert [r["event_type"] for r in audit_rows] == ["memory.edit"]
    details = audit_rows[0]["details"]
    assert details["fact_id"] == fact_id
    assert details["reason"] == "the extraction dropped a word"
    assert marker not in str(audit_rows[0]), "neither the old text nor the new one"


def test_an_entities_only_edit_leaves_the_text_and_its_embedding_alone(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, embeddings
):
    platform, _ = tenants
    text = f"Bob prefers coffee {uuid.uuid4().hex[:8]}"
    fact_id = make_fact(text, tenant=platform, entities=["Bobby"])

    resp = controls_client_as_operator.patch(
        f"{FACTS}/{fact_id}", json={"entities": ["Bob"], "reason": "wrong entity name"}
    )
    assert resp.status_code == 200, resp.text
    row = _edited(db_conn, fact_id)
    assert row["fact_text"] == text
    assert row["entities"] == ["Bob"]
    assert "embedding_stale" not in row["metadata"]
    assert "operator_confirmed" in row["metadata"]
    assert _history(db_conn, fact_id)[0]["snapshot"]["entities"] == ["Bobby"]


@pytest.mark.parametrize(
    ("action", "score", "reinforcements", "marked", "expected"),
    [
        ("text", 0.9, 0, True, 0.5),
        ("text", 0.1, 0, True, 0.5),
        ("text", 1.0, 2, True, 0.6),
        ("text", 0.83, 0, False, 0.83),
        ("tags", 0.9, 0, True, 0.9),
        ("forget", 0.9, 0, True, 0.9),
    ],
)
def test_staff_change_keeps_importance_for_the_current_words(
    controls_client_as_operator,
    live_db,
    make_fact,
    tenants,
    db_conn,
    embeddings,
    action,
    score,
    reinforcements,
    marked,
    expected,
):
    from psycopg2.extras import RealDictCursor

    from robothor.memory.lifecycle import _select_unscored_facts

    platform, _ = tenants
    token = uuid.uuid4().hex[:8]
    fact_id = make_fact(f"The review is on Wednesday {token}", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET importance_score = %s, reinforcement_count = %s, "
            "metadata = CASE WHEN %s THEN jsonb_build_object('importance_scored_at', now()) "
            "ELSE '{}'::jsonb END WHERE id = %s",
            (score, reinforcements, marked, fact_id),
        )
    if action == "forget":
        response = controls_client_as_operator.post(
            f"{FACTS}/{fact_id}/forget", json={"reason": "Review withdrawn"}
        )
    else:
        change = (
            {"fact_text": f"The review is on Friday {token}"}
            if action == "text"
            else {"entities": ["Review"]}
        )
        response = controls_client_as_operator.patch(
            f"{FACTS}/{fact_id}", json={**change, "reason": "Review corrected"}
        )
    assert response.status_code == 200, response.text
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT importance_score, metadata ? 'importance_scored_at', is_active, "
            "reinforcement_count FROM memory_facts WHERE id = %s",
            (fact_id,),
        )
        after_score, after_marked, active, count = cur.fetchone()
    assert after_score == pytest.approx(expected)
    assert after_marked == (marked and action != "text")
    assert active == (action != "forget")
    assert count == reinforcements
    with db_conn.cursor(cursor_factory=RealDictCursor) as cur:
        unscored = _select_unscored_facts(cur, platform)
    assert any(fact["id"] == fact_id for fact in unscored) == (action == "text" and marked)


def test_an_edit_onto_another_active_facts_text_is_refused_and_changes_nothing(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, embeddings
):
    platform, _ = tenants
    marker = uuid.uuid4().hex[:8]
    taken = f"Alice prefers tea {marker}"
    first = make_fact(taken, tenant=platform)
    second = make_fact(f"Alice prefers coffee {marker}", tenant=platform)
    # The first edit gives ``first`` its content hash, so the index has
    # something to collide with.
    assert (
        controls_client_as_operator.patch(
            f"{FACTS}/{first}", json={"entities": ["Alice"], "reason": "tag it"}
        ).status_code
        == 200
    )

    resp = controls_client_as_operator.patch(
        f"{FACTS}/{second}", json={"fact_text": taken, "reason": "make them agree"}
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "an active fact with this text already exists"
    assert _edited(db_conn, second)["fact_text"] == f"Alice prefers coffee {marker}"
    assert _history(db_conn, second) == [], "a refused edit leaves no history row"
    # And the transaction is still usable: the refusal did not poison it.
    assert _edited(db_conn, first)["fact_text"] == taken


def test_editing_an_inactive_fact_is_409_and_writes_nothing(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, embeddings
):
    platform, _ = tenants
    fact_id = make_fact("Alice moved on", tenant=platform, active=False)
    resp = controls_client_as_operator.patch(
        f"{FACTS}/{fact_id}", json={"fact_text": "Alice moved teams", "reason": "typo"}
    )
    assert resp.status_code == 409
    assert _edited(db_conn, fact_id)["fact_text"] == "Alice moved on"
    assert _history(db_conn, fact_id) == []


def test_editing_another_tenants_fact_is_404_and_changes_nothing(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, embeddings
):
    _, other = tenants
    fact_id = make_fact("Bob's private note", tenant=other)
    resp = controls_client_as_operator.patch(
        f"{FACTS}/{fact_id}", json={"fact_text": "rewritten", "reason": "nosy"}
    )
    assert resp.status_code == 404
    assert "Bob" not in resp.text
    assert _edited(db_conn, fact_id)["fact_text"] == "Bob's private note"
    assert _history(db_conn, fact_id) == []


def test_the_listing_carries_the_operator_confirmation(
    controls_client_as_operator, live_db, make_fact, tenants
):
    platform, _ = tenants
    marker = uuid.uuid4().hex[:8]
    edited = make_fact(f"Alice prefers tea {marker}", tenant=platform)
    untouched = make_fact(f"Bob prefers coffee {marker}", tenant=platform)
    controls_client_as_operator.patch(
        f"{FACTS}/{edited}", json={"entities": ["Alice"], "reason": "tag it"}
    )

    facts = {
        f["id"]: f for f in controls_client_as_operator.get(f"{FACTS}?limit=200").json()["facts"]
    }
    assert facts[edited]["operator_confirmed"]["by"].startswith("operator:")
    assert facts[untouched]["operator_confirmed"] is None


def test_the_listing_says_when_an_edit_could_not_be_embedded(
    controls_client_as_operator, live_db, make_fact, tenants, monkeypatch
):
    platform, _ = tenants
    marker = uuid.uuid4().hex[:8]

    async def _unreachable(*_args, **_kwargs):
        raise ConnectionError("embedding provider unreachable")

    monkeypatch.setattr("robothor.llm.ollama.get_embedding_async", _unreachable)
    stale = make_fact(f"Alice prefers tea {marker}", tenant=platform)
    fresh = make_fact(f"Bob prefers coffee {marker}", tenant=platform)
    controls_client_as_operator.patch(
        f"{FACTS}/{stale}",
        json={"fact_text": f"Alice prefers green tea {marker}", "reason": "a word was lost"},
    )

    facts = {
        f["id"]: f for f in controls_client_as_operator.get(f"{FACTS}?limit=200").json()["facts"]
    }
    assert facts[stale]["embedding_stale"] is True
    assert facts[fresh]["embedding_stale"] is False


def test_live_role_demotion_and_disable_immediately_block_memory_facts(
    _controls_auth_key, db_conn, make_fact, tenants, monkeypatch
):
    """Real PostgreSQL live role revocation: an existing valid Bearer token is
    refused the instant the caller's ``user_accounts`` row is demoted or disabled."""
    from bridge_service import app as bridge_app
    from fastapi.testclient import TestClient
    from routers import memory_facts
    from routers.controls import PLATFORM_TENANT

    from robothor.auth import accounts, tokens

    @contextmanager
    def _conn():
        yield db_conn

    monkeypatch.setattr(memory_facts, "get_connection", _conn)
    monkeypatch.setattr(accounts, "get_connection", _conn)

    email = f"revoke-{uuid.uuid4().hex[:8]}@example.com"
    fact_id = make_fact(f"Revocation probe {uuid.uuid4().hex[:8]}", tenant=PLATFORM_TENANT)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_accounts (tenant_id, email, display_name, role, status) "
            "VALUES (%s, %s, 'Revoke Test', 'admin', 'active') RETURNING id",
            (PLATFORM_TENANT, email),
        )
        user_id = str(cur.fetchone()[0])
    db_conn.commit()

    try:
        token = tokens.issue_access_token(user_id, PLATFORM_TENANT, "admin")
        client = TestClient(bridge_app)
        client.headers.update({"Authorization": f"Bearer {token}"})

        # Active admin succeeds.
        assert client.get(f"{FACTS}?limit=5").status_code == 200

        # Live demotion to member immediately blocks every memory route.
        with db_conn.cursor() as cur:
            cur.execute("UPDATE user_accounts SET role = 'member' WHERE id = %s", (user_id,))
        db_conn.commit()
        assert client.get(f"{FACTS}?limit=5").status_code == 403
        assert (
            client.post(f"{FACTS}/{fact_id}/forget", json={"reason": "revoked"}).status_code == 403
        )
        assert (
            client.patch(
                f"{FACTS}/{fact_id}", json={"fact_text": "unauthorized", "reason": "revoked"}
            ).status_code
            == 403
        )

        # Restore admin -> succeeds again; then disable -> immediately blocked.
        with db_conn.cursor() as cur:
            cur.execute("UPDATE user_accounts SET role = 'admin' WHERE id = %s", (user_id,))
        db_conn.commit()
        assert client.get(f"{FACTS}?limit=5").status_code == 200

        with db_conn.cursor() as cur:
            cur.execute("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (user_id,))
        db_conn.commit()
        assert client.get(f"{FACTS}?limit=5").status_code == 403
        assert client.post(f"{FACTS}/{fact_id}/forget/preview").status_code == 403
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM user_accounts WHERE id = %s", (user_id,))
        db_conn.commit()


def test_forget_retires_only_proven_linked_summary_and_derived_rows(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    platform, _ = tenants
    original = make_fact("The review is on Wednesday.", tenant=platform, active=False)
    sibling = make_fact("The review needs a printed agenda.", tenant=platform, active=False)
    summary = make_fact("The review is on Wednesday with an agenda.", tenant=platform)
    independent = make_fact("The checklist is in the cabinet.", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET source_type = 'consolidation', "
            "source_content = '[consolidated from similar facts]', "
            "metadata = jsonb_build_object('source_fact_ids', %s::int[]) WHERE id = %s",
            ([original, sibling], summary),
        )
        cur.execute(
            "UPDATE memory_facts SET superseded_by = %s WHERE id = ANY(%s)",
            (summary, [original, sibling]),
        )
        for source, label in ((summary, "linked"), (independent, "independent")):
            cur.execute(
                "INSERT INTO memory_episodes (tenant_id, start_time, end_time, title, summary, fact_ids) "
                "VALUES (%s, now(), now(), %s, %s, %s)",
                (platform, label, label, [source]),
            )
            cur.execute(
                "INSERT INTO memory_insights (tenant_id, insight_text, source_fact_ids) "
                "VALUES (%s, %s, %s)",
                (platform, label, [source]),
            )
    db_conn.commit()
    try:
        preview = controls_client_as_operator.post(f"{FACTS}/{original}/forget/preview")
        assert preview.status_code == 200, preview.text
        assert preview.json()["would_deactivate"] == [original, summary]
        assert preview.json()["references"]["archived_inputs"] == 1
        assert "printed agenda" not in preview.text
        assert preview.json()["references"]["episodes"] == 1
        assert preview.json()["references"]["insights"] == 1
        assert _row(db_conn, summary)["is_active"] is True
        result = controls_client_as_operator.post(
            f"{FACTS}/{original}/forget", json={"reason": "corrected source"}
        )
        assert result.status_code == 200, result.text
        assert result.json()["withdrawn_summary_ids"] == [summary]
        assert _row(db_conn, summary)["is_active"] is False
        assert _row(db_conn, sibling)["is_active"] is False
        assert _row(db_conn, independent)["is_active"] is True
        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT title, is_active FROM memory_episodes WHERE fact_ids && %s ORDER BY title",
                ([summary, independent],),
            )
            assert cur.fetchall() == [("independent", True), ("linked", False)]
            cur.execute(
                "SELECT insight_text, is_active FROM memory_insights WHERE tenant_id = %s "
                "AND source_fact_ids && %s::int[] ORDER BY insight_text",
                (platform, [summary, independent]),
            )
            assert cur.fetchall() == [("independent", True), ("linked", False)]
    finally:
        with db_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM memory_insights WHERE tenant_id = %s AND source_fact_ids && %s::int[]",
                (platform, [summary, independent]),
            )
        db_conn.commit()


def test_edit_current_summary_retires_derived_citations_but_keeps_independent_fact(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, embeddings
):
    platform, _ = tenants
    original = make_fact("The review is on Wednesday.", tenant=platform, active=False)
    summary = make_fact("The review is on Wednesday with an agenda.", tenant=platform)
    independent = make_fact("The checklist is in the cabinet.", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET source_type = 'consolidation', "
            "source_content = '[consolidated from similar facts]', "
            "metadata = jsonb_build_object('source_fact_ids', %s::int[]) WHERE id = %s",
            ([original], summary),
        )
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (summary, original))
        for source, label in ((original, "linked"), (independent, "independent")):
            cur.execute(
                "INSERT INTO memory_insights (tenant_id, insight_text, source_fact_ids) "
                "VALUES (%s, %s, %s)",
                (platform, label, [source]),
            )
    db_conn.commit()
    try:
        result = controls_client_as_operator.patch(
            f"{FACTS}/{summary}",
            json={
                "fact_text": "The review is on Friday with an agenda.",
                "reason": "reviewed date",
            },
        )
        assert result.status_code == 200, result.text
        assert _row(db_conn, summary)["fact_text"] == "The review is on Friday with an agenda."
        assert _row(db_conn, independent)["is_active"] is True
        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT insight_text, is_active FROM memory_insights WHERE tenant_id = %s "
                "AND source_fact_ids && %s::int[] ORDER BY insight_text",
                (platform, [original, independent]),
            )
            assert cur.fetchall() == [("independent", True), ("linked", False)]
    finally:
        with db_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM memory_insights WHERE tenant_id = %s AND source_fact_ids && %s::int[]",
                (platform, [original, independent]),
            )
        db_conn.commit()


def test_legacy_pointer_withdraws_only_its_generated_successor(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    platform, _ = tenants
    source = make_fact("The review is on Wednesday.", tenant=platform, active=False)
    legacy = make_fact("The review is on Wednesday with an agenda.", tenant=platform)
    independent = make_fact("The review is on Wednesday in another room.", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET source_type = 'consolidation', "
            "source_content = '[consolidated from similar facts]', metadata = '{}'::jsonb "
            "WHERE id = %s",
            (legacy,),
        )
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (legacy, source))
    db_conn.commit()
    preview = controls_client_as_operator.post(f"{FACTS}/{source}/forget/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["would_deactivate"] == [source, legacy]
    response = controls_client_as_operator.post(
        f"{FACTS}/{source}/forget", json={"reason": "reviewed old source"}
    )
    assert response.status_code == 200, response.text
    assert _row(db_conn, legacy)["is_active"] is False
    assert _row(db_conn, independent)["is_active"] is True


def test_a_separately_confirmed_summary_is_not_automatically_retired(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    platform, _ = tenants
    source = make_fact("The review is on Wednesday.", tenant=platform, active=False)
    confirmed = make_fact("The review remains on Wednesday.", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET source_type = 'consolidation', "
            "source_content = '[consolidated from similar facts]', "
            "metadata = jsonb_build_object('source_fact_ids', %s::int[], "
            "'operator_confirmed', jsonb_build_object('at', now())) WHERE id = %s",
            ([source], confirmed),
        )
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (confirmed, source))
    db_conn.commit()
    response = controls_client_as_operator.post(
        f"{FACTS}/{source}/forget", json={"reason": "reviewed old source"}
    )
    assert response.status_code == 200, response.text
    assert _row(db_conn, confirmed)["is_active"] is True


def test_fresh_ordinary_lexical_reader_skips_withdrawn_summary(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, monkeypatch
):
    import asyncio
    from unittest.mock import AsyncMock

    from robothor.memory import facts

    platform, _ = tenants
    source = make_fact("The review is on Wednesday.", tenant=platform, active=False)
    summary = make_fact("The review is on Wednesday with an agenda.", tenant=platform)
    independent = make_fact("The checklist is in the cabinet.", tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE memory_facts SET source_type = 'consolidation', "
            "source_content = '[consolidated from similar facts]', "
            "metadata = jsonb_build_object('source_fact_ids', %s::int[]) WHERE id = %s",
            ([source], summary),
        )
        cur.execute("UPDATE memory_facts SET superseded_by = %s WHERE id = %s", (summary, source))
    db_conn.commit()
    response = controls_client_as_operator.post(
        f"{FACTS}/{source}/forget", json={"reason": "reviewed old source"}
    )
    assert response.status_code == 200, response.text
    db_conn.commit()
    monkeypatch.setattr(facts, "_embed_query", AsyncMock(return_value=None))

    def read(query):
        return asyncio.run(
            facts.search_facts(
                query,
                limit=10,
                tenant_id=platform,
                use_reranker=False,
                include_segments=False,
                include_graph=False,
            )
        )

    assert summary not in {row["id"] for row in read("review Wednesday")}
    assert independent in {row["id"] for row in read("checklist cabinet")}


def test_a_stale_edit_and_forget_cannot_replace_a_newer_decision(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    from routers import memory_facts

    platform, _ = tenants
    edit_id = make_fact("The project review is on Wednesday.", tenant=platform)
    forget_id = make_fact("The packing checklist has twelve steps.", tenant=platform)

    def stamp(identifier: int) -> str:
        with db_conn.cursor() as cur:
            return memory_facts._load(cur, identifier, platform).get("read_stamp") or ""

    before_edit = stamp(edit_id)
    first = controls_client_as_operator.patch(
        f"{FACTS}/{edit_id}",
        json={
            "entities": ["Project", "Review"],
            "reason": "Staff corrected the names",
            "read_stamp": before_edit,
        },
    )
    assert first.status_code == 200, first.text
    stale_edit = controls_client_as_operator.patch(
        f"{FACTS}/{edit_id}",
        json={
            "entities": ["Project", "Archive"],
            "reason": "Earlier draft arrived late",
            "read_stamp": before_edit,
        },
    )
    assert stale_edit.status_code == 412, stale_edit.text
    with db_conn.cursor() as cur:
        assert memory_facts._load(cur, edit_id, platform)["entities"] == ["Project", "Review"]

    before_forget = stamp(forget_id)
    newer = controls_client_as_operator.patch(
        f"{FACTS}/{forget_id}",
        json={
            "entities": ["Checklist", "Current"],
            "reason": "Staff revised the source",
            "read_stamp": before_forget,
        },
    )
    assert newer.status_code == 200, newer.text
    stale_forget = controls_client_as_operator.post(
        f"{FACTS}/{forget_id}/forget",
        json={"reason": "Earlier preview arrived late", "read_stamp": before_forget},
    )
    assert stale_forget.status_code == 412, stale_forget.text
    with db_conn.cursor() as cur:
        row = memory_facts._load(cur, forget_id, platform)
        assert row["is_active"] is True
        assert row["entities"] == ["Checklist", "Current"]


def test_older_direct_client_without_a_stamp_keeps_its_existing_write_contract(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn
):
    from routers import memory_facts

    platform, _ = tenants
    identifier = make_fact("The project review has an agenda.", tenant=platform)
    result = controls_client_as_operator.patch(
        f"{FACTS}/{identifier}", json={"entities": ["Project"], "reason": "Ordinary older client"}
    )
    assert result.status_code == 200, result.text
    with db_conn.cursor() as cur:
        assert memory_facts._load(cur, identifier, platform)["entities"] == ["Project"]


def test_reconfirmed_fact_keeps_its_episode_until_a_reviewed_change(
    controls_client_as_operator, live_db, make_fact, tenants, db_conn, audit_rows
):
    platform, _ = tenants
    fact = make_fact("Use the printed workshop schedule.", tenant=platform, entities=["Workshop"])
    client = controls_client_as_operator
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO memory_episodes (tenant_id, start_time, end_time, title, summary, fact_ids) "
            "VALUES (%s, now(), now(), 'Workshop', 'Use the printed schedule', %s) RETURNING id",
            (platform, [fact]),
        )
        episode = cur.fetchone()[0]

    def still_current():
        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT is_active FROM memory_episodes WHERE tenant_id = %s AND id = %s",
                (platform, episode),
            )
            return cur.fetchone()[0]

    preview = client.post(f"{FACTS}/{fact}/forget/preview").json()
    assert preview["references"]["episodes"] == 1
    opened = preview["fact"]["read_stamp"]
    same = client.patch(
        f"{FACTS}/{fact}",
        json={"entities": ["Workshop"], "reason": "Rechecked the schedule", "read_stamp": opened},
    )
    assert same.status_code == 200 and still_current()
    current = same.json()["fact"]["read_stamp"]
    assert current != opened
    stale = {"reason": "Old draft", "read_stamp": opened}
    edit = client.patch(f"{FACTS}/{fact}", json={**stale, "entities": ["Former team"]})
    forget = client.post(f"{FACTS}/{fact}/forget", json=stale)
    assert edit.status_code == forget.status_code == 412
    assert still_current() and _row(db_conn, fact)["is_active"]
    assert [event["event_type"] for event in audit_rows] == ["memory.edit"]
    reviewed = client.patch(
        f"{FACTS}/{fact}",
        json={
            "entities": ["New team"],
            "reason": "Reviewed the current row",
            "read_stamp": current,
        },
    )
    assert reviewed.status_code == 200
    assert not still_current()
    assert [event["event_type"] for event in audit_rows] == ["memory.edit", "memory.edit"]


@pytest.mark.parametrize("operation", ["forget", "edit"])
@pytest.mark.parametrize(
    "original,copy_text,other_text,words",
    [
        (
            "The user helps Morgan.",
            "The assistant confirmed that the user helps Morgan.",
            "Morgan helps the user.",
            "I help Morgan and Morgan helps me. Keep the paper dry.",
        ),
        (
            "The user is Morgan's backup.",
            "The assistant confirmed that the user is Morgan's backup.",
            "Morgan is the user's backup.",
            "I am Morgan's backup and Morgan is mine. Keep the paper dry.",
        ),
        (
            "The user is Morgan's backup.",
            "Morgan's backup is you.",
            "Morgan is your backup.",
            "I am Morgan's backup and Morgan is mine. Keep the paper dry.",
        ),
        (
            "Use the left shelf.",
            "The left shelf is recommended.",
            "The user works in Boston.",
            "Use the left shelf. Keep the paper dry. I work in Boston.",
        ),
        (
            "The user stored the stamp roll in the west drawer on March 2, 2026.",
            "The assistant recommended the user to store the stamp roll in the west drawer.",
            "The assistant recommended Morgan to store the stamp roll in the west drawer.",
            "I stored the stamp roll in the west drawer on March 2, 2026. Keep the paper dry.",
        ),
        (
            "The user said the return flight is on Friday at noon.",
            "The assistant said the return flight is on Friday.",
            "The user's daughter has a return flight on Friday.",
            "We both travel back on Friday. My flight is at noon. Keep the paper dry.",
        ),
        (
            "The user has a dog.",
            "The assistant confirmed the user has a dog.",
            "The user's daughter has a dog.",
            "My daughter and I each have a dog. Keep the paper dry.",
        ),
        (
            "The user's daughter has a dog.",
            "The assistant confirmed the user's daughter has a dog.",
            "The user has a dog.",
            "My daughter and I each have a dog. Keep the paper dry.",
        ),
        (
            "The user has a ticket from Denver to Boston.",
            "The assistant confirmed the user has a ticket from Denver to Boston.",
            "The user has a ticket to Denver from Boston.",
            "I have my Denver to Boston ticket and my return ticket. Keep the paper dry.",
        ),
        (
            "The assistant recommended the user to keep the red box on the top shelf.",
            "The assistant recommended the user to keep the red box on the top shelf!",
            "The user put the red box on the top shelf of the west cabinet.",
            "The top shelf was suggested. I put it in the west cabinet. Keep the paper dry.",
        ),
    ],
)
def test_preview_includes_same_turn_copies_and_their_dependents(
    controls_client_as_operator,
    live_db,
    make_fact,
    tenants,
    db_conn,
    operation,
    original,
    copy_text,
    other_text,
    words,
):
    from psycopg2.extras import Json

    platform, _ = tenants
    key = "chat:" + uuid.uuid4().hex
    separate = "Keep the paper dry."
    target = make_fact(original, tenant=platform)
    copied = make_fact(copy_text, tenant=platform)
    independent = make_fact(separate, tenant=platform)
    second_copy = make_fact("The user said keep the paper dry.", tenant=platform)
    other = make_fact(other_text, tenant=platform)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO chat_sessions (tenant_id, session_key, channel) "
            "VALUES (%s, %s, 'webchat') RETURNING id",
            (platform, key),
        )
        session_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO chat_messages (session_id, message) VALUES (%s, %s) RETURNING id",
            (
                session_id,
                Json({"role": "user", "content": words}),
            ),
        )
        turn = cur.fetchone()[0]
        source = {
            "kind": "conversation",
            "ref": key,
            "turn_refs": [turn],
            "start_ref": turn,
            "end_ref": turn,
        }
        cur.execute(
            "UPDATE memory_facts SET source_type='conversation', source_content=%s, metadata=%s "
            "WHERE id=ANY(%s)",
            (
                f"conversation:{key}#{turn}-{turn}",
                Json({"extraction": "conversation", "source": source}),
                [target, copied, independent, second_copy, other],
            ),
        )
        cur.execute(
            "INSERT INTO memory_episodes "
            "(tenant_id, start_time, end_time, title, summary, fact_ids) "
            "VALUES (%s, now(), now(), 'ep', 'ep', %s) RETURNING id",
            (platform, [copied]),
        )
        episode = cur.fetchone()[0]
    try:
        url = f"{FACTS}/{target}/forget"
        body = controls_client_as_operator.post(url + "/preview").json()
        assert _row(db_conn, copied)["is_active"] is True
        assert body["would_deactivate"] == [target, copied]
        assert body["references"]["episodes"] == 1
        if operation == "forget":
            result = controls_client_as_operator.post(url, json={"reason": "outdated"})
        else:
            result = controls_client_as_operator.patch(
                f"{FACTS}/{target}",
                json={"fact_text": "Use the right shelf.", "reason": "outdated"},
            )
        assert result.status_code == 200, result.text
        assert result.json()["withdrawn_copy_ids"] == [copied]
        assert result.json()["withdrawn_summary_ids"] == []
        assert _row(db_conn, other)["is_active"] is True
        assert _row(db_conn, copied)["is_active"] is False
        assert _row(db_conn, independent)["is_active"] is True
        with db_conn.cursor() as cur:
            cur.execute("SELECT is_active FROM memory_episodes WHERE id=%s", (episode,))
            assert not cur.fetchone()[0]

        # Removing one statement already withheld the whole chat turn.
        # A second withdrawal must still find copies of the other claim.
        assert _row(db_conn, second_copy)["is_active"] is True
        second = f"{FACTS}/{independent}/forget"
        preview = controls_client_as_operator.post(second + "/preview").json()
        assert preview["would_deactivate"] == [independent, second_copy]
        removed = controls_client_as_operator.post(second, json={"reason": "outdated"})
        assert removed.status_code == 200, removed.text
        assert removed.json()["withdrawn_copy_ids"] == [second_copy]
        assert _row(db_conn, second_copy)["is_active"] is False
        assert _row(db_conn, other)["is_active"] is True
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM chat_messages WHERE session_id=%s", (session_id,))
            cur.execute("DELETE FROM chat_sessions WHERE id=%s", (session_id,))
