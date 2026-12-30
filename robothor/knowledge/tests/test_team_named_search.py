"""Named shared articles remain distinct in ordinary Knowledge search."""

from __future__ import annotations

import uuid

import pytest

from robothor.knowledge import team

pytestmark = pytest.mark.integration


@pytest.fixture
def articles(db_conn, mock_get_connection, monkeypatch):
    name = f"test-named-knowledge-{uuid.uuid4().hex}"
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants(id,display_name) VALUES (%s,'Named articles')", (name,)
        )

    unit = [1.0] + [0.0] * 1023
    monkeypatch.setattr(team, "_embed_text", lambda _text: unit)

    def add(
        title: str,
        body: str,
        *,
        vector: bool = False,
        similarity: float | None = None,
        staff_only: bool = False,
        removed: bool = False,
    ) -> str:
        entry_id = str(uuid.uuid4())
        embedding = unit if vector else None
        if similarity is not None:
            # Orthogonal second component keeps cosine similarity exact.
            embedding = [similarity, (1 - similarity**2) ** 0.5] + [0.0] * 1022
        with db_conn.cursor() as cur:
            cur.execute(
                """INSERT INTO team_knowledge_items
                (tenant_id,id,version,title,body,staff_only,removed,updated_by,source,embedding)
                VALUES (%s,%s,1,%s,%s,%s,%s,'Synthetic editor','knowledge_page',%s::vector)""",
                (
                    name,
                    entry_id,
                    title,
                    body,
                    staff_only,
                    removed,
                    team._embedding_literal(embedding),
                ),
            )
        return entry_id

    return name, add


def test_unique_complete_title_stays_first_when_other_article_matches_both_legs(articles):
    name, add = articles
    named = add("Amber Orchard Manual", "The blue ledger closes Friday.")
    other = add("Ledger Index", "Amber Orchard Manual ledger directory.", vector=True)

    hits = team.search_team_knowledge(tenant_id=name, query="Amber Orchard Manual ledger", limit=2)
    assert [hit["id"] for hit in hits] == [named, other]
    assert [
        hit["id"]
        for hit in team.search_team_knowledge(
            tenant_id=name, query="Amber Orchard Manual ledger", limit=1
        )
    ] == [named]


def test_identical_current_titles_do_not_select_one_for_single_article_delivery(articles):
    name, add = articles
    add("Shared Maintenance Notes", "Blue binder is current.")
    add("Shared Maintenance Notes", "Green binder is current.")

    assert (
        team.search_team_knowledge(tenant_id=name, query="Shared Maintenance Notes", limit=1) == []
    )


def test_removed_and_nonshared_rows_do_not_create_title_ambiguity(articles):
    name, add = articles
    current = add("Shared Maintenance Notes", "Blue binder is current.")
    add("Shared Maintenance Notes", "Old binder.", removed=True)
    add("Shared Maintenance Notes", "Internal draft.", staff_only=True)

    assert [
        hit["id"]
        for hit in team.search_team_knowledge(
            tenant_id=name, query="Shared Maintenance Notes", limit=1
        )
    ] == [current]


def test_longer_complete_title_wins_over_its_shorter_phrase(articles):
    name, add = articles
    add("Amber Orchard", "General notes.")
    longer = add("Amber Orchard Manual", "The blue ledger closes Friday.")

    assert [
        hit["id"]
        for hit in team.search_team_knowledge(
            tenant_id=name, query="Find the Amber Orchard Manual", limit=1
        )
    ] == [longer]


def test_distinct_named_articles_remain_available_to_multi_result_search(articles):
    name, add = articles
    first = add("Amber Orchard Manual", "Blue ledger guidance.")
    second = add("Green Ledger Guide", "Green ledger guidance.")

    hits = team.search_team_knowledge(
        tenant_id=name, query="Amber Orchard Manual and Green Ledger Guide", limit=3
    )
    assert {hit["id"] for hit in hits} == {first, second}


def test_postgres_title_normalization_recognizes_complete_name(articles):
    name, add = articles
    named = add("Running Guide", "Keep the blue index current.")
    add("Index Notes", "Run guide index entries.", vector=True)

    assert [
        hit["id"]
        for hit in team.search_team_knowledge(
            tenant_id=name, query="Where is the run guide index?", limit=1
        )
    ] == [named]


@pytest.mark.parametrize(
    ("top", "next_best", "send"),
    [
        (0.52, None, False),
        (0.61, 0.59, False),
        (0.78, 0.77, False),
        (0.78, 0.61, True),
        (0.78, None, True),
    ],
)
def test_one_article_guidance_needs_a_clear_semantic_match(articles, top, next_best, send):
    name, add = articles
    winner = add("Parcel handling", "Use the blue ledger.", similarity=top)
    if next_best is not None:
        add("Delivery options", "Use the orange ledger.", similarity=next_best)
    query = "Where should I record a shipment?"
    # An explicit multi-result search can show possible references.
    candidates = team.search_team_knowledge(tenant_id=name, query=query, limit=3)
    assert candidates[0]["id"] == winner

    selected = team.search_team_knowledge(tenant_id=name, query=query, limit=1)
    assert [hit["id"] for hit in selected] == ([winner] if send else [])


def test_nonshared_or_removed_runner_up_cannot_suppress_clear_shared_match(articles):
    name, add = articles
    winner = add("Parcel handling", "Use the blue ledger.", similarity=0.78)
    add("Delivery options", "Draft", similarity=0.77, staff_only=True)
    add("Past delivery options", "Old", similarity=0.76, removed=True)

    assert [
        hit["id"]
        for hit in team.search_team_knowledge(
            tenant_id=name, query="Where should I record a shipment?", limit=1
        )
    ] == [winner]


def test_do_not_choose_between_two_named_documents_for_one_slot(articles):
    name, add = articles
    add("Amber Orchard Manual", "Blue ledger guidance.")
    add("Green Ledger Guide", "Green ledger guidance.", vector=True)

    assert (
        team.search_team_knowledge(
            tenant_id=name, query="Compare Amber Orchard Manual and Green Ledger Guide", limit=1
        )
        == []
    )


def test_an_unanswered_detail_does_not_auto_publish_an_article(articles, monkeypatch):
    from robothor.engine import services
    from robothor.engine.tools.handlers.memory import _with_team_guidance

    tenant, add = articles
    named = add("Parcel handling", "Record packages in the blue ledger.", vector=True)
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    fact = {"id": 5, "fact_text": "The freight quote is pending."}
    calls = []

    def embed(text):
        calls.append(text)
        return [1.0] + [0.0] * 1023

    monkeypatch.setattr(team, "_embed_text", embed)
    for question in ("What does parcel handling cost?", "Where can I get an estimate?"):
        assert _with_team_guidance(tenant, {"query": question, "limit": 1}, [fact]) == [fact]
    assert not calls  # ordinary recall already computed its own query embedding
    direct = _with_team_guidance(tenant, {"query": "Parcel handling", "limit": 1}, [fact])
    assert direct[0]["knowledge_id"] == named
    assert "current staff guidance" in direct[0]["fact_text"].lower()
    assert not calls


def test_a_document_search_formats_the_query_but_does_not_claim_an_answer(articles, monkeypatch):
    from robothor.engine import services
    from robothor.engine.tools.handlers.memory import _with_team_guidance

    tenant, add = articles
    target = add("Parcel handling", "Record packages in the blue ledger.", vector=True)
    query = "Where do we register deliveries?"
    calls = []

    def embed(text):
        calls.append(text)
        return [1.0] + [0.0] * 1023

    monkeypatch.setattr(team, "_embed_text", embed)
    monkeypatch.setattr(team.llm_client, "_embedding_model", lambda: "qwen3-embedding:0.6b")
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    rows = _with_team_guidance(tenant, {"source": "team_knowledge", "query": query}, [])
    assert calls == [team.llm_client.format_embedding_query(query)]
    assert [r["knowledge_id"] for r in rows] == [target]
    assert "reference" in rows[0]["fact_text"].lower()
    assert "current staff guidance" not in rows[0]["fact_text"].lower()
