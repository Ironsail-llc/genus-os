"""The one write path on real Postgres, with the models replaced by strict fakes.

One scratch database is built from the full migration chain (the graph
foundation and the graph keys included) for the whole module, and every table
the write path touches is emptied before each test, so nothing here reads or
writes the shared test database.

The model fakes are strict: extraction answers only the fact-extraction schema
and is validated against it, classification answers only the classification
schema, and anything else fails the test. Embeddings are deterministic vectors
the tests place on purpose (two texts are "similar" only when a test says so).

Acceptance criteria, each with its own test:

* each relation's evidence is the fact it came from, in a multi-fact batch;
* ``store_memory`` contradicting an operator-confirmed fact leaves it active;
* external content yields facts AND edges with external origin, and an
  assistant turn paraphrasing it is agent-generated, never user-stated;
* an extraction failure still stores the raw content and reports the failure.
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import hashlib
import json
import math
import os
import random
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import jsonschema
import psycopg2
import pytest

from robothor.memory.graph_schema import Origin

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

TENANT = "test-tenant"
OTHER = "other-tenant"
ALICE = "6f1c1b7e-0000-4000-8000-000000000001"
BOB = "6f1c1b7e-0000-4000-8000-000000000002"
#: Private scopes name their owner the conversation-segments way.
ALICE_P = f"person:{ALICE}"
BOB_P = f"person:{BOB}"
DIM = 1024
#: A webchat member's own conversation (``chat.derive_user_session_key``).
KEY = "agent:main:user:member-1"

_TABLES = (
    "memory_episodes",
    "memory_insights",
    "memory_mentions",
    "memory_relation_evidence",
    "memory_resolution_decisions",
    "memory_relations",
    "memory_conflict_decisions",
    "memory_facts_audit",
    "memory_entities",
    "memory_facts",
    "memory_write_jobs",
    "agent_breadcrumbs",
    "contact_identifiers",
    "crm_people",
    "crm_companies",
    "chat_messages",
    "chat_sessions",
    "ingested_items",
)


# ═══ the database ════════════════════════════════════════════════════════


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """One scratch database, fully migrated, for the module."""
    from robothor.db.migrate import _discover, _strip_outer_transaction

    admin = os.environ.get("ROBOTHOR_TEST_ADMIN_DSN", f"dbname=postgres user={getpass.getuser()}")
    name = f"scratch_wp_{uuid.uuid4().hex[:8]}"
    try:
        root = psycopg2.connect(admin)
    except psycopg2.OperationalError as exc:  # pragma: no cover - environment
        pytest.skip(f"no Postgres for integration tests: {exc}")
    root.autocommit = True
    with root.cursor() as cur:
        cur.execute(f"CREATE DATABASE {name}")
    root.close()
    parts = dict(psycopg2.extensions.parse_dsn(admin))
    parts["dbname"] = name
    dsn = " ".join(f"{k}={v}" for k, v in parts.items())
    db = psycopg2.connect(dsn)
    db.autocommit = True
    with db.cursor() as cur:
        for ext in ("vector", "pgcrypto", '"uuid-ossp"'):
            with contextlib.suppress(Exception):
                cur.execute(f"CREATE EXTENSION IF NOT EXISTS {ext}")
        for m in _discover():
            cur.execute(_strip_outer_transaction(m.path.read_text()))
        for tenant in (TENANT, OTHER):
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Test') "
                "ON CONFLICT DO NOTHING",
                (tenant,),
            )
    db.close()
    yield dsn
    root = psycopg2.connect(admin)
    root.autocommit = True
    with root.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (name,)
        )
        cur.execute(f"DROP DATABASE IF EXISTS {name}")
    root.close()


class DB:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.conn = psycopg2.connect(dsn)
        self.conn.autocommit = True

    def q(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        rows = self.q(sql, params)
        return rows[0][0] if rows else None

    def facts(self, tenant: str = TENANT) -> list[dict[str, Any]]:
        with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT id, fact_text, category, entities, is_active, origin, event_time, "
                "scope_kind, scope_id, person_id::text AS person_id, metadata, source_channel, "
                "superseded_by FROM memory_facts WHERE tenant_id = %s ORDER BY id",
                (tenant,),
            )
            return [dict(r) for r in cur.fetchall()]

    def fact_id(self, text: str, tenant: str = TENANT) -> int:
        return int(
            self.one(
                "SELECT id FROM memory_facts WHERE tenant_id = %s AND fact_text = %s "
                "ORDER BY id DESC LIMIT 1",
                (tenant, text),
            )
        )

    def edges(self, tenant: str = TENANT) -> list[dict[str, Any]]:
        with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT r.id, s.name AS source, t.name AS target, r.relation_type, r.predicate, "
                "r.origin, r.fact_id, ARRAY(SELECT e.fact_id FROM memory_relation_evidence e "
                "WHERE e.relation_id = r.id ORDER BY e.fact_id) AS evidence "
                "FROM memory_relations r JOIN memory_entities s ON s.id = r.source_entity_id "
                "JOIN memory_entities t ON t.id = r.target_entity_id WHERE r.tenant_id = %s "
                "ORDER BY r.id",
                (tenant,),
            )
            return [dict(r) for r in cur.fetchall()]

    def mentions(self, fact_id: int) -> list[tuple[str, str | None, int | None]]:
        return [
            (r[0], r[1], r[2])
            for r in self.q(
                "SELECT surface_form, entity_type, entity_id FROM memory_mentions "
                "WHERE fact_id = %s ORDER BY id",
                (fact_id,),
            )
        ]

    def entity(self, name: str, etype: str = "person", tenant: str = TENANT) -> int:
        return int(
            self.one(
                "INSERT INTO memory_entities (name, entity_type, tenant_id) VALUES (%s, %s, %s) "
                "RETURNING id",
                (name, etype, tenant),
            )
        )


# ═══ the models ══════════════════════════════════════════════════════════


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _random_vec(text: str) -> list[float]:
    rnd = random.Random(hashlib.sha256(text.encode()).hexdigest())
    return _unit([rnd.gauss(0, 1) for _ in range(DIM)])


class Embeddings:
    """Deterministic: unrelated texts are near-orthogonal; ``near`` places one."""

    def __init__(self) -> None:
        self.placed: dict[str, list[float]] = {}

    def vec(self, text: str) -> list[float]:
        return self.placed.get(text) or _random_vec(text)

    def near(self, text: str, anchor: str, cos: float) -> None:
        a = self.vec(anchor)
        noise = _random_vec("noise:" + text)
        # Orthogonalise the noise against the anchor, then mix to the cosine asked.
        dot = sum(x * y for x, y in zip(a, noise, strict=True))
        ortho = _unit([n - dot * x for n, x in zip(noise, a, strict=True)])
        s = math.sqrt(max(0.0, 1 - cos * cos))
        self.placed[text] = _unit([cos * x + s * o for x, o in zip(a, ortho, strict=True)])

    async def one(self, text: str, *_a: Any, **_k: Any) -> list[float]:
        return self.vec(text)

    async def batch(self, texts: list[str], *_a: Any, **_k: Any) -> list[list[float]]:
        return [self.vec(t) for t in texts]


def fact(text: str, mentions=(), relations=(), **kw: Any) -> dict[str, Any]:
    return {
        "fact_text": text,
        "category": kw.get("category", "project"),
        "confidence": kw.get("confidence", 0.9),
        "event_time": kw.get("event_time"),
        "mentions": [{"surface_form": s, "entity_type": t} for s, t in mentions],
        "relations": [{"source": s, "relation": r, "target": t} for s, r, t in relations],
    }


def turn_fact(text: str, mentions=(), relations=(), **kw: Any) -> dict[str, Any]:
    """A conversation-mode fact (its turn and speaker are filled in by the fake)."""
    return {
        **fact(text, mentions, relations, **kw),
        "kind": kw.get("kind", "other"),
        "date_phrase": kw.get("date_phrase"),
        "quote": kw.get("quote"),
        "about_user": kw.get("about_user", False),
    }


def store_chat(
    db: DB,
    key: str,
    turns: list[tuple[Any, ...]],
    *,
    person: str | None = None,
    tenant: str = TENANT,
    at: str | None = None,
) -> list[int]:
    """A stored conversation, as chat_store writes it; returns the message ids.

    Each turn is ``(role, content)`` or ``(role, content, extras)``, the extras
    merged into the stored message as chat_store merges them. Turns are a
    minute apart from ``at`` (an ISO time), by default an hour ago: recent
    enough to be within the chat retention, old enough to be past the hold.
    """
    sid = db.one(
        "INSERT INTO chat_sessions (tenant_id, session_key, channel, person_id) "
        "VALUES (%s, %s, 'webchat', %s) ON CONFLICT (tenant_id, session_key) "
        "DO UPDATE SET last_active_at = NOW() RETURNING id",
        (tenant, key, person),
    )
    return [
        int(db.one(
            "INSERT INTO chat_messages (session_id, message, created_at) "
            "VALUES (%s, %s::jsonb, COALESCE(%s::timestamptz, now() - interval '1 hour') "
            "+ %s * interval '1 minute') RETURNING id",
            (sid, json.dumps({"role": t[0], "content": t[1], **(t[2] if len(t) > 2 else {})}), at, i),
        ))
        for i, t in enumerate(turns)
    ]  # fmt: skip


class Model:
    """Scripted extraction (by a marker found in the content) and classification."""

    def __init__(self) -> None:
        self.extractions: list[tuple[str, Any]] = []
        self.turn_extractions: list[tuple[str, list[dict[str, Any]]]] = []
        self.classifications: list[str] = []
        self.calls: list[str] = []

    def on(self, marker: str, *facts: dict[str, Any], raw: str | None = None) -> None:
        self.extractions.append((marker, raw if raw is not None else {"facts": list(facts)}))

    def on_turn(self, marker: str, *facts: dict[str, Any]) -> None:
        """Conversation mode: the facts of the new turn whose text holds ``marker``,
        each citing that turn and said by its speaker."""
        self.turn_extractions.append((marker, list(facts)))

    def _conversation(self, prompt: str) -> str:
        import re

        from robothor.memory.conversation_facts import CONVERSATION_EXTRACTION_SCHEMA

        self.calls.append("extract_conversation")
        new = prompt[prompt.index("New turns:") :]
        out = []
        for number, label, text in re.findall(
            r"^\[(\d+)\] .*? (User|Assistant)[^:]*: (.*)$", new, re.MULTILINE
        ):
            for marker, facts in self.turn_extractions:
                if marker in text:
                    out += [{**f, "turns": [int(number)], "speaker": label.lower()} for f in facts]
        answer = {"facts": out}
        jsonschema.validate(answer, CONVERSATION_EXTRACTION_SCHEMA)
        return json.dumps(answer)

    async def generate(self, prompt: str, system: str | None = None, **kw: Any) -> str:
        from robothor.memory.conflicts import CLASSIFICATION_SCHEMA
        from robothor.memory.conversation_facts import CONVERSATION_EXTRACTION_SCHEMA
        from robothor.memory.facts import FACT_EXTRACTION_SCHEMA

        fmt = kw.get("format")
        if fmt == CONVERSATION_EXTRACTION_SCHEMA:
            return self._conversation(prompt)
        if fmt == FACT_EXTRACTION_SCHEMA:
            self.calls.append("extract")
            content = prompt.rsplit("Content:\n", 1)[-1]
            for marker, answer in self.extractions:
                if marker in content:
                    if isinstance(answer, str):
                        return answer
                    jsonschema.validate(answer, FACT_EXTRACTION_SCHEMA)
                    return json.dumps(answer)
            return json.dumps({"facts": []})
        if fmt == CLASSIFICATION_SCHEMA:
            self.calls.append("classify")
            kind = self.classifications.pop(0) if self.classifications else "new"
            return json.dumps({"classification": kind, "reasoning": "scripted"})
        raise AssertionError(f"unexpected model call (format={fmt!r})")


# ═══ the world ═══════════════════════════════════════════════════════════


class World:
    def __init__(self, db: DB, emb: Embeddings, model: Model) -> None:
        self.db, self.emb, self.model = db, emb, model


@pytest.fixture
def world(database: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    db = DB(database)
    db.q(f"TRUNCATE {', '.join(_TABLES)} RESTART IDENTITY CASCADE")
    # The two readers of private memory are CRM people (memory_facts.person_id
    # references crm_people), named so that no fact below mentions them.
    for pid, first in ((ALICE, "Reader"), (BOB, "Other")):
        db.q(
            "INSERT INTO crm_people (id, first_name, last_name, tenant_id) "
            "VALUES (%s, %s, 'Person', %s)",
            (pid, first, TENANT),
        )

    @contextmanager
    def _conn(*_a: Any, **_k: Any) -> Iterator[Any]:
        conn = psycopg2.connect(database)
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    import importlib

    for name in (
        "robothor.memory.facts",
        "robothor.memory.conflicts",
        "robothor.memory.entities",
        "robothor.memory.identity",
        "robothor.memory.bitemporal",
        "robothor.memory.ingestion",
        "robothor.memory.lifecycle",
        "robothor.memory.preferences",
        "robothor.memory.working_context",
        "robothor.memory.blocks",
        "robothor.memory.episodes",
        "robothor.memory.breadcrumbs",
        "robothor.memory.resolution",
        "robothor.memory.write_jobs",
        "robothor.memory.write_path",
        "robothor.memory.quality",
        "robothor.memory.ingest_state",
        "robothor.memory.conversation_ingest",
        "robothor.memory.conversation_backfill",
        "robothor.memory.conversation_skips",
        "robothor.memory.segments",
        "robothor.crm.dal",
    ):
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError:  # pragma: no cover - only before the module exists
            continue
        if hasattr(module, "get_connection"):
            monkeypatch.setattr(module, "get_connection", _conn)
    from robothor.crm import dal
    from robothor.llm import ollama
    from robothor.memory import generation

    monkeypatch.setattr(dal, "_safe_audit", lambda *a, **k: None)
    emb = Embeddings()
    model = Model()
    monkeypatch.setattr(ollama, "get_embedding_async", emb.one)
    monkeypatch.setattr(ollama, "get_embeddings_batch_async", emb.batch)
    monkeypatch.setattr(generation, "generate", model.generate)
    for var in ("MEMORY_QUALITY_GATE", "MEMORY_ASYNC_WRITE", "MEMORY_VAULT_POPULATE",
                "MEMORY_RESOLUTION_CAPTURE", "MEMORY_INGEST_SKIP_GENERATED"):  # fmt: skip
        monkeypatch.delenv(var, raising=False)
    yield World(db, emb, model)
    db.conn.close()


async def _ingest(content: str, channel: str = "api", ctype: str = "note", **kw: Any) -> Any:
    from robothor.memory.ingestion import ingest_content

    return await ingest_content(content, channel, ctype, tenant_id=kw.pop("tenant", TENANT), **kw)


async def _store_memory(content: str, *, person: str | None = None, tenant: str = TENANT) -> Any:
    """The tool handler; with ``person``, the shared implementation asked for a private
    write (the explicit scope parameter no production caller passes yet)."""
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers.memory import HANDLERS, store_memory_content

    if person:
        return await store_memory_content(
            content, "note", tenant_id=tenant, scope=("user", f"person:{person}")
        )
    return await HANDLERS["store_memory"](
        {"content": content, "content_type": "note"},
        ToolContext(agent_id="example-agent", tenant_id=tenant),
    )


# ═══ acceptance (i): evidence is the fact a relation came from ═══════════


@pytest.mark.asyncio
async def test_each_relation_in_a_batch_is_evidenced_by_the_fact_it_came_from(world: World) -> None:
    world.model.on(
        "BATCH-1",
        fact("Alice Moreno works at Northwind Traders.",
             [("Alice Moreno", "person"), ("Northwind Traders", "organization")],
             [("Alice Moreno", "works at", "Northwind Traders")]),
        fact("Bob Chen leads Project Helios.",
             [("Bob Chen", "person"), ("Project Helios", "project")],
             [("Bob Chen", "leads", "Project Helios")]),
        fact("Project Helios uses PostgreSQL.",
             [("Project Helios", "project"), ("PostgreSQL", "technology")],
             [("Project Helios", "uses", "PostgreSQL")]),
    )  # fmt: skip
    out = await _ingest("BATCH-1 notes from the planning meeting")

    assert out["facts_processed"] == 3 and out["relations_stored"] == 3
    ids = {f["fact_text"]: f["id"] for f in world.db.facts()}
    by_pair = {(e["source"], e["target"]): e for e in world.db.edges()}
    assert by_pair[("Alice Moreno", "Northwind Traders")]["evidence"] == [
        ids["Alice Moreno works at Northwind Traders."]
    ]
    assert by_pair[("Bob Chen", "Project Helios")]["evidence"] == [
        ids["Bob Chen leads Project Helios."]
    ]
    helios_pg = by_pair[("Project Helios", "PostgreSQL")]
    assert helios_pg["evidence"] == [ids["Project Helios uses PostgreSQL."]]
    # The legacy single fact_id is the edge's first evidence, not the batch's first fact.
    assert helios_pg["fact_id"] == ids["Project Helios uses PostgreSQL."]
    assert by_pair[("Alice Moreno", "Northwind Traders")]["relation_type"] == "works at"
    assert by_pair[("Alice Moreno", "Northwind Traders")]["predicate"] == "works_at"


# ═══ acceptance (ii): store_memory keeps an operator-confirmed fact ══════


@pytest.mark.asyncio
async def test_store_memory_contradicting_an_operator_confirmed_fact_keeps_it_active(
    world: World,
) -> None:
    confirmed_text = "Alice Moreno's preferred contact channel is email."
    new_text = "Alice Moreno's preferred contact channel is phone."
    confirmed = int(
        world.db.one(
            "INSERT INTO memory_facts (fact_text, category, entities, embedding, metadata, "
            "tenant_id, origin) VALUES (%s, 'preference', %s, %s::vector, %s::jsonb, %s, "
            "'operator_confirmed') RETURNING id",
            (confirmed_text, ["Alice Moreno"], str(world.emb.vec(confirmed_text)),
             json.dumps({"operator_confirmed": {"at": "2026-01-01T00:00:00+00:00", "by": "op"}}),
             TENANT),
        )
    )  # fmt: skip
    world.emb.near(new_text, confirmed_text, 0.86)
    world.model.on("STORE-2", fact(new_text, [("Alice Moreno", "person")], category="preference"))
    world.model.classifications.append("contradiction")

    out = await _store_memory("STORE-2: Alice said to phone her from now on")

    rows = {f["id"]: f for f in world.db.facts()}
    assert rows[confirmed]["is_active"] is True
    overruled = [f for f in rows.values() if f["fact_text"] == new_text]
    assert len(overruled) == 1 and overruled[0]["is_active"] is False
    assert overruled[0]["superseded_by"] == confirmed
    assert out["facts_kept_confirmed"] == 1
    assert "classify" in world.model.calls


# ═══ acceptance (iii): external stays external ═══════════════════════════


@pytest.mark.asyncio
async def test_external_content_gives_external_facts_and_edges(world: World) -> None:
    world.model.on(
        "EMAIL-3",
        fact("Carol Diaz is the new CFO of Globex Corporation.",
             [("Carol Diaz", "person"), ("Globex Corporation", "organization")],
             [("Carol Diaz", "is CFO of", "Globex Corporation")]),
    )  # fmt: skip
    await _ingest("EMAIL-3 From: news@example.com ...", channel="email", ctype="email")

    (row,) = world.db.facts()
    assert row["origin"] == Origin.EXTERNAL and row["source_channel"] == "email"
    (edge,) = world.db.edges()
    assert edge["origin"] == Origin.EXTERNAL


@pytest.mark.asyncio
async def test_an_assistant_turn_paraphrasing_external_content_is_agent_generated(
    world: World,
) -> None:
    from robothor.memory.conversation_ingest import ingest_conversation_session

    world.model.on_turn(
        "ASST-3",
        turn_fact("Carol Diaz became CFO of Globex Corporation.",
                  [("Carol Diaz", "person"), ("Globex Corporation", "organization")],
                  [("Carol Diaz", "is CFO of", "Globex Corporation")]),
    )  # fmt: skip
    turns = [
        ("user", "anything new in my inbox?"),
        ("assistant", "ASST-3 The email says Carol Diaz is now CFO at Globex."),
        ("user", "ok thanks"),
        ("assistant", "You're welcome."),
    ]
    store_chat(world.db, KEY, turns)
    history = [{"role": r, "content": c} for r, c in turns]
    await ingest_conversation_session(KEY, history, "main", "webchat", "run-1", TENANT)
    (row,) = world.db.facts()
    assert row["origin"] == Origin.AGENT_GENERATED
    # The member's conversation is private, so the edge waits on the fact.
    assert (row["scope_kind"], row["scope_id"]) == ("user", "user:member-1")
    assert world.db.edges() == []
    assert row["metadata"]["graph_pending_relations"]


@pytest.mark.asyncio
async def test_user_turns_of_a_conversation_are_user_stated(world: World) -> None:
    from robothor.memory.conversation_ingest import ingest_conversation_session

    world.model.on_turn("USER-T", turn_fact("Dana Reyes manages Project Atlas.",
                                            [("Dana Reyes", "person"), ("Project Atlas", "project")],
                                            [("Dana Reyes", "manages", "Project Atlas")]))  # fmt: skip
    world.model.on_turn("ASST-T", turn_fact("Project Atlas launches in June.",
                                            [("Project Atlas", "project")]))  # fmt: skip
    turns = [
        ("user", "USER-T Dana Reyes manages Project Atlas now."),
        ("assistant", "ASST-T Got it; Atlas launches in June per the plan."),
        ("user", "yes"),
        ("assistant", "ok"),
    ]
    store_chat(world.db, KEY, turns)
    history = [{"role": r, "content": c} for r, c in turns]
    await ingest_conversation_session(KEY, history, "main", "webchat", "run-1", TENANT)
    origin = {f["fact_text"]: f["origin"] for f in world.db.facts()}
    assert origin == {
        "Dana Reyes manages Project Atlas.": Origin.USER_STATED,
        "Project Atlas launches in June.": Origin.AGENT_GENERATED,
    }
    assert world.model.calls.count("extract_conversation") == 1
    assert world.db.edges() == []  # private facts write no edge


# ═══ what a person says about themselves is a fact about them ════════════


@pytest.mark.asyncio
async def test_a_stated_preference_with_no_named_entity_is_a_fact_about_that_person(
    world: World,
) -> None:
    """Given a user turn stating a preference with no named entity, when the
    conversation is ingested, then a fact about that person exists, linked to the turn."""
    from robothor.memory.conversation_ingest import ingest_conversation_session
    from robothor.memory.visibility import fact_visibility_sql

    world.model.on_turn(
        "dark roast",
        turn_fact("The user prefers dark roast coffee.", category="preference",
                  kind="preference", about_user=True),
    )  # fmt: skip
    turns = [
        ("user", "I always go for dark roast.", {"sender_telegram_id": "4242"}),
        ("assistant", "Noted, dark roast it is."),
    ]
    key = "telegram:4242"
    ids = store_chat(world.db, key, turns, person=ALICE)
    history = [{"role": t[0], "content": t[1]} for t in turns]
    await ingest_conversation_session(key, history, "main", "telegram", "run-1", TENANT)

    rows = [f for f in world.db.facts() if f["fact_text"] == "The user prefers dark roast coffee."]
    assert len(rows) == 1  # the assistant's echo of it is the same fact, written once
    (row,) = rows
    assert row["origin"] == Origin.USER_STATED
    assert (row["scope_kind"], row["scope_id"], row["person_id"]) == ("user", ALICE_P, ALICE)
    source = row["metadata"]["source"]
    assert source["ref"] == key and ids[0] in source["turn_refs"]
    # Anchored to the person's own node, through the CRM.
    anchored = [m for m in world.db.mentions(row["id"]) if m[2] is not None]
    assert anchored
    crm = world.db.one("SELECT crm_person_id::text FROM memory_entities WHERE id = %s",
                       (anchored[0][2],))  # fmt: skip
    assert crm == ALICE
    # Alice reads it; a reader with no ids, or another person, does not.
    for readers, seen in (([ALICE_P], 1), ([], 0), ([BOB_P], 0)):
        pred, params = fact_visibility_sql(readers)
        n = world.db.one(
            f"SELECT count(*) FROM memory_facts WHERE id = %s AND {pred}", (row["id"], *params)
        )
        assert n == seen
    # Ingesting again extracts nothing more.
    calls = world.model.calls.count("extract_conversation")
    await ingest_conversation_session(key, history, "main", "telegram", "run-2", TENANT)
    assert world.model.calls.count("extract_conversation") == calls


# ═══ acceptance (iv): extraction failure stores the raw content ══════════


@pytest.mark.asyncio
async def test_extraction_failure_stores_the_raw_content_and_reports_it(world: World) -> None:
    world.model.on("BROKEN-4", raw="{ this is not json")
    content = "BROKEN-4 Alice Moreno called about the Helios invoice."
    out = await _ingest(content, channel="email", ctype="email")

    assert out["extraction_failed"] is True and out["extraction_error"] == "unparseable"
    (row,) = world.db.facts()
    assert row["fact_text"] == content and row["is_active"] is True
    assert row["metadata"]["extraction"] == "fallback_raw"
    assert row["origin"] == Origin.EXTERNAL

    out = await _store_memory("BROKEN-4 Bob Chen asked for the deck.")
    assert out["extraction_failed"] is True and out["facts_stored"] == 1


# ═══ edge origin ═════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_an_edge_takes_the_origin_of_its_best_supporting_fact(world: World) -> None:
    world.model.on("EMAIL-E", fact("Erin Park works for Initech Systems.",
                                   [("Erin Park", "person"), ("Initech Systems", "organization")],
                                   [("Erin Park", "works for", "Initech Systems")]))  # fmt: skip
    await _ingest("EMAIL-E newsletter", channel="email", ctype="email")
    (edge,) = world.db.edges()
    assert edge["origin"] == Origin.EXTERNAL

    world.model.on("CRM-E", fact("Erin Park is employed by Initech Systems.",
                                 [("Erin Park", "person"), ("Initech Systems", "organization")],
                                 [("Erin Park", "works for", "Initech Systems")]))  # fmt: skip
    await _ingest("CRM-E contact note", channel="crm", ctype="note")
    (edge,) = world.db.edges()
    assert edge["origin"] == Origin.CRM
    assert len(edge["evidence"]) == 2
    origins = {r[0] for r in world.db.q(
        "SELECT f.origin FROM memory_relation_evidence e JOIN memory_facts f ON f.id = e.fact_id "
        "WHERE e.relation_id = %s", (edge["id"],))}  # fmt: skip
    assert origins == {Origin.EXTERNAL, Origin.CRM}  # per-fact origin stays readable

    # A weaker source later does not lower it.
    world.model.on("EMAIL-F", fact("Erin Park is with Initech Systems.",
                                   [("Erin Park", "person"), ("Initech Systems", "organization")],
                                   [("Erin Park", "works for", "Initech Systems")]))  # fmt: skip
    await _ingest("EMAIL-F second newsletter", channel="email", ctype="email")
    (edge,) = world.db.edges()
    assert edge["origin"] == Origin.CRM and len(edge["evidence"]) == 3


@pytest.mark.asyncio
async def test_an_unresolved_endpoint_creates_no_edge_and_is_counted(world: World) -> None:
    world.model.on("SINGLE-U", fact("Frank met Grace Hopper Labs.",
                                    [("Frank", "person"), ("Grace Hopper Labs", "organization")],
                                    [("Frank", "met", "Grace Hopper Labs")]))  # fmt: skip
    out = await _ingest("SINGLE-U met")
    assert world.db.edges() == []
    assert out["relations_unresolved"] == 1
    fid = world.db.fact_id("Frank met Grace Hopper Labs.")
    mentions = world.db.mentions(fid)
    assert ("Frank", "person", None) in mentions  # recorded, deliberately unresolved


# ═══ mentions ════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_mentions_are_written_once_when_the_same_content_is_ingested_again(
    world: World,
) -> None:
    world.model.on("AGAIN-M", fact("Alice Moreno owns the Helios budget.",
                                   [("Alice Moreno", "person"), ("Helios", "project")],
                                   [("Alice Moreno", "owns", "Helios")]))  # fmt: skip
    await _ingest("AGAIN-M budget")
    await _ingest("AGAIN-M budget")
    (row,) = world.db.facts()
    assert len(world.db.mentions(row["id"])) == 2
    assert world.db.one("SELECT count(*) FROM memory_mentions") == 2
    assert world.db.one("SELECT count(*) FROM memory_relation_evidence") == 1
    # The database itself enforces it now, whatever a writer does.
    with pytest.raises(psycopg2.errors.UniqueViolation):
        world.db.q(
            "INSERT INTO memory_mentions (tenant_id, fact_id, surface_form) VALUES (%s, %s, %s)",
            (TENANT, row["id"], "ALICE MORENO"),
        )


@pytest.mark.asyncio
async def test_the_entities_column_is_still_filled(world: World) -> None:
    world.model.on("COMPAT", fact("Alice Moreno uses Grafana daily.",
                                  [("Alice Moreno", "person"), ("Grafana", "technology")]))  # fmt: skip
    await _ingest("COMPAT tools")
    (row,) = world.db.facts()
    assert row["entities"] == ["Alice Moreno", "Grafana"]


# ═══ event time ══════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_event_time_is_stored_when_stated_and_null_when_not(world: World) -> None:
    world.model.on(
        "WHEN-T",
        fact("Alice Moreno signed the Northwind contract on 2026-03-02.",
             [("Alice Moreno", "person")], event_time="2026-03-02"),
        fact("Alice Moreno prefers morning meetings.", [("Alice Moreno", "person")]),
    )  # fmt: skip
    await _ingest("WHEN-T notes")
    when = {f["fact_text"]: f["event_time"] for f in world.db.facts()}
    signed = when["Alice Moreno signed the Northwind contract on 2026-03-02."]
    assert signed is not None and signed.date().isoformat() == "2026-03-02"
    assert when["Alice Moreno prefers morning meetings."] is None


# ═══ scope and the hash ══════════════════════════════════════════════════


@pytest.mark.asyncio
@pytest.mark.parametrize("private_first", [True, False])
async def test_a_private_and_a_shared_fact_with_identical_text_never_merge(
    world: World, private_first: bool
) -> None:
    text = "The quarterly review moved to Thursday at Northwind Traders."
    world.model.on("SAME-T", fact(text, [("Northwind Traders", "organization")]))
    if private_first:
        await _store_memory("SAME-T private", person=ALICE)
        await _store_memory("SAME-T shared")
    else:
        await _store_memory("SAME-T shared")
        await _store_memory("SAME-T private", person=ALICE)

    rows = [f for f in world.db.facts() if f["fact_text"] == text]
    assert len(rows) == 2 and all(r["is_active"] for r in rows)
    scopes = {(r["scope_kind"], r["scope_id"], r["person_id"]) for r in rows}
    assert scopes == {("shared", None, None), ("user", ALICE_P, ALICE)}
    # Neither was reinforced into the other.
    assert (
        world.db.one("SELECT count(*) FROM memory_conflict_decisions WHERE action = 'reinforced'")
        == 0
    )


@pytest.mark.asyncio
async def test_two_peoples_private_facts_with_identical_text_never_merge(world: World) -> None:
    text = "My flight to Lisbon leaves on Friday morning."
    world.model.on("TWO-P", fact(text, [("Lisbon", "location")]))
    await _store_memory("TWO-P mine", person=ALICE)
    await _store_memory("TWO-P mine", person=BOB)
    await _store_memory("TWO-P mine", person=ALICE)  # Alice again: deduplicated into her own

    rows = [f for f in world.db.facts() if f["fact_text"] == text]
    assert sorted(r["scope_id"] for r in rows) == sorted([ALICE_P, BOB_P])


@pytest.mark.asyncio
async def test_private_facts_write_mentions_but_no_edges_or_new_nodes(world: World) -> None:
    alice = world.db.entity("Alice Moreno")
    org = world.db.entity("Northwind Traders", "organization")
    world.model.on("PRIV-E", fact("Alice Moreno is interviewing at Northwind Traders.",
                                  [("Alice Moreno", "person"), ("Northwind Traders", "organization"),
                                   ("Hidden Project Zeta", "project")],
                                  [("Alice Moreno", "interviewing at", "Northwind Traders")]))  # fmt: skip
    out = await _store_memory("PRIV-E confidential", person=ALICE)

    fid = world.db.fact_id("Alice Moreno is interviewing at Northwind Traders.")
    mentions = {m[0]: m[2] for m in world.db.mentions(fid)}
    assert mentions["Alice Moreno"] == alice and mentions["Northwind Traders"] == org
    # No shared node is minted from a private fact's text, and the name it
    # could not resolve is recorded nowhere outside the fact itself: neither
    # memory_mentions nor memory_resolution_decisions has an owner scope.
    assert "Hidden Project Zeta" not in mentions
    assert (
        world.db.one("SELECT count(*) FROM memory_entities WHERE name = 'Hidden Project Zeta'") == 0
    )
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_resolution_decisions "
            "WHERE surface_form = 'Hidden Project Zeta'"
        )
        == 0
    )
    # A decision that did resolve says whose private write it served.
    scopes = world.db.q(
        "SELECT evidence->'scope' FROM memory_resolution_decisions WHERE surface_form = %s",
        ("Alice Moreno",),
    )
    assert scopes and all(r[0] == {"scope_kind": "user", "scope_id": ALICE_P} for r in scopes)
    # ... and no edge exists that today's readers would show to everyone.
    assert world.db.edges() == []
    assert out["relations_private_deferred"] == 1


@pytest.mark.asyncio
async def test_a_shared_facts_unresolved_name_is_still_recorded(world: World) -> None:
    world.model.on("SHARED-U", fact("Dana Reyes joined.", [("Dana Reyes", "person")]))
    world.db.entity("Dana Reyes")
    world.db.entity("Dana Reyes", "organization")  # two candidates of mixed type
    await _ingest("SHARED-U the team update")
    assert world.db.one(
        "SELECT count(*) FROM memory_resolution_decisions WHERE surface_form = 'Dana Reyes'"
    )


# ═══ consolidation ═══════════════════════════════════════════════════════


def _seed(world: World, text: str, *, origin: str, scope=("shared", None), tenant=TENANT,
          anchor: str | None = None, mentions=()) -> int:  # fmt: skip
    if anchor:
        world.emb.near(text, anchor, 0.95)
    person = scope[1].removeprefix("person:") if scope[0] == "user" and scope[1] else None
    fid = int(world.db.one(
        "INSERT INTO memory_facts (fact_text, category, entities, embedding, tenant_id, origin, "
        "scope_kind, scope_id, person_id) VALUES (%s, 'project', %s, %s::vector, %s, %s, %s, %s, "
        "%s) RETURNING id",
        (text, [m[0] for m in mentions], str(world.emb.vec(text)), tenant, origin, scope[0],
         scope[1], person),
    ))  # fmt: skip
    for surface, etype in mentions:
        eid = world.db.one(
            "SELECT id FROM memory_entities WHERE tenant_id = %s AND name = %s", (tenant, surface)
        ) or world.db.entity(surface, etype, tenant)
        world.db.q(
            "INSERT INTO memory_mentions (tenant_id, fact_id, entity_id, surface_form, "
            "entity_type) VALUES (%s, %s, %s, %s, %s)",
            (tenant, fid, eid, surface, etype),
        )
    return fid


@pytest.mark.asyncio
async def test_a_consolidated_fact_takes_the_least_trusted_origin_and_the_sources_graph(
    world: World,
) -> None:
    from robothor.memory import lifecycle

    anchor = "Project Helios ships in Q3."
    a = _seed(world, anchor, origin="user_stated", mentions=[("Project Helios", "project")])
    b = _seed(world, "Project Helios ships in the third quarter.", origin="external",
              anchor=anchor, mentions=[("Project Helios", "project")])  # fmt: skip
    c = _seed(world, "Helios is shipping in Q3.", origin="crm", anchor=anchor,
              mentions=[("Project Helios", "project")])  # fmt: skip
    # An edge evidenced by the user-stated source.
    helios = world.db.one("SELECT id FROM memory_entities WHERE name = 'Project Helios'")
    team = world.db.entity("Platform Team", "organization")
    rel = world.db.one(
        "INSERT INTO memory_relations (source_entity_id, target_entity_id, relation_type, "
        "fact_id, tenant_id, origin) VALUES (%s, %s, 'owned by', %s, %s, 'user_stated') "
        "RETURNING id",
        (helios, team, a, TENANT),
    )
    world.db.q(
        "INSERT INTO memory_relation_evidence (tenant_id, relation_id, fact_id) VALUES (%s,%s,%s)",
        (TENANT, rel, a),
    )

    # Maintenance runs one tenant at a time (tenant-scoped maintenance).
    groups = await lifecycle.find_consolidation_candidates(min_group_size=3, tenant_id=TENANT)
    assert [sorted(f["id"] for f in g) for g in groups] == [sorted([a, b, c])]
    new_id = await lifecycle.store_consolidated(groups[0], "Project Helios ships in Q3 2026.")

    row = next(f for f in world.db.facts() if f["id"] == new_id)
    assert row["origin"] == Origin.EXTERNAL
    assert (row["scope_kind"], row["scope_id"]) == ("shared", None)
    assert [m[0] for m in world.db.mentions(new_id)] == ["Project Helios"]
    (edge,) = world.db.edges()
    assert new_id in edge["evidence"]


@pytest.mark.asyncio
async def test_consolidation_never_groups_across_scopes_or_tenants(world: World) -> None:
    from robothor.memory import lifecycle

    anchor = "The Lisbon offsite is booked for May."
    _seed(world, anchor, origin="user_stated")
    _seed(world, "The Lisbon offsite is booked for May 2026.", origin="user_stated",
          anchor=anchor, scope=("user", ALICE_P))  # fmt: skip
    _seed(world, "Lisbon offsite booked: May.", origin="user_stated", anchor=anchor,
          scope=("user", BOB_P))  # fmt: skip
    _seed(world, "Offsite in Lisbon is in May.", origin="user_stated", anchor=anchor,
          tenant=OTHER)  # fmt: skip
    _seed(world, "May is when the Lisbon offsite happens.", origin="user_stated",
          anchor=anchor, scope=("user", ALICE_P))  # fmt: skip

    # Maintenance runs one tenant at a time (tenant-scoped maintenance): each
    # tenant's candidates are found on their own, and none crosses a scope.
    groups = [
        g
        for tenant in (TENANT, OTHER)
        for g in await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=tenant)
    ]
    for group in groups:
        keys = {(f["tenant_id"], f["scope_kind"], f["scope_id"]) for f in group}
        assert len(keys) == 1, group
    # Alice's two private facts may consolidate with each other, and only with each other.
    assert any({f["scope_id"] for f in g} == {ALICE_P} and len(g) == 2 for g in groups)


# ═══ every routed writer produces mentions ═══════════════════════════════


@pytest.mark.asyncio
async def test_record_resolution_writes_mentions_through_the_write_path(world: World) -> None:
    from robothor.memory.resolution import record_resolution

    helios = world.db.entity("Project Helios", "project")
    out = await record_resolution(
        "the Project Helios outage alert", "confirmed resolved", tenant_id=TENANT
    )
    fid = out["resolution_id"]
    (row,) = [f for f in world.db.facts() if f["id"] == fid]
    assert row["origin"] == Origin.AGENT_GENERATED
    assert ("Project Helios", "project", helios) in world.db.mentions(fid)


@pytest.mark.asyncio
async def test_breadcrumb_promotion_writes_mentions(world: World) -> None:
    from robothor.memory.breadcrumbs import promote_hot_breadcrumbs

    helios = world.db.entity("Project Helios", "project")
    world.db.q(
        "INSERT INTO agent_breadcrumbs (tenant_id, agent_id, content, access_count) "
        "VALUES (%s, 'example-agent', %s::jsonb, 9)",
        (TENANT, json.dumps({"note": "Project Helios deploys need the staging flag"})),
    )
    assert (await promote_hot_breadcrumbs(tenant_id=TENANT))["promoted"] == 1
    (row,) = world.db.facts()
    assert row["origin"] == Origin.AGENT_GENERATED
    assert ("Project Helios", "project", helios) in world.db.mentions(row["id"])


@pytest.mark.asyncio
async def test_a_write_job_produces_mentions_and_keeps_its_scope(world: World) -> None:
    from robothor.memory.write_jobs import enqueue_write, process_write_job
    from robothor.memory.write_path import WriteContext

    world.model.on("JOB-W", fact("Alice Moreno renewed the Initech Systems contract.",
                                 [("Alice Moreno", "person"),
                                  ("Initech Systems", "organization")]))  # fmt: skip
    ctx = WriteContext(tenant_id=TENANT, source_channel="mcp", content_type="note",
                       origin=Origin.AGENT_GENERATED, scope_kind="user", scope_id=ALICE_P)  # fmt: skip
    job = await enqueue_write("JOB-W renewal", content_type="note", tenant_id=TENANT,
                              context=ctx)  # fmt: skip
    assert await process_write_job(job) is True
    (row,) = world.db.facts()
    assert (row["scope_kind"], row["scope_id"], row["person_id"]) == ("user", ALICE_P, ALICE)
    # Neither name has a node, and a private write records an unresolved name
    # only on the fact itself (mentions and decisions have no owner scope).
    assert world.db.mentions(row["id"]) == []
    assert set(row["entities"]) == {"Alice Moreno", "Initech Systems"}


# ═══ tenant isolation ════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_everything_written_stays_in_its_tenant(world: World) -> None:
    other_alice = world.db.entity("Alice Moreno", "person", OTHER)
    world.model.on("TEN-I", fact("Alice Moreno works at Northwind Traders.",
                                 [("Alice Moreno", "person"),
                                  ("Northwind Traders", "organization")],
                                 [("Alice Moreno", "works at", "Northwind Traders")]))  # fmt: skip
    await _ingest("TEN-I staffing", tenant=TENANT)

    assert world.db.facts(OTHER) == [] and world.db.edges(OTHER) == []
    for table in ("memory_facts", "memory_mentions", "memory_relations",
                  "memory_relation_evidence", "memory_resolution_decisions"):  # fmt: skip
        assert world.db.one(f"SELECT count(*) FROM {table} WHERE tenant_id <> %s", (TENANT,)) == 0
    # The other tenant's same-named node was never used.
    assert (
        world.db.one("SELECT count(*) FROM memory_mentions WHERE entity_id = %s", (other_alice,))
        == 0
    )
    assert world.db.one("SELECT count(*) FROM memory_entities WHERE tenant_id = %s", (OTHER,)) == 1


# ═══ the migration and older code ════════════════════════════════════════


def test_the_graph_keys_migration_applies_twice(world: World) -> None:
    from robothor.db.migrate import _discover, _strip_outer_transaction

    (m,) = [m for m in _discover() if m.migration_id.endswith("_memory_graph_keys")]
    sql = _strip_outer_transaction(m.path.read_text())
    world.db.q(sql)
    world.db.q(sql)
    assert (
        world.db.one(
            "SELECT count(*) FROM pg_indexes WHERE tablename = 'memory_mentions' "
            "AND indexdef ILIKE '%%UNIQUE%%lower(surface_form)%%'"
        )
        == 1
    )


@pytest.mark.asyncio
async def test_older_code_still_writes_against_the_migrated_schema(world: World) -> None:
    """The statements an older release runs, verbatim, against this schema."""
    tenant = TENANT
    upsert = (
        "INSERT INTO memory_entities (name, entity_type, aliases, tenant_id) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, name, entity_type) DO UPDATE SET mention_count = "
        "memory_entities.mention_count + 1, last_seen = NOW() RETURNING id"
    )
    a = world.db.one(upsert, ("Alice Moreno", "person", [], tenant))
    assert world.db.one(upsert, ("Alice Moreno", "person", [], tenant)) == a
    b = world.db.one(upsert, ("Northwind Traders", "organization", [], tenant))
    fid = world.db.one(
        "INSERT INTO memory_facts (fact_text, category, entities, confidence, source_content, "
        "source_type, embedding, metadata, tenant_id, content_hash) VALUES (%s, %s, %s, %s, %s, "
        "%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, content_hash) WHERE is_active = TRUE AND "
        "content_hash IS NOT NULL DO NOTHING RETURNING id",
        ("Alice Moreno works at Northwind Traders.", "project", ["Alice Moreno"], 0.9, "src",
         "note", str(world.emb.vec("x")), "{}", tenant, "legacyhash"),
    )  # fmt: skip
    rel = (
        "INSERT INTO memory_relations (source_entity_id, target_entity_id, relation_type, fact_id, "
        "confidence, tenant_id) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, "
        "source_entity_id, target_entity_id, relation_type) DO UPDATE SET confidence = "
        "GREATEST(memory_relations.confidence, EXCLUDED.confidence) RETURNING id"
    )
    r = world.db.one(rel, (a, b, "works_at", fid, 1.0, tenant))
    assert world.db.one(rel, (a, b, "works_at", fid, 1.0, tenant)) == r
    # The old write_mentions statement (guarded insert, no ON CONFLICT) still works too.
    for _ in range(2):
        world.db.q(
            "INSERT INTO memory_mentions (tenant_id, fact_id, entity_id, surface_form, "
            "entity_type, decision_id) SELECT %s, %s, %s, %s, %s, %s WHERE EXISTS (SELECT 1 FROM "
            "memory_facts WHERE id = %s AND tenant_id = %s) AND NOT EXISTS (SELECT 1 FROM "
            "memory_mentions WHERE fact_id = %s AND lower(surface_form) = lower(%s))",
            (tenant, fid, a, "Alice Moreno", "person", None, fid, tenant, fid, "Alice Moreno"),
        )
    assert world.db.one("SELECT count(*) FROM memory_mentions WHERE fact_id = %s", (fid,)) == 1
    # And the old store_fact call, with none of the new arguments.
    from robothor.memory.facts import store_fact

    new = await store_fact(
        {"fact_text": "Bob Chen joined Project Helios.", "category": "project",
         "entities": ["Bob Chen"], "confidence": 0.8},
        "src", "note", tenant_id=tenant,
    )  # fmt: skip
    (row,) = [f for f in world.db.facts() if f["id"] == new]
    assert (row["scope_kind"], row["origin"]) == ("shared", None)


# ═══ review findings, adversarially, on the database ═════════════════════


@pytest.mark.asyncio
async def test_an_embedding_outage_fails_the_job_and_keeps_the_breadcrumb(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing could be stored: the promise stays visible and the source stays put."""
    from robothor.llm import ollama
    from robothor.memory.breadcrumbs import promote_hot_breadcrumbs
    from robothor.memory.write_jobs import enqueue_write, process_write_job

    async def _down(*_a: Any, **_k: Any) -> Any:
        raise OSError("embedding service down")

    monkeypatch.setattr(ollama, "get_embedding_async", _down)
    monkeypatch.setattr(ollama, "get_embeddings_batch_async", _down)
    world.model.on("OUTAGE", fact("Alice Moreno renewed the Initech Systems contract.",
                                  [("Alice Moreno", "person")]))  # fmt: skip

    job = await enqueue_write("OUTAGE renewal", content_type="note", tenant_id=TENANT)
    assert await process_write_job(job) is False
    status, error = world.db.q("SELECT status, error FROM memory_write_jobs WHERE id = %s",
                               (job,))[0]  # fmt: skip
    assert status == "failed" and "OSError" in (error or "")

    world.db.q(
        "INSERT INTO agent_breadcrumbs (tenant_id, agent_id, content, access_count) "
        "VALUES (%s, 'example-agent', %s::jsonb, 9)",
        (TENANT, json.dumps({"note": "Helios deploys need the staging flag"})),
    )
    assert (await promote_hot_breadcrumbs(tenant_id=TENANT))["promoted"] == 0
    assert world.db.one("SELECT count(*) FROM agent_breadcrumbs") == 1
    assert world.db.facts() == []


@pytest.mark.asyncio
async def test_a_private_fact_never_dedupes_into_a_shared_row_that_names_the_same_person(
    world: World,
) -> None:
    """A shared row whose person_id is set (and whose hash an edit computed from it)
    must not absorb a private fact of that person with the same text."""
    from robothor.memory.drift import compute_fact_hash

    text = "The quarterly review moved to Thursday at Northwind Traders."
    shared = int(world.db.one(
        "INSERT INTO memory_facts (fact_text, category, entities, embedding, tenant_id, "
        "person_id, content_hash) VALUES (%s, 'project', %s, %s::vector, %s, %s, %s) RETURNING id",
        (text, ["Northwind Traders"], str(world.emb.vec(text)), TENANT, ALICE,
         compute_fact_hash(text, tenant_id=TENANT, category="project", person_id=ALICE)),
    ))  # fmt: skip
    world.model.on("COLLIDE", fact(text, [("Northwind Traders", "organization")]))
    await _store_memory("COLLIDE private", person=ALICE)

    rows = [f for f in world.db.facts() if f["fact_text"] == text]
    assert len(rows) == 2 and all(r["is_active"] for r in rows)
    private = next(r for r in rows if r["id"] != shared)
    assert (private["scope_kind"], private["scope_id"]) == ("user", ALICE_P)


@pytest.mark.asyncio
async def test_a_consolidation_that_falls_back_to_a_members_text_retires_nothing(
    world: World,
) -> None:
    """The consolidated text deduplicates to the member it copies: nothing may then be
    superseded into that (or any) member, and no member is retired."""
    from robothor.memory import lifecycle

    anchor = "Project Helios ships in Q3."
    a = _seed(world, anchor, origin="user_stated", mentions=[("Project Helios", "project")])
    b = _seed(world, "Project Helios ships in the third quarter.", origin="external",
              anchor=anchor)  # fmt: skip
    group = [
        {"id": a, "fact_text": anchor, "category": "project", "tenant_id": TENANT,
         "origin": "user_stated", "scope_kind": "shared", "scope_id": None, "entities": []},
        {"id": b, "fact_text": "Project Helios ships in the third quarter.",
         "category": "project", "tenant_id": TENANT, "origin": "external",
         "scope_kind": "shared", "scope_id": None, "entities": []},
    ]  # fmt: skip
    from robothor.memory.drift import compute_fact_hash

    world.db.q(
        "UPDATE memory_facts SET content_hash = %s WHERE id = %s",
        (compute_fact_hash(anchor, tenant_id=TENANT, category="project"), a),
    )
    assert await lifecycle.store_consolidated(group, anchor) == 0
    active = {f["id"]: f["is_active"] for f in world.db.facts()}
    assert active == {a: True, b: True}
    assert [m[0] for m in world.db.mentions(a)] == ["Project Helios"]  # nothing copied onto it


async def _review_group(world: World) -> list[dict[str, Any]]:
    from robothor.memory import lifecycle

    anchor = "The project review is on Wednesday."
    _seed(world, anchor, origin="user_stated")
    _seed(world, "The project review needs minutes.", origin="external", anchor=anchor)
    (group,) = await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=TENANT)
    return sorted(group, key=lambda row: row["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "is_active = FALSE, valid_to = now()",
        "fact_text = 'The project review is on Friday.'",
        """metadata = '{"operator_confirmed":{"by":"admin"}}'::jsonb""",
        "origin = 'external'",
        "scope_kind = 'user', scope_id = 'user:someone'",
        "valid_to = now() - interval '1 hour'",
    ],
)
async def test_a_change_during_summarization_discards_the_whole_result(
    world: World, change: str
) -> None:
    from robothor.memory import lifecycle

    group = await _review_group(world)
    # A different transaction commits after selection, before publication.
    world.db.q(f"UPDATE memory_facts SET {change} WHERE id = %s", (group[0]["id"],))
    before = world.db.facts()
    assert await lifecycle.store_consolidated(group, "Record minutes on Wednesday.") == 0
    assert world.db.facts() == before


@pytest.mark.asyncio
async def test_a_summary_matching_an_independent_fact_cannot_retire_its_sources(
    world: World,
) -> None:
    from robothor.memory import facts, lifecycle

    group = await _review_group(world)
    summary = "Wednesday is the project's review day."
    existing = await facts.store_fact(
        {"fact_text": summary, "category": "project"}, "manual", "note", tenant_id=TENANT
    )
    before = world.db.facts()
    assert existing and await lifecycle.store_consolidated(group, summary) == 0
    assert world.db.facts() == before


@pytest.mark.asyncio
async def test_retirement_failure_rolls_back_summary_and_graph(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import lifecycle, write_path

    group = await _review_group(world)
    source = group[0]["id"]
    project = world.db.entity("Review Project", "project")
    team = world.db.entity("Review Team", "organization")
    world.db.q(
        "INSERT INTO memory_mentions (tenant_id, fact_id, entity_id, surface_form, entity_type) "
        "VALUES (%s, %s, %s, 'Review Project', 'project')",
        (TENANT, source, project),
    )
    relation = world.db.one(
        "INSERT INTO memory_relations (source_entity_id, target_entity_id, relation_type, "
        "fact_id, tenant_id, origin) VALUES (%s, %s, 'owned by', %s, %s, 'user_stated') "
        "RETURNING id",
        (project, team, source, TENANT),
    )
    world.db.q(
        "INSERT INTO memory_relation_evidence (tenant_id, relation_id, fact_id) "
        "VALUES (%s, %s, %s)",
        (TENANT, relation, source),
    )
    before = world.db.facts()
    mentions_before = world.db.q(
        "SELECT fact_id, entity_id, surface_form FROM memory_mentions ORDER BY id"
    )
    evidence_before = world.db.q(
        "SELECT relation_id, fact_id FROM memory_relation_evidence ORDER BY relation_id, fact_id"
    )
    edges_before = world.db.edges()
    copied: list[tuple[int, int]] = []
    original_copy = write_path._copy_graph

    def inspect_copy(cur: Any, tenant: str, new_id: int, source_ids: list[int]) -> list[int]:
        edges = original_copy(cur, tenant, new_id, source_ids)
        cur.execute("SELECT count(*) FROM memory_mentions WHERE fact_id = %s", (new_id,))
        mentions = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM memory_relation_evidence WHERE fact_id = %s", (new_id,))
        copied.append((mentions, cur.fetchone()[0]))
        return edges

    monkeypatch.setattr(write_path, "_copy_graph", inspect_copy)
    # A check constraint failure in the second retirement must not
    # leave a summary or the first source retired in another transaction.
    world.db.q(
        "ALTER TABLE memory_facts ADD CONSTRAINT refuse_retirement "
        f"CHECK (id <> {group[-1]['id']} OR is_active)"
    )
    try:
        with pytest.raises(psycopg2.errors.CheckViolation):
            await lifecycle.store_consolidated(group, "Record minutes on Wednesday.")
        assert copied == [(1, 1)]  # Both rows existed inside the failed transaction.
        assert world.db.facts() == before
        assert (
            world.db.q("SELECT fact_id, entity_id, surface_form FROM memory_mentions ORDER BY id")
            == mentions_before
        )
        assert (
            world.db.q(
                "SELECT relation_id, fact_id FROM memory_relation_evidence ORDER BY relation_id, fact_id"
            )
            == evidence_before
        )
        assert world.db.edges() == edges_before
    finally:
        world.db.q("ALTER TABLE memory_facts DROP CONSTRAINT refuse_retirement")


@pytest.mark.asyncio
async def test_latest_committed_edit_wins_a_source_lock_race(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The publisher waits on a real editor transaction, then rejects its old snapshot."""
    import queue
    import time

    from robothor.memory import lifecycle, source_guard

    group = await _review_group(world)
    source = group[0]["id"]
    edit = psycopg2.connect(world.db.dsn)
    edit.autocommit = False
    publisher_pids: queue.Queue[int] = queue.Queue(maxsize=1)
    original_lock = source_guard.lock_sources

    def announce_lock(cur: Any, *args: Any, **kwargs: Any) -> None:
        publisher_pids.put_nowait(cur.connection.get_backend_pid())
        original_lock(cur, *args, **kwargs)

    monkeypatch.setattr(source_guard, "lock_sources", announce_lock)
    task: asyncio.Task[int] | None = None
    try:
        with edit.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = %s WHERE id = %s",
                ("The project review is on Friday.", source),
            )
        task = asyncio.create_task(
            lifecycle.store_consolidated(group, "Record minutes on Wednesday.")
        )
        pid = await asyncio.wait_for(asyncio.to_thread(publisher_pids.get, True, 5), 6)

        def wait_until_blocked() -> None:
            deadline = time.monotonic() + 5
            with psycopg2.connect(world.db.dsn) as observer, observer.cursor() as cur:
                while time.monotonic() < deadline:
                    cur.execute("SELECT cardinality(pg_blocking_pids(%s))", (pid,))
                    if cur.fetchone()[0]:
                        return
            raise AssertionError("publisher never waited for the editor's source lock")

        await asyncio.wait_for(asyncio.to_thread(wait_until_blocked), 6)
        edit.commit()
        assert await asyncio.wait_for(task, 6) == 0
        rows = world.db.facts()
        assert len(rows) == 2
        assert all(row["is_active"] for row in rows)
        assert next(row for row in rows if row["id"] == source)["fact_text"] == (
            "The project review is on Friday."
        )
    finally:
        edit.rollback()
        edit.close()
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
async def test_consolidation_records_its_exact_inputs_in_one_transaction(world: World) -> None:
    from robothor.memory import lifecycle

    group = await _review_group(world)
    new_id = await lifecycle.store_consolidated(group, "Record minutes on Wednesday.")
    assert new_id
    rows = world.db.facts()
    assert rows[-1]["metadata"]["source_fact_ids"] == [s["id"] for s in group]
    assert all(not r["is_active"] and r["superseded_by"] == new_id for r in rows[:-1])
    assert world.db.one("SELECT count(DISTINCT xmin::text) FROM memory_facts") == 1


def _add_predecessors(world: World, target: int, count: int) -> None:
    for i in range(count):
        old = _seed(world, f"Previous review date {target} {i}.", origin="user_stated")
        world.db.q(
            "UPDATE memory_facts SET is_active = false, superseded_by = %s WHERE id = %s",
            (target, old),
        )
        target = old


@pytest.mark.asyncio
@pytest.mark.parametrize("intraday", [True, False])
@pytest.mark.parametrize("deepest", [0, 2])
async def test_deep_chain_is_excluded_before_generation(
    world: World, monkeypatch: Any, intraday: bool, deepest: int
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", "1")
    text = "The next project review will need an agenda."
    sources = [
        _seed(world, text, origin="user_stated"),
        _seed(world, "Prepare slides for the next review.", origin="user_stated", anchor=text),
        _seed(world, "Prepare minutes for the next review.", origin="user_stated", anchor=text),
    ]
    world.db.q("UPDATE memory_facts SET source_type = 'manual' WHERE id = ANY(%s)", (sources,))
    protected = sources.pop(deepest)
    _add_predecessors(world, protected, lifecycle._MAX_CHAIN_DEPTH)
    _add_predecessors(world, sources[0], lifecycle._MAX_CHAIN_DEPTH - 1)
    assert not await lifecycle.find_consolidation_candidates(
        min_group_size=3, tenant_id=TENANT, unconsolidated_only=intraday
    )
    (group,) = await lifecycle.find_consolidation_candidates(
        min_group_size=2, tenant_id=TENANT, unconsolidated_only=intraday
    )
    assert {f["id"] for f in group} == set(sources)
    saved = await lifecycle.store_consolidated(group, "Prepare the project review materials.")
    assert saved
    active = {r["id"] for r in world.db.facts() if r["is_active"]}
    assert active == {protected, saved}


@pytest.mark.asyncio
async def test_chain_reaching_cap_during_draft_aborts_the_whole_publication(
    world: World, monkeypatch: Any
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", "1")
    anchor = "The next review needs a facilitator."
    sources = [
        _seed(world, anchor, origin="user_stated"),
        _seed(world, "The next review needs minutes.", origin="external", anchor=anchor),
    ]
    world.db.q("UPDATE memory_facts SET source_type = 'manual' WHERE id = ANY(%s)", (sources,))
    (group,) = await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=TENANT)
    _add_predecessors(world, group[-1]["id"], lifecycle._MAX_CHAIN_DEPTH)
    before = world.db.facts()
    assert await lifecycle.store_consolidated(group, "Prepare the project review minutes.") == 0
    assert world.db.facts() == before


@pytest.mark.asyncio
async def test_failed_summary_is_retried_without_claiming_new_arrivals(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import lifecycle

    group = await _review_group(world)
    ids = [row["id"] for row in group]

    async def timeout(**kwargs: Any) -> str:
        _seed(world, "The library has a new display.", origin="user_stated")
        raise TimeoutError

    monkeypatch.setattr(lifecycle.generation, "generate", timeout)
    result = await lifecycle.run_intraday_consolidation(2, tenant_id=TENANT)
    assert result["consolidation_groups"] == result["facts_marked_consolidated"] == 0
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_facts WHERE is_active AND consolidated_at IS NULL"
        )
        == 3
    )

    async def success(**kwargs: Any) -> str:
        return "Take minutes at the Wednesday review."

    monkeypatch.setattr(lifecycle.generation, "generate", success)
    retry = await lifecycle.run_intraday_consolidation(2, tenant_id=TENANT)
    assert retry["consolidation_groups"] == 1
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_facts WHERE id = ANY(%s) AND NOT is_active", (ids,)
        )
        == 2
    )
    assert lifecycle.get_unconsolidated_count(TENANT) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["words", "embedding", "audience", "confirmed"])
async def test_inflight_sweep_rechecks_each_unmatched_fact(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from robothor.memory import lifecycle

    await _review_group(world)
    fid = _seed(world, "The library opens at six.", origin="user_stated")
    stable = _seed(world, "The sports hall faces east.", origin="external")
    elsewhere = _seed(world, "The delivery desk is blue.", origin="external", tenant=OTHER)

    async def edit(**kwargs: Any) -> str:
        # A separate connection commits while a different group is summarized.
        if change == "words":
            world.db.q(
                "UPDATE memory_facts SET fact_text = %s WHERE id = %s",
                ("The library opens at seven.", fid),
            )
        elif change == "embedding":
            world.db.q(
                "UPDATE memory_facts SET embedding = %s::vector WHERE id = %s",
                (str(world.emb.vec("a corrected embedding")), fid),
            )
        elif change == "audience":
            world.db.q(
                "UPDATE memory_facts SET scope_kind='user', scope_id=%s WHERE id=%s", (ALICE_P, fid)
            )
        else:
            world.db.q(
                "UPDATE memory_facts SET metadata = %s::jsonb WHERE id = %s",
                (json.dumps({"operator_confirmed": True}), fid),
            )
        return "Take minutes at the Wednesday review."

    monkeypatch.setattr(lifecycle.generation, "generate", edit)
    result = await lifecycle.run_intraday_consolidation(2, tenant_id=TENANT)
    assert result["consolidation_groups"] == 1
    assert world.db.q(
        "SELECT id, consolidated_at IS NULL FROM memory_facts WHERE id = ANY(%s) ORDER BY id",
        ([fid, stable, elsewhere],),
    ) == [(fid, True), (stable, False), (elsewhere, True)]
    assert result["facts_marked_consolidated"] == 1

    if change != "confirmed":
        again = await lifecycle.run_intraday_consolidation(1, tenant_id=TENANT)
        assert again["facts_marked_consolidated"] == 1
        assert world.db.one(
            "SELECT consolidated_at IS NOT NULL FROM memory_facts WHERE id=%s", (fid,)
        )


@pytest.mark.asyncio
async def test_nightly_sweep_rechecks_a_small_batch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from robothor.memory import conflicts, lifecycle

    # Fewer than three seeds. The early return must preserve the same proof.
    changed = _seed(world, "The cycling route is flat.", origin="external")
    stable = _seed(world, "The exhibition is open.", origin="user_stated")

    async def discover(**kwargs: Any) -> list[Any]:
        world.db.q("UPDATE memory_facts SET category='event' WHERE id=%s", (changed,))
        return []

    monkeypatch.setattr(lifecycle, "_perform_generation_model_unload", AsyncMock())
    monkeypatch.setattr(lifecycle, "_run_decay_step", AsyncMock(return_value=0))
    monkeypatch.setattr(lifecycle, "prune_low_quality_facts", AsyncMock(return_value={}))
    monkeypatch.setattr(lifecycle, "discover_cross_domain_insights", discover)
    monkeypatch.setattr(lifecycle, "infer_entity_relationships", AsyncMock(return_value=[]))
    monkeypatch.setattr(conflicts, "sweep_open_conflicts", AsyncMock(return_value={}))
    result = await lifecycle._run_tenant_core_steps(TENANT, 0, {})
    assert world.db.q(
        "SELECT id, category, consolidated_at IS NULL FROM memory_facts ORDER BY id"
    ) == [(changed, "event", True), (stable, "project", False)]
    assert result["unconsolidated_swept"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["words", "category"])
async def test_edit_after_a_sweep_requeues_only_a_changed_statement(
    world: World, field: str
) -> None:
    from robothor.memory import facts, lifecycle

    text = "The trail begins at the gate."
    fid = _seed(world, text, origin="user_stated")
    assert (await lifecycle.run_intraday_consolidation(1, tenant_id=TENANT))[
        "facts_marked_consolidated"
    ] == 1
    assert (
        await facts.update_fact(fid, fact_text=text, metadata={"note": "checked"}, tenant_id=TENANT)
    )["ok"]
    assert lifecycle.get_unconsolidated_count(TENANT) == 0
    result = await facts.update_fact(
        fid,
        fact_text="The trail begins at the bridge." if field == "words" else text,
        category="event" if field == "category" else None,
        tenant_id=TENANT,
    )
    assert result["ok"]
    assert lifecycle.get_unconsolidated_count(TENANT) == 1
    assert (await lifecycle.run_intraday_consolidation(1, tenant_id=TENANT))[
        "facts_marked_consolidated"
    ] == 1


@pytest.mark.asyncio
async def test_empty_sweep_does_not_claim_untouched_facts(world: World) -> None:
    from robothor.memory import lifecycle

    await _review_group(world)
    assert lifecycle._mark_facts_consolidated(fact_ids=[], tenant_id=TENANT) == 0
    assert lifecycle.get_unconsolidated_count(TENANT) == 2


@pytest.mark.asyncio
async def test_sweep_only_marks_examined_ungrouped_facts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import lifecycle

    await _review_group(world)
    independent = _seed(world, "The library has a new display.", origin="user_stated")

    async def success(**kwargs: Any) -> str:
        _seed(world, "The program starts on Monday.", origin="external")
        return "Take minutes at the Wednesday review."

    monkeypatch.setattr(lifecycle.generation, "generate", success)
    result = await lifecycle.run_intraday_consolidation(2, tenant_id=TENANT)
    assert result["consolidation_groups"] == 1
    assert world.db.one(
        "SELECT consolidated_at IS NOT NULL FROM memory_facts WHERE id = %s", (independent,)
    )
    assert world.db.q(
        "SELECT fact_text FROM memory_facts WHERE is_active AND consolidated_at IS NULL"
    ) == [("The program starts on Monday.",)]


@pytest.mark.asyncio
async def test_nightly_failed_group_stays_pending_for_next_pass(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from robothor.memory import conflicts, lifecycle

    group = await _review_group(world)
    third = _seed(
        world,
        "The project review has an agenda.",
        origin="external",
        anchor=group[0]["fact_text"],
    )
    ids = [row["id"] for row in group] + [third]

    async def timeout(**kwargs: Any) -> str:
        raise TimeoutError

    monkeypatch.setattr(lifecycle.generation, "generate", timeout)
    for name, value in (
        ("_perform_generation_model_unload", None),
        ("_run_decay_step", 0),
        ("prune_low_quality_facts", {"total_pruned": 0}),
        ("discover_cross_domain_insights", []),
        ("infer_entity_relationships", []),
    ):
        monkeypatch.setattr(lifecycle, name, AsyncMock(return_value=value))
    monkeypatch.setattr(conflicts, "sweep_open_conflicts", AsyncMock(return_value={}))

    first = await lifecycle._run_tenant_core_steps(TENANT, 0, {})
    assert first["consolidation_groups"] == first["unconsolidated_swept"] == 0
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_facts WHERE id = ANY(%s) "
            "AND is_active AND consolidated_at IS NULL",
            (ids,),
        )
        == 3
    )

    async def success(**kwargs: Any) -> str:
        return "The project review is on Wednesday, needs minutes, and has an agenda."

    monkeypatch.setattr(lifecycle.generation, "generate", success)
    second = await lifecycle._run_tenant_core_steps(TENANT, 0, {})
    assert second["consolidation_groups"] == 1
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_facts WHERE id = ANY(%s) AND NOT is_active", (ids,)
        )
        == 3
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["0", "1"])
async def test_intraday_waits_for_usable_inputs_instead_of_marking_a_lone_fact(
    world: World, monkeypatch: pytest.MonkeyPatch, guard: str
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", guard)
    topic = "The community garden opens in April."
    pending = _seed(world, topic, origin="user_stated")
    human = _seed(
        world, "The opening date awaits staff review.", origin="user_stated", anchor=topic
    )
    owner = _seed(world, "I prefer the garden in May.", origin="user_stated", anchor=topic)
    waiting = _seed(world, "The new gate has a keypad.", origin="external")
    _seed(world, "The garden has blue chairs.", origin="external", tenant=OTHER, anchor=topic)
    world.db.q("UPDATE memory_facts SET source_type='note'")
    for fid, key in [(human, "operator_confirmed"), (owner, "personal_correction")]:
        world.db.q(
            "UPDATE memory_facts SET metadata=%s::jsonb WHERE id=%s",
            (json.dumps({key: {"by": "editor"}}), fid),
        )
    world.db.q("UPDATE memory_facts SET embedding=NULL WHERE id=%s", (waiting,))
    calls = []

    async def summarize(**kwargs: Any) -> str:
        calls.append(kwargs["prompt"])
        return "The garden opens in April and welcomes visitors each morning."

    monkeypatch.setattr(lifecycle.generation, "generate", summarize)

    async def tick():
        return await lifecycle.run_intraday_consolidation(threshold=3, tenant_id=TENANT)

    for _ in range(2):
        assert await tick() == {"skipped": True, "unconsolidated_count": 1, "threshold": 3}
    second = _seed(world, "Visitors can arrive each morning.", origin="external", anchor=topic)
    world.db.q("UPDATE memory_facts SET source_type='note' WHERE id=%s", (second,))
    assert (await tick())["skipped"]
    assert not calls
    third = _seed(world, "The club is meeting on opening day.", origin="external", anchor=topic)
    world.db.q("UPDATE memory_facts SET source_type='note' WHERE id=%s", (third,))
    result = await tick()
    assert result["unconsolidated_count"] == 3 and result["consolidation_groups"] == 1
    assert len(calls) == 1
    assert set(
        world.db.one("SELECT metadata FROM memory_facts WHERE source_type='consolidation'")[
            "source_fact_ids"
        ]
    ) == {pending, second, third}
    assert (
        world.db.one(
            "SELECT count(*) FROM memory_facts WHERE id = ANY(%s) AND is_active AND consolidated_at IS NULL",
            ([human, owner, waiting],),
        )
        == 3
    )
    assert (await tick()) == {"skipped": True, "unconsolidated_count": 0, "threshold": 3}
    assert lifecycle.get_unconsolidated_count(OTHER) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["0", "1"])
async def test_intraday_lone_seed_can_pair_with_a_processed_original_but_never_a_summary(
    world: World, monkeypatch: pytest.MonkeyPatch, guard: str
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", guard)
    topic = "The museum has a new gallery."
    original = _seed(world, topic, origin="user_stated")
    world.db.q("UPDATE memory_facts SET source_type='note' WHERE id=%s", (original,))
    assert (await lifecycle.run_intraday_consolidation(1, tenant_id=TENANT))[
        "facts_marked_consolidated"
    ] == 1
    summary = _seed(world, "The gallery was renovated.", origin="user_stated", anchor=topic)
    world.db.q(
        "UPDATE memory_facts SET consolidated_at=now(), source_type='consolidation' WHERE id=%s",
        (summary,),
    )
    new = _seed(world, "The exhibition runs in the new gallery.", origin="external", anchor=topic)
    world.db.q("UPDATE memory_facts SET source_type='note' WHERE id=%s", (new,))
    assert lifecycle.get_unconsolidated_count(TENANT) == 1
    groups = await lifecycle.find_consolidation_candidates(
        min_group_size=2, unconsolidated_only=True, tenant_id=TENANT
    )
    assert [[r["id"] for r in g] for g in groups] == [[new, original]]


@pytest.mark.asyncio
async def test_intraday_count_seeds_and_neighbors_share_current_evidence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", "0")

    topic = "The paddling lesson is on the river."
    fresh = _seed(world, topic, origin="user_stated")
    neighbor = _seed(world, "Everyone brings a life jacket.", origin="external", anchor=topic)
    for i, setting in enumerate(
        [
            "valid_from=now()+interval '1 day'",
            "valid_to=now()",
            "is_active=false",
            "superseded_by=" + str(fresh),
            "source_type='consolidation'",
            "metadata=jsonb_build_object('embedding_stale',true)",
        ]
    ):
        invalid = _seed(
            world, f"The unverified schedule has version {i}.", origin="external", anchor=topic
        )
        world.db.q(f"UPDATE memory_facts SET {setting} WHERE id=%s", (invalid,))
    assert lifecycle.get_unconsolidated_count(TENANT) == 2
    (group,) = await lifecycle.find_consolidation_candidates(
        min_group_size=2, unconsolidated_only=True, tenant_id=TENANT
    )
    assert {r["id"] for r in group} == {fresh, neighbor}
    assert all("sweep_version" not in row and "retry_version" not in row for row in group)


@pytest.mark.asyncio
@pytest.mark.parametrize("nightly", [False, True])
@pytest.mark.parametrize("cause", ["generation", "empty", "write", "changed"])
async def test_maintenance_reports_unpublished_work_and_keeps_the_next_group(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog, nightly: bool, cause: str
) -> None:
    from unittest.mock import AsyncMock

    from robothor.memory import conflicts, lifecycle

    ids = []
    for label in ("pottery", "weaving"):
        first = f"The {label} class meets every Monday."
        ids.append(_seed(world, first, origin="user_stated"))
        ids.extend(
            _seed(world, f"{item} {label} classes are available.", origin="external", anchor=first)
            for item in ("Morning", "Evening")
        )
    world.db.q("UPDATE memory_facts SET source_type='note', importance_score=0.8")
    original_find = lifecycle.find_consolidation_candidates
    original_store = lifecycle.store_consolidated
    seen = []
    writes = []

    async def ordered(*args, **kwargs):
        groups = await original_find(*args, **kwargs)
        return sorted(groups, key=lambda group: min(row["id"] for row in group))

    async def generate(*, prompt, **kwargs):
        label = "pottery" if "pottery" in prompt else "weaving"
        seen.append(label)
        if label == "pottery":
            if cause == "generation":
                raise TimeoutError("private generator details")
            if cause == "empty":
                return " "
            if cause == "changed":
                world.db.q(
                    "UPDATE memory_facts SET fact_text='The schedule changed.' WHERE id=%s",
                    (ids[0],),
                )
        return f"The {label} group offers two classes on Mondays."

    async def publish(group, text):
        writes.append(text)
        if cause == "write" and "pottery" in text:
            raise RuntimeError("private writer details")
        return await original_store(group, text)

    monkeypatch.setattr(lifecycle, "find_consolidation_candidates", ordered)
    monkeypatch.setattr(lifecycle, "store_consolidated", publish)
    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    monkeypatch.setattr(lifecycle, "_perform_generation_model_unload", AsyncMock())
    monkeypatch.setattr(lifecycle, "_run_decay_step", AsyncMock(return_value=0))
    monkeypatch.setattr(lifecycle, "prune_low_quality_facts", AsyncMock(return_value={}))
    monkeypatch.setattr(lifecycle, "discover_cross_domain_insights", AsyncMock(return_value=[]))
    monkeypatch.setattr(lifecycle, "infer_entity_relationships", AsyncMock(return_value=[]))
    monkeypatch.setattr(conflicts, "sweep_open_conflicts", AsyncMock(return_value={}))
    if nightly:
        result = await lifecycle._run_tenant_core_steps(TENANT, 0, {})
    else:
        result = await lifecycle.run_intraday_consolidation(3, tenant_id=TENANT)

    assert seen == ["pottery", "weaving"]
    assert len(writes) == (1 if cause in ("generation", "empty") else 2)
    assert result["consolidation_groups"] == 1
    assert lifecycle.get_unconsolidated_count(TENANT) == 3
    assert world.db.q(
        "SELECT id FROM memory_facts WHERE id=ANY(%s) AND is_active ORDER BY id", (ids,)
    ) == [(i,) for i in ids[:3]]
    assert "private generator details" not in caplog.text
    assert "private writer details" not in caplog.text
    if cause == "write":
        assert "RuntimeError" in caplog.text
    assert result["consolidation_failures"] == int(cause != "changed")
    assert result["consolidation_deferred"] == int(cause == "changed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "read",
        "cap",
        "fact_text = 'The project review is on Thursday.'",
        "category = 'event'",
        "entities = ARRAY['Changed']",
        "is_active = FALSE",
        'metadata = \'{"operator_confirmed": {"by": "editor"}}\'::jsonb',
        "embedding = NULL",
        "embedding = embedding + embedding",
        "valid_to = now() + interval '1 day'",
    ],
)
async def test_scheduled_retry_distinguishes_reads_from_changes(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from robothor.memory import lifecycle

    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", "0")
    group = await _review_group(world)
    ids = [row["id"] for row in group]
    world.db.q("UPDATE memory_facts SET source_type='manual' WHERE id = ANY(%s)", (ids,))
    monkeypatch.setenv("MEMORY_CONSOLIDATION_GUARD", "1")
    calls = []

    async def draft(**kwargs: Any) -> str:
        calls.append("draft")
        if len(calls) == 1:
            raise TimeoutError
        return "Prepare minutes for the project review on Wednesday."

    monkeypatch.setattr(lifecycle.generation, "generate", draft)
    result = await lifecycle.run_intraday_consolidation(2, tenant_id=TENANT)
    hints = result["failed_group_hints"]
    assert len(hints) == 1 and {pair[0] for pair in hints[0]} == set(ids)
    assert "Wednesday" not in json.dumps(hints)
    if change == "cap":
        _add_predecessors(world, ids[0], lifecycle._MAX_CHAIN_DEPTH)
    else:
        if change == "read":
            change_sql = "access_count = access_count + 1, last_accessed = now()"
        else:
            change_sql = change
        world.db.q(f"UPDATE memory_facts SET {change_sql} WHERE id = %s", (ids[0],))

    retry = await lifecycle.retry_failed_consolidation(hints, tenant_id=TENANT)
    assert len(calls) == (2 if change == "read" else 1)
    assert retry["consolidation_groups"] == int(change == "read")


def _empty_maintenance_counts() -> dict[str, int]:
    return dict.fromkeys(
        [
            "facts_consolidated",
            "consolidation_failures",
            "consolidation_deferred",
            "facts_pruned",
            "insights_discovered",
        ],
        0,
    )


def _use_in_memory_hints(monkeypatch: pytest.MonkeyPatch, pending: dict[str, Any]) -> None:
    from robothor.engine import autodream

    def save(tid: str, groups: Any) -> bool:
        pending[tid] = groups
        return True

    monkeypatch.setattr(autodream, "_remember_failed_group_hints", save)
    monkeypatch.setattr(autodream, "_take_failed_group_hints", lambda tid: pending.pop(tid, []))


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("new_seeds", [0, 3])
async def test_nightly_sweep_between_daytime_attempts_preserves_only_current_retries(
    world: World, monkeypatch: pytest.MonkeyPatch, edit: bool, new_seeds: int
) -> None:
    from unittest.mock import AsyncMock

    from robothor.engine import autodream
    from robothor.memory import conflicts, lifecycle

    group = await _review_group(world)
    _seed(world, "The cycling route is flat.", origin="external")
    pending: dict[str, Any] = {}
    _use_in_memory_hints(monkeypatch, pending)
    for module in (autodream, lifecycle):
        monkeypatch.setattr(module, "prune_low_quality_facts", AsyncMock(return_value={}))
        monkeypatch.setattr(module, "discover_cross_domain_insights", AsyncMock(return_value=[]))
    monkeypatch.setattr(lifecycle, "_perform_generation_model_unload", AsyncMock())
    monkeypatch.setattr(lifecycle, "_run_decay_step", AsyncMock(return_value=0))
    monkeypatch.setattr(lifecycle, "infer_entity_relationships", AsyncMock(return_value=[]))
    monkeypatch.setattr(conflicts, "sweep_open_conflicts", AsyncMock(return_value={}))
    draft = AsyncMock(side_effect=[TimeoutError(), "Prepare minutes for Wednesday's review."])
    monkeypatch.setattr(lifecycle.generation, "generate", draft)
    results = _empty_maintenance_counts()
    await autodream._run_light_maintenance(TENANT, results)
    assert results["consolidation_failures"] == 1 and len(pending[TENANT]) == 1
    night = await lifecycle._run_tenant_core_steps(TENANT, 0, {})
    # Nightly groups need three members, so the pair is examined but never summarized.
    assert night["unconsolidated_swept"] == 2 and night["consolidation_groups"] == 0
    assert draft.await_count == 1
    if edit:
        world.db.q(
            "UPDATE memory_facts SET fact_text = 'The review is on Friday.' WHERE id = %s",
            (group[0]["id"],),
        )
    for index in range(new_seeds):
        _seed(world, f"Unrelated project number {index} is active.", origin="external")
    await autodream._run_light_maintenance(TENANT, results)
    await autodream._run_light_maintenance(TENANT, results)
    assert not pending
    assert draft.await_count == (1 if edit else 2)
    assert results["facts_consolidated"] == int(not edit)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "attempts"),
    [("duplicate", 1), ("timeout", 2), ("write", 2), ("offline", 1), ("recover", 2)],
)
async def test_three_pending_inputs_cannot_trigger_the_same_summary_forever(
    world: World, monkeypatch: pytest.MonkeyPatch, failure: str, attempts: int
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from robothor.engine import autodream
    from robothor.events import bus
    from robothor.memory import lifecycle
    from robothor.memory.drift import compute_fact_hash

    group = await _review_group(world)
    anchor = group[0]["fact_text"]
    _seed(world, "The review also needs an agenda.", origin="external", anchor=anchor)
    world.db.q(
        "UPDATE memory_facts SET content_hash = %s WHERE id = %s",
        (compute_fact_hash(anchor, tenant_id=TENANT, category="project"), group[0]["id"]),
    )
    cache: dict[str, str] = {}
    redis = MagicMock()

    def remember(key: str, value: str, *, ex: int) -> bool:
        cache[key] = value
        return True

    redis.set.side_effect = remember
    redis.getdel.side_effect = lambda k: cache.pop(k, None)
    monkeypatch.setattr(bus, "_get_redis", lambda: None if failure == "offline" else redis)
    monkeypatch.setattr(autodream, "prune_low_quality_facts", AsyncMock(return_value={}))
    monkeypatch.setattr(autodream, "discover_cross_domain_insights", AsyncMock(return_value=[]))
    if failure == "write":
        monkeypatch.setattr(lifecycle, "store_consolidated", AsyncMock(side_effect=OSError))
    calls = 0

    async def generate(**kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        if failure == "duplicate":
            return anchor
        if failure in {"timeout", "offline"} or (failure == "recover" and calls == 1):
            raise TimeoutError
        return "Write the agenda and take minutes for Wednesday's review."

    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    results = _empty_maintenance_counts()
    for _ in range(4):
        await autodream._run_light_maintenance(TENANT, results)
    assert calls == attempts
    assert not cache
    assert results["facts_consolidated"] == int(failure == "recover")
    assert results["consolidation_deferred"] == int(failure == "duplicate")
    assert results["consolidation_failures"] == attempts - int(failure in {"duplicate", "recover"})
    assert lifecycle.get_unconsolidated_count(TENANT) == 0
    assert sum(row["is_active"] for row in world.db.facts()) == (1 if failure == "recover" else 3)


@pytest.mark.asyncio
async def test_retry_budget_skips_only_exhausted_evidence_and_not_a_new_arrival(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from robothor.engine import autodream
    from robothor.memory import lifecycle

    for index in range(9):
        anchor = f"Project {index} has started."
        _seed(world, anchor, origin="user_stated")
        _seed(world, f"Project {index} needs a review.", origin="external", anchor=anchor)
    hints: dict[str, Any] = {}
    _use_in_memory_hints(monkeypatch, hints)
    monkeypatch.setattr(autodream, "prune_low_quality_facts", AsyncMock(return_value={}))
    monkeypatch.setattr(autodream, "discover_cross_domain_insights", AsyncMock(return_value=[]))
    generate = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    results = _empty_maintenance_counts()
    await autodream._run_light_maintenance(TENANT, results)
    assert len(hints[TENANT]) == 8 and generate.await_count == 9
    assert lifecycle.get_unconsolidated_count(TENANT) == 16

    # A different read order does not create a fresh attempt. A change does.
    for hint in hints[TENANT]:
        hint.reverse()
    changed = hints[TENANT][0][0][0]
    world.db.q("UPDATE memory_facts SET fact_text='Rescheduled for April.' WHERE id=%s", (changed,))
    await autodream._run_light_maintenance(TENANT, results)
    assert len(hints[TENANT]) == 1 and generate.await_count == 17
    assert changed in {pair[0] for pair in hints[TENANT][0]}
    assert lifecycle.get_unconsolidated_count(TENANT) == 2

    # A fresh arrival during a failed extra attempt must remain pending.
    async def timeout(**kwargs: Any) -> str:
        _seed(world, "The community concert is on Thursday.", origin="external")
        raise TimeoutError

    monkeypatch.setattr(lifecycle.generation, "generate", timeout)
    await autodream._run_light_maintenance(TENANT, results)
    await autodream._run_light_maintenance(TENANT, results)
    assert results["consolidation_failures"] == 18
    assert not hints
    assert world.db.q(
        "SELECT fact_text FROM memory_facts WHERE is_active AND consolidated_at IS NULL"
    ) == [("The community concert is on Thursday.",)]
    assert sum(row["is_active"] for row in world.db.facts()) == 19


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marked", "old", "reinforcements", "corrected", "expected"),
    [
        (True, 0.9, 0, True, 0.5),
        (True, 0.25, 2, True, 0.6),
        (True, 0.75, 0, False, 0.75),
        (False, 0.85, 0, True, 0.85),
    ],
)
async def test_corrected_priority_follows_the_words(
    world: World, marked: bool, old: float, reinforcements: int, corrected: bool, expected: float
) -> None:
    from robothor.memory import facts, lifecycle

    original = "The delivery is on Wednesday."
    source = _seed(world, original, origin="user_stated")
    meta = {"importance_scored_at": "2025-06-14"} if marked else {}
    world.db.q(
        "UPDATE memory_facts SET importance_score = %s, reinforcement_count = %s, "
        "metadata = %s::jsonb WHERE id = %s",
        (old, reinforcements, json.dumps(meta), source),
    )
    result = await facts.update_fact(
        source,
        fact_text="The delivery is on Friday." if corrected else original,
        metadata={"note": "kept"},
        tenant_id=TENANT,
    )
    assert result["ok"]
    score, count, after = world.db.q(
        "SELECT importance_score, reinforcement_count, metadata FROM memory_facts WHERE id = %s",
        (source,),
    )[0]
    assert score == pytest.approx(expected)
    assert count == reinforcements
    assert after["note"] == "kept"
    assert ("importance_scored_at" in after) == (marked and not corrected)
    with (
        lifecycle.get_connection() as conn,
        conn.cursor(cursor_factory=lifecycle.RealDictCursor) as cur,
    ):
        selected = lifecycle._select_unscored_facts(cur, TENANT)
    assert any(item["id"] == source for item in selected) == (marked and corrected)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["text", "category", "retired", "score"])
async def test_a_delayed_note_cannot_restore_a_statement_with_another_priority(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from robothor.memory import facts

    original = "Ship the sample on Monday."
    source = _seed(world, original, origin="user_stated")
    later = "Ship the sample on Friday." if change == "text" else original
    category = "event" if change == "category" else "project"
    active = change != "retired"
    connection = facts.get_connection
    read = False

    @contextmanager
    def interleave() -> Iterator[Any]:
        nonlocal read
        with connection() as conn:
            yield conn
        if not read:
            read = True
            # A second writer commits between the initial read and the note.
            world.db.q(
                "UPDATE memory_facts SET fact_text = %s, category = %s, is_active = %s, "
                "importance_score = 0.9, metadata = jsonb_build_object('importance_scored_at', now()) "
                "WHERE id = %s",
                (later, category, active, source),
            )

    monkeypatch.setattr(facts, "get_connection", interleave)
    result = await facts.update_fact(
        source, tenant_id=TENANT, fact_text=original, metadata={"note": "reviewed"}
    )
    assert read
    assert world.db.q(
        "SELECT fact_text, category, is_active, metadata ? 'importance_scored_at', "
        "importance_score > 0.89, metadata ? 'note' FROM memory_facts WHERE id = %s",
        (source,),
    ) == [(later, category, active, True, True, change == "score")]
    if change == "score":
        assert result == {"ok": True, "fact_id": source}
    else:
        assert result == {"error": "concurrent_change", "fact_id": source}


@pytest.mark.asyncio
@pytest.mark.parametrize("derivation", ["episode", "insight"])
@pytest.mark.parametrize(
    "change",
    [
        None,
        "fact_text = 'The project review is on Friday.'",
        "is_active = false",
        "valid_to = now() - interval '1 day'",
        "scope_kind = 'user', scope_id = 'user:someone'",
    ],
)
async def test_generated_recall_rechecks_sources_before_publish(
    world: World, monkeypatch: pytest.MonkeyPatch, derivation: str, change: str | None
) -> None:
    from robothor.memory import episodes, lifecycle

    group = await _review_group(world)
    ids = [f["id"] for f in group]
    _seed(world, "Project delivery has three phases.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET entities = ARRAY['Review']")
    world.db.q("UPDATE memory_facts SET category = 'decision' WHERE id = %s", (ids[1],))

    async def generate(**kwargs: Any) -> str:
        assert "Wednesday" in kwargs["prompt"]
        if change:
            world.db.q(f"UPDATE memory_facts SET {change} WHERE id = %s", (ids[0],))
        statement = "Record the minutes during the project review on Wednesday."
        return json.dumps(
            {
                "insights": [{"insight_text": statement, "source_fact_ids": ids}],
                "title": "Review",
                "summary": statement,
            }
        )

    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    if derivation == "episode":
        result = await episodes.build_episodes_from_facts(tenant_id=TENANT)
        assert result["clusters"] == 1
        assert result["episodes_stored"] == int(change is None)
    else:
        (draft,) = await lifecycle.discover_cross_domain_insights(tenant_id=TENANT)
        stored = await lifecycle.store_insight(draft, tenant_id=TENANT)
        assert bool(stored) == (change is None)
    assert world.db.one(f"SELECT count(*) FROM memory_{derivation}s") == int(change is None)


@pytest.mark.asyncio
@pytest.mark.parametrize("timing", ["before", "after", "outside"])
async def test_insight_disappears_when_an_uncited_draft_input_changes(
    world: World, monkeypatch: pytest.MonkeyPatch, timing: str
) -> None:
    from robothor.memory import facts, lifecycle, withdrawal

    group = await _review_group(world)
    ids = [f["id"] for f in group]
    hint = _seed(world, "Bind the review notes with purple tape.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET category = 'decision' WHERE id = %s", (ids[1],))

    async def generate(**kwargs: Any) -> str:
        assert "purple tape" in kwargs["prompt"]
        return json.dumps(
            {
                "insights": [
                    {
                        "insight_text": "Tie Wednesday's review minutes with purple tape.",
                        "source_fact_ids": ids,
                    }
                ]
            }
        )

    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    (draft,) = await lifecycle.discover_cross_domain_insights(tenant_id=TENANT)
    other = _seed(world, "Separate notes have a green cover.", origin="user_stated")
    change = other if timing == "outside" else hint

    async def correct() -> None:
        assert (
            await facts.update_fact(
                change, fact_text="Use clear tape for the notes.", tenant_id=TENANT
            )
        )["ok"]

    if timing == "before":
        await correct()
        assert await lifecycle.store_insight(draft, tenant_id=TENANT) is None
        assert world.db.one("SELECT count(*) FROM memory_insights") == 0
        return

    saved = await lifecycle.store_insight(draft, tenant_id=TENANT)
    assert saved
    assert set(
        world.db.one("SELECT source_fact_ids FROM memory_insights WHERE id = %s", (saved,))
    ) == set(ids)
    with world.db.conn.cursor() as cur:
        impact = withdrawal.recall_impact(cur, tenant_id=TENANT, fact_id=change)
    await correct()
    present = timing == "outside"
    assert (
        bool(world.db.one("SELECT is_active FROM memory_insights WHERE id = %s", (saved,)))
        == present
    )
    assert impact[2] == int(not present)
    results = await facts.search_insights("purple tape", 10, tenant_id=TENANT)
    assert (saved in {r["id"] for r in results}) == present


@pytest.mark.asyncio
async def test_later_correction_wins_while_a_vector_is_pending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import facts

    source = _seed(world, "The report is due on Monday.", origin="user_stated")
    current = "The report is due on Wednesday."

    async def after_edit(*args: Any, **kwargs: Any) -> list[float]:
        world.db.q("UPDATE memory_facts SET fact_text = %s WHERE id = %s", (current, source))
        return [1.0] + [0.0] * (DIM - 1)

    monkeypatch.setattr(facts.llm_client, "get_embedding_async", after_edit)
    saved = await facts.update_fact(
        source, fact_text="The report is due on Tuesday.", tenant_id=TENANT
    )
    assert saved == {"error": "concurrent_change", "fact_id": source}
    assert world.db.one("SELECT fact_text FROM memory_facts WHERE id = %s", (source,)) == current


@pytest.mark.asyncio
async def test_forgetting_wins_while_a_vector_is_pending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import facts

    original = "The report is due on Monday."
    source = _seed(world, original, origin="user_stated")

    async def after_forget(*args: Any, **kwargs: Any) -> list[float]:
        world.db.q(
            "UPDATE memory_facts SET is_active = false, valid_to = now() WHERE id = %s",
            (source,),
        )
        return [1.0] + [0.0] * (DIM - 1)

    monkeypatch.setattr(facts.llm_client, "get_embedding_async", after_forget)
    saved = await facts.update_fact(
        source, fact_text="The report is due on Tuesday.", tenant_id=TENANT
    )
    assert saved == {"error": "concurrent_change", "fact_id": source}
    assert world.db.q("SELECT fact_text, is_active FROM memory_facts WHERE id = %s", (source,)) == [
        (original, False)
    ]

    # Retrying against a row that was already withdrawn never asks for a vector.
    async def unexpected(*args: Any, **kwargs: Any) -> list[float]:
        pytest.fail("inactive fact reached embedding")

    monkeypatch.setattr(facts.llm_client, "get_embedding_async", unexpected)
    assert await facts.update_fact(source, fact_text="New wording.", tenant_id=TENANT) == {
        "error": "not_found",
        "fact_id": source,
    }


@pytest.mark.asyncio
async def test_withdrawing_a_real_summary_leaves_other_inputs_archived(world: World) -> None:
    from robothor.memory import lifecycle, withdrawal

    group = await _review_group(world)
    day, minutes = (row["id"] for row in group)
    summary = await lifecycle.store_consolidated(group, "Record minutes on Wednesday.")
    assert summary
    with world.db.conn.cursor() as cur:
        linked, _, _ = withdrawal.recall_impact(cur, tenant_id=TENANT, fact_id=day)
        assert (
            withdrawal.archived_sibling_impact(
                cur, tenant_id=TENANT, fact_id=day, active_summaries=linked
            )
            == 1
        )
        assert (
            withdrawal.archived_sibling_impact(
                cur, tenant_id=TENANT, fact_id=summary, active_summaries=[]
            )
            == 2
        )
    assert linked == [summary]
    assert withdrawal.invalidate_fact_evidence(world.db.conn, tenant_id=TENANT, fact_id=day) == [
        summary
    ]
    world.db.conn.commit()
    assert world.db.q(
        "SELECT id, is_active FROM memory_facts WHERE id = ANY(%s) ORDER BY id",
        ([day, minutes, summary],),
    ) == [(day, False), (minutes, False), (summary, False)]


def test_changed_fact_refreshes_generated_context_for_next_engine_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.engine import warmup
    from robothor.memory import working_context
    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The review is on Wednesday.", origin="user_stated")
    independent = _seed(world, "The checklist is in the cabinet.", origin="user_stated")
    private = _seed(
        world, "A private plan uses Tuesday.", origin="user_stated", scope=("user", ALICE_P)
    )
    other = _seed(world, "Another tenant uses Monday.", origin="user_stated", tenant=OTHER)
    world.db.q(
        "UPDATE memory_facts SET importance_score = 0.9 WHERE id = ANY(%s)",
        ([source, independent, private, other],),
    )
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id, block_name, content) "
        "VALUES (%s, 'staff_note', 'Manual Wednesday note')",
        (TENANT,),
    )
    assert working_context.refresh_working_context(TENANT)["facts"] == 2
    monkeypatch.setattr(warmup, "_defer_write", lambda *_args, **_kwargs: None)

    def delivered() -> str:
        return warmup._build_memory_blocks_section(["working_context"], TENANT)

    assert "Wednesday" in delivered() and "cabinet" in delivered()
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The review is on Friday.' WHERE id = %s",
                (source,),
            )
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    after_edit = delivered()
    assert "Wednesday" not in after_edit
    assert "Friday" in after_edit and "cabinet" in after_edit
    assert "Tuesday" not in after_edit and "Monday" not in after_edit

    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE memory_facts SET is_active = false WHERE id = %s", (source,))
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    after_forget = delivered()
    assert "Wednesday" not in after_forget and "Friday" not in after_forget
    assert "cabinet" in after_forget
    assert (
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'staff_note'",
            (TENANT,),
        )
        == "Manual Wednesday note"
    )


def test_context_refresh_preserves_manual_block_and_does_not_create_one(
    world: World,
) -> None:
    from robothor.memory import working_context

    source = _seed(world, "The meeting is on Wednesday.", origin="user_stated")
    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    with psycopg2.connect(world.db.dsn) as conn:
        assert not working_context.refresh_after_fact_change(conn, TENANT)["refreshed"]
    assert (
        world.db.one("SELECT count(*) FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
        == 0
    )

    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id, block_name, content) "
        "VALUES (%s, 'working_context', 'Manually maintained checklist')",
        (TENANT,),
    )
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The meeting is on Friday.' WHERE id = %s",
                (source,),
            )
        assert working_context.refresh_after_fact_change(conn, TENANT)["refreshed"]
    content = world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    assert content.startswith("# Working context")
    assert content.endswith(working_context._GENERATED_END + "\nManually maintained checklist")


def test_context_refresh_withholds_oversize_snapshot_after_fact_change(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import working_context

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The briefing is on Wednesday.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET importance_score = 0.9 WHERE id = %s", (source,))
    working_context.refresh_working_context(TENANT)
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 20 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    monkeypatch.setenv("MEMORY_BLOCK_BUDGET", "enforce")
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The briefing is on Friday.' WHERE id = %s",
                (source,),
            )
        result = working_context.refresh_after_fact_change(conn, TENANT)
        assert result["withheld"]
    assert (
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
            (TENANT,),
        )
        == ""
    )


def test_failed_context_write_rolls_back_fact_edit(world: World) -> None:
    from robothor.memory import working_context

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The review is on Wednesday.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET importance_score = 0.9 WHERE id = %s", (source,))
    working_context.refresh_working_context(TENANT)
    before = world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "ALTER TABLE agent_memory_blocks ADD CONSTRAINT qa_context_reject_friday "
                "CHECK (block_name <> 'working_context' OR content NOT LIKE '%%Friday%%')"
            )
    try:
        with pytest.raises(psycopg2.errors.CheckViolation):
            with psycopg2.connect(world.db.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE memory_facts SET fact_text = 'The review is on Friday.' WHERE id = %s",
                        (source,),
                    )
                working_context.refresh_after_fact_change(conn, TENANT)
        assert world.db.one("SELECT fact_text FROM memory_facts WHERE id = %s", (source,)) == (
            "The review is on Wednesday."
        )
        assert (
            world.db.one(
                "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
                (TENANT,),
            )
            == before
        )
    finally:
        world.db.q("ALTER TABLE agent_memory_blocks DROP CONSTRAINT qa_context_reject_friday")


def test_generated_context_keeps_marked_notes_and_archives_only_ambiguous_lines(
    world: World,
) -> None:
    from robothor.memory import working_context

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The workshop is on Wednesday.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET importance_score = 0.9 WHERE id = %s", (source,))
    working_context.refresh_working_context(TENANT)
    manual = "\n- Bring the paper agenda"
    world.db.q(
        "UPDATE agent_memory_blocks SET content = content || %s "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (manual, TENANT),
    )
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The workshop is on Friday.' WHERE id = %s",
                (source,),
            )
        assert working_context.refresh_after_fact_change(conn, TENANT)["refreshed"]
    updated = world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    assert updated.endswith(manual)
    assert "Friday" in updated and "Wednesday" not in updated

    # Old intent lines can look identical to appended notes. Retain only
    # that ambiguous tail for review and keep refreshing the live snapshot.
    ambiguous = "- Previous goal" + manual
    old = updated.split(working_context._GENERATED_END)[0] + "\n\n## Standing intents\n" + ambiguous
    world.db.q(
        "UPDATE agent_memory_blocks SET content = %s "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (old, TENANT),
    )
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE memory_facts SET is_active = false WHERE id = %s", (source,))
        result = working_context.refresh_after_fact_change(conn, TENANT)
        assert result["refreshed"] and not result["withheld"]
    assert working_context.append_remembered_context("- A new item", TENANT)
    assert working_context.refresh_working_context(TENANT)["refreshed"]
    fresh = world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s "
        "AND block_name = 'working_context' AND pruned_at IS NULL",
        (TENANT,),
    )
    assert "Friday" not in fresh and manual not in fresh and "Previous goal" not in fresh
    assert fresh.startswith("# Working context") and fresh.endswith("- A new item")
    assert world.db.q(
        "SELECT p.reason, p.content_snapshot, p.content_chars FROM memory_block_prune_log p "
        "JOIN agent_memory_blocks b ON b.id = p.block_id AND b.tenant_id = p.tenant_id "
        "WHERE p.tenant_id = %s AND p.block_name = 'working_context'",
        (TENANT,),
    ) == [("ambiguous_context_notes", ambiguous, len(ambiguous))]


def test_background_refresh_upgrades_legacy_notes_and_removes_old_facts(world: World) -> None:
    from robothor.memory import working_context

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    old = working_context._render([], [{"category": "event", "fact_text": "Obsolete time"}], [])
    mixed = old.removesuffix(working_context._GENERATED_END) + "\n- Staff reminder"
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id, block_name, content) "
        "VALUES (%s, 'working_context', %s)",
        (TENANT, mixed),
    )
    for _ in range(2):
        assert working_context.refresh_working_context(TENANT)["refreshed"]
        content, pruned = world.db.q(
            "SELECT content, pruned_at FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,)
        )[0]
        assert "Obsolete time" not in content and pruned is None
        assert content.endswith("- Staff reminder") and content.count("Staff reminder") == 1
        assert working_context._GENERATED_END in content


def test_delayed_background_refresh_cannot_replace_post_edit_context(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    from robothor.memory import working_context
    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The lesson is on Wednesday.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET importance_score = 0.9 WHERE id = %s", (source,))
    working_context.refresh_working_context(TENANT)
    rendering, release, edited = Event(), Event(), Event()
    original_render = working_context._render

    def delayed_render(*args: Any) -> str:
        if current_thread().name.startswith("delayed-refresh") and not rendering.is_set():
            rendering.set()
            assert release.wait(10)
        return original_render(*args)

    def edit() -> None:
        with psycopg2.connect(world.db.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE memory_facts SET fact_text = 'The lesson is on Friday.' WHERE id = %s",
                    (source,),
                )
            edited.set()
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)

    monkeypatch.setattr(working_context, "_render", delayed_render)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="delayed-refresh") as pool:
        delayed = pool.submit(working_context.refresh_working_context, TENANT)
        try:
            assert rendering.wait(10)
            changed = pool.submit(edit)
            assert edited.wait(10)
        finally:
            release.set()
        delayed.result(timeout=10)
        changed.result(timeout=10)
    content = world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    assert "Friday" in content and "Wednesday" not in content


def test_fresh_engine_process_reads_post_change_generated_context(world: World) -> None:
    """A new process loads the transactionally refreshed block, not a cached value."""
    import subprocess
    import sys

    from robothor.memory import working_context
    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q("DELETE FROM agent_memory_blocks WHERE tenant_id = %s", (TENANT,))
    source = _seed(world, "The service review is on Wednesday.", origin="user_stated")
    other = _seed(world, "The checklist remains in the cabinet.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET importance_score = 0.9 WHERE id = ANY(%s)",
        ([source, other],),
    )
    working_context.refresh_working_context(TENANT)

    params = world.db.conn.info
    env = dict(os.environ)
    env.update(
        {
            "ROBOTHOR_DB_HOST": params.host,
            "ROBOTHOR_DB_PORT": str(params.port),
            "ROBOTHOR_DB_NAME": params.dbname,
            "ROBOTHOR_DB_USER": params.user,
            "ROBOTHOR_TEST_DB_ALLOW": params.dbname,
        }
    )
    code = """from robothor.engine import warmup
warmup._defer_write = lambda *args, **kwargs: None
print(warmup._build_memory_blocks_section(['working_context'], 'test-tenant'))
"""

    def fresh() -> str:
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr[-800:]
        return result.stdout

    assert "Wednesday" in fresh()
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The service review is on Friday.' "
                "WHERE id = %s",
                (source,),
            )
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    after_edit = fresh()
    assert "Friday" in after_edit and "Wednesday" not in after_edit
    assert "cabinet" in after_edit

    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE memory_facts SET is_active = false WHERE id = %s", (source,))
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    after_forget = fresh()
    assert "Friday" not in after_forget and "Wednesday" not in after_forget
    assert "cabinet" in after_forget


def test_background_creation_keeps_a_manual_block_created_during_render(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    from robothor.memory import blocks, working_context

    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (TENANT,),
    )
    rendering, release = Event(), Event()
    original = working_context._render

    def delayed(*args: Any) -> str:
        if current_thread().name.startswith("new-snapshot"):
            rendering.set()
            assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(working_context, "_render", delayed)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="new-snapshot") as pool:
        background = pool.submit(working_context.refresh_working_context, TENANT)
        try:
            assert rendering.wait(10)
            assert blocks.write_block("working_context", "Manual staff checklist", TENANT)[
                "success"
            ]
        finally:
            release.set()
        result = background.result(timeout=10)
    assert blocks.read_block("working_context", TENANT)["content"] == "Manual staff checklist"
    assert not result["refreshed"]


def test_correction_withdraws_only_unsupported_preference_evidence_for_fresh_reader(
    world: World,
) -> None:
    import subprocess
    import sys

    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    first = _seed(world, "The owner prefers paper reports.", origin="user_stated")
    second = _seed(world, "The owner prefers paper reports for planning.", origin="user_stated")
    independent = _seed(world, "The owner prefers tea.", origin="user_stated")
    prefs = {
        "preferences": [
            {
                "preference": "Prefers paper reports",
                "confidence": 0.9,
                "evidence_fact_ids": [first, second],
            },
            {"preference": "Prefers tea", "confidence": 0.8, "evidence_fact_ids": [independent]},
            {"preference": "Staff-authored note", "confidence": "manual"},
        ],
        "summary": "Old summary",
    }
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id,block_name,content) "
        "VALUES (%s,'preferences',%s)",
        (TENANT, json.dumps(prefs)),
    )
    params = world.db.conn.info
    env = dict(os.environ)
    env.update(
        {
            "ROBOTHOR_DB_HOST": params.host,
            "ROBOTHOR_DB_PORT": str(params.port),
            "ROBOTHOR_DB_NAME": params.dbname,
            "ROBOTHOR_DB_USER": params.user,
            "ROBOTHOR_TEST_DB_ALLOW": params.dbname,
        }
    )
    code = """from robothor.engine import warmup
warmup._defer_write = lambda *args, **kwargs: None
print(warmup._build_memory_blocks_section(['preferences'], 'test-tenant'))
"""

    def fresh() -> str:
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr[-800:]
        return result.stdout

    assert "Prefers paper reports" in fresh()
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The owner prefers digital reports.' "
                "WHERE id = %s",
                (first,),
            )
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=first)
    after_first = json.loads(
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
            (TENANT,),
        )
    )
    assert after_first["preferences"][0]["evidence_fact_ids"] == [second]
    assert "Prefers paper reports" in fresh()

    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text = 'The owner prefers digital planning.' "
                "WHERE id = %s",
                (second,),
            )
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=second)
    after_second = json.loads(
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
            (TENANT,),
        )
    )
    assert {p["preference"] for p in after_second["preferences"]} == {
        "Prefers tea",
        "Staff-authored note",
    }
    delivered = fresh()
    assert "Prefers paper reports" not in delivered
    assert "Prefers tea" in delivered and "Staff-authored note" in delivered
    assert world.db.one("SELECT is_active FROM memory_facts WHERE id=%s", (independent,))


@pytest.mark.asyncio
async def test_delayed_preference_extraction_cannot_republish_a_corrected_source(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import preferences
    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    source = _seed(world, "The owner prefers paper reports.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    manual = json.dumps({"preferences": [{"preference": "Manual staff note"}]})
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id,block_name,content) "
        "VALUES (%s,'preferences',%s)",
        (TENANT, manual),
    )
    selected, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args: Any, **kwargs: Any) -> str:
        selected.set()
        await release.wait()
        return json.dumps({"preference": "Prefers paper reports", "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", delayed)
    pending = asyncio.create_task(preferences.extract_preferences_from_facts(tenant_id=TENANT))
    await asyncio.wait_for(selected.wait(), 5)
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text='The owner prefers digital reports.' "
                "WHERE id=%s",
                (source,),
            )
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    release.set()
    result = await asyncio.wait_for(pending, 5)
    assert result["new"] == result["reinforced"] == 0
    assert result["skipped"] == 1
    assert (
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
            (TENANT,),
        )
        == manual
    )


@pytest.mark.asyncio
async def test_extraction_does_not_turn_matching_manual_preference_into_cited_evidence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import preferences
    from robothor.memory.withdrawal import invalidate_fact_evidence

    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    source = _seed(world, "The owner prefers paper reports.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    manual = json.dumps(
        {"preferences": [{"preference": "Prefers paper reports", "confidence": "staff"}]}
    )
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id,block_name,content) "
        "VALUES (%s,'preferences',%s)",
        (TENANT, manual),
    )

    async def proposal(*args: Any, **kwargs: Any) -> str:
        return json.dumps({"preference": "Prefers paper reports", "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", proposal)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert result["candidates"] == result["skipped"] == 1
    assert result["new"] == result["reinforced"] == 0
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text='The owner prefers digital reports.' "
                "WHERE id=%s",
                (source,),
            )
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=source)
    assert (
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
            (TENANT,),
        )
        == manual
    )


def _preference_record(world: World, entry: dict[str, Any]) -> str:
    payload = json.dumps({"preferences": [entry]})
    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id,block_name,content) "
        "VALUES (%s,'preferences',%s)",
        (TENANT, payload),
    )
    return payload


def _stored_preferences(world: World) -> str:
    return world.db.one(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("wording", ["Prefers tea", "Usually drinks tea"])
async def test_one_source_never_reconfirms_itself_or_overrules_a_warning(
    world: World, monkeypatch: pytest.MonkeyPatch, wording: str
) -> None:
    from robothor.memory import preferences

    source = _seed(world, "The owner prefers tea.", origin="user_stated")
    newer = _seed(world, "The owner stopped drinking tea.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    before = _preference_record(
        world,
        {
            "preference": "Prefers tea",
            "confidence": 0.7,
            "evidence_fact_ids": [source],
            "stale": True,
            "stale_evidence_fact_ids": [newer],
        },
    )

    async def proposal(**kwargs: Any) -> str:
        return json.dumps({"preference": wording, "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", proposal)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert result == {"candidates": 1, "skipped": 1, "new": 0, "reinforced": 0}
    assert _stored_preferences(world) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("wording", ["Prefers tea", "prefers TEA without sugar"])
async def test_new_evidence_only_reinforces_the_words_it_supports(
    world: World, monkeypatch: pytest.MonkeyPatch, wording: str
) -> None:
    from robothor.memory import preferences
    from robothor.memory.withdrawal import invalidate_fact_evidence

    first = _seed(world, "The owner prefers tea without sugar.", origin="user_stated")
    second = _seed(world, f"Owner statement: {wording}.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (second,),
    )
    _preference_record(
        world,
        {
            "preference": "Prefers tea without sugar",
            "confidence": 0.7,
            "evidence_fact_ids": [first],
            "stale": True,
            "stale_evidence_fact_ids": [second],
        },
    )

    async def proposal(**kwargs: Any) -> str:
        return json.dumps({"preference": wording, "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", proposal)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE memory_facts SET is_active=false WHERE id=%s", (first,))
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=first)
    (surviving,) = json.loads(_stored_preferences(world))["preferences"]
    assert surviving["preference"].casefold() == wording.casefold()
    assert surviving["evidence_fact_ids"] == [second]
    assert not surviving["stale"] and "stale_evidence_fact_ids" not in surviving
    assert result["reinforced"] == int("sugar" in wording)
    assert result["new"] == int("sugar" not in wording)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["changed", "segment", "stable"])
async def test_drift_requires_the_same_fact_words_at_publication(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from datetime import UTC, datetime

    from robothor.memory import preferences

    first = _seed(world, "The owner prefers tea.", origin="user_stated")
    claim = "The owner stopped drinking tea."
    later = _seed(world, claim, origin="user_stated")
    before = _preference_record(
        world,
        {
            "preference": "Prefers tea",
            "confidence": 0.7,
            "evidence_fact_ids": [first],
        },
    )

    async def search(query: str, **kwargs: Any) -> list[dict[str, Any]]:
        if case == "changed":
            world.db.q(
                "UPDATE memory_facts SET fact_text='The owner drinks tea daily.' WHERE id=%s",
                (later,),
            )
        return [
            {
                "id": later,
                "created_at": datetime.now(UTC),
                "fact_text": claim,
                "similarity": 0.9,
                "kind": "segment" if case == "segment" else "fact",
            }
        ]

    monkeypatch.setattr("robothor.memory.facts.search_facts", search)
    result = await preferences.detect_drift(tenant_id=TENANT)
    if case == "stable":
        assert result == {"checked": 1, "marked_stale": 1}
        (saved,) = json.loads(_stored_preferences(world))["preferences"]
        assert saved["stale"] and saved["stale_evidence_fact_ids"] == [later]
    else:
        assert result == {"checked": 1, "marked_stale": 0}
        assert _stored_preferences(world) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", ["seed", "manual", "concurrent"])
async def test_preference_first_publication_preserves_existing_and_concurrent_staff_notes(
    world: World, monkeypatch: pytest.MonkeyPatch, initial: str
) -> None:
    from robothor.memory import block_budget, blocks, preferences

    source = _seed(world, "The owner prefers tea.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    note = "Staff wrote this before the generated preference arrived."

    def add_note() -> None:
        world.db.q(
            "INSERT INTO agent_memory_blocks (tenant_id,block_name,content) "
            "VALUES (%s,'preferences',%s)",
            (TENANT, note),
        )

    if initial == "seed":
        (seed,) = [row for row in blocks.DEFAULT_BLOCK_SEEDS if row[0] == "preferences"]
        world.db.q(
            "INSERT INTO agent_memory_blocks (tenant_id,block_name,block_type,max_chars) "
            "VALUES (%s,%s,%s,%s)",
            (TENANT, *seed),
        )
    elif initial == "manual":
        add_note()
    else:

        def after_initial_read() -> str:
            add_note()
            return "off"

        monkeypatch.setattr(block_budget, "budget_mode", after_initial_read)

    async def proposal(**kwargs: Any) -> str:
        return json.dumps({"applies": True, "preference": "Prefers tea"})

    monkeypatch.setattr(preferences.generation, "generate", proposal)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    if initial == "seed":
        assert result["new"] == 1
        (saved,) = json.loads(_stored_preferences(world))["preferences"]
        assert saved["preference"] == "Prefers tea"
        assert saved["evidence_fact_ids"] == [source]
    else:
        assert result == {"candidates": 1, "new": 0, "reinforced": 0, "skipped": 1}
        assert _stored_preferences(world) == note


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("reader", ["one", "batch", "warmup", "warnings"])
def test_preference_reader_rechecks_its_evidence_without_rewriting_notes(
    world: World, reader: str, legacy: bool
) -> None:
    from robothor.engine.warmup import _build_memory_blocks_section
    from robothor.memory import blocks, preferences

    ended = _seed(world, "Brief audio updates.", origin="user_stated")
    later = _seed(world, "Printed copies next month.", origin="user_stated")
    live = _seed(world, "Plain text please.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET valid_from=NOW()-INTERVAL '2 days', "
        "valid_to=NOW()-INTERVAL '1 day' WHERE id=%s",
        (ended,),
    )
    world.db.q("UPDATE memory_facts SET valid_from=NOW()+INTERVAL '1 day' WHERE id=%s", (later,))
    hand = {"preference": "Staff reminder", "confidence": "manual"}
    prefs = [
        {"preference": "Brief audio", "evidence_fact_ids": [ended]},
        {"preference": "Printed copies", "evidence_fact_ids": [later]},
        {
            "preference": "Plain text",
            "evidence_fact_ids": [ended, live],
            "stale": True,
            "stale_evidence_fact_ids": [ended],
        },
        hand,
    ]
    raw = json.dumps({"summary": "Brief audio and Printed copies", "preferences": prefs})
    if legacy:
        # Historical writer put the generated summary before the JSON.
        raw = preferences._format_summary(prefs) + "\n\n" + json.dumps({"preferences": prefs})
    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
        (TENANT,),
    )
    world.db.q(
        "INSERT INTO agent_memory_blocks (tenant_id, block_name, content) "
        "VALUES (%s, 'preferences', %s)",
        (TENANT, raw),
    )
    if reader == "warnings":
        assert preferences.get_stale_preferences(tenant_id=TENANT) == []
    else:
        if reader == "warmup":
            shown = _build_memory_blocks_section(["preferences"], tenant_id=TENANT)
        else:
            if reader == "one":
                shown = blocks.read_block("preferences", tenant_id=TENANT)["content"]
            else:
                shown = blocks.read_blocks(["preferences"], tenant_id=TENANT)["preferences"][
                    "content"
                ]
            assert json.loads(shown)["preferences"] == [
                {"preference": "Plain text", "evidence_fact_ids": [live]},
                hand,
            ]
        assert "Brief audio" not in shown and "Printed copies" not in shown
        assert "Plain text" in shown and "Staff reminder" in shown
        assert "[STALE]" not in shown
    assert (
        world.db.one(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id=%s AND block_name='preferences'",
            (TENANT,),
        )
        == raw
    )


@pytest.mark.asyncio
async def test_preference_scan_spends_calls_only_on_uncredited_current_evidence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import preferences
    from robothor.memory.withdrawal import invalidate_fact_evidence

    ended = _seed(world, "Usually reads on paper.", origin="user_stated")
    later = _seed(world, "Usually reads on a tablet.", origin="user_stated")
    current = _seed(world, "Usually reads on a phone.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=ANY(%s)",
        ([ended, later, current],),
    )
    world.db.q(
        "UPDATE memory_facts SET valid_from=NOW()-INTERVAL '2 days', "
        "valid_to=NOW()-INTERVAL '1 day' WHERE id=%s",
        (ended,),
    )
    world.db.q("UPDATE memory_facts SET valid_from=NOW()+INTERVAL '1 day' WHERE id=%s", (later,))
    _preference_record(world, {"preference": "Staff reminder"})
    prompts: list[str] = []

    async def propose(**kwargs: Any) -> str:
        prompts.append(kwargs["prompt"])
        choice = "phone" if "phone" in prompts[-1] else "laptop"
        return json.dumps({"preference": "Prefers a " + choice, "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", propose)
    assert (await preferences.extract_preferences_from_facts(tenant_id=TENANT))["new"] == 1
    assert (await preferences.extract_preferences_from_facts(tenant_id=TENANT))["new"] == 0
    assert len(prompts) == 1 and "phone" in prompts[0]
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memory_facts SET fact_text='Usually reads on a laptop.' WHERE id=%s",
                (current,),
            )
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=current)
    assert (await preferences.extract_preferences_from_facts(tenant_id=TENANT))["new"] == 1
    assert len(prompts) == 2 and "laptop" in prompts[1]
    assert "laptop" in _stored_preferences(world) and "phone" not in _stored_preferences(world)


@pytest.mark.asyncio
async def test_preference_scan_keeps_the_window_open_for_new_evidence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import preferences

    credited = world.db.q(
        "INSERT INTO memory_facts (tenant_id, fact_text, category, importance_score, origin) "
        "SELECT %s, 'Prefers paper, statement ' || s, 'preference', 0.9, 'user_stated' "
        "FROM generate_series(1, 80) AS s RETURNING id",
        (TENANT,),
    )
    _preference_record(
        world, {"preference": "Prefers paper", "evidence_fact_ids": [r[0] for r in credited]}
    )
    source = _seed(world, "Usually reads by daylight.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.6 WHERE id=%s",
        (source,),
    )
    prompts: list[str] = []

    async def propose(**kwargs: Any) -> str:
        prompts.append(kwargs["prompt"])
        return json.dumps({"preference": "Prefers daylight", "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", propose)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert len(prompts) == 1 and "daylight" in prompts[0]
    assert result["new"] == 1
    assert json.loads(_stored_preferences(world))["preferences"][-1]["evidence_fact_ids"] == [
        source
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", ["Prefers", " avoids. ", "Always:"])
async def test_preference_scan_rejects_a_label_without_a_claim(
    world: World, monkeypatch: pytest.MonkeyPatch, empty: str
) -> None:
    from robothor.memory import preferences

    source = _seed(world, "The reader prefers daylight.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    before = _preference_record(world, {"preference": "Staff reminder"})

    async def incomplete(**kwargs: Any) -> str:
        return json.dumps({"preference": empty, "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", incomplete)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert result == {"candidates": 1, "skipped": 1, "new": 0, "reinforced": 0}
    assert _stored_preferences(world) == before


@pytest.mark.asyncio
async def test_preference_scan_can_replace_a_cited_empty_label(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import blocks, preferences

    source = _seed(world, "Prefers daylight.", origin="user_stated")
    world.db.q(
        "UPDATE memory_facts SET category='preference', importance_score=0.9 WHERE id=%s",
        (source,),
    )
    manual = {"preference": "Always"}
    old = {"preference": "Prefers", "evidence_fact_ids": [source]}
    _preference_record(world, old)
    before = json.dumps({"preferences": [manual, old], "summary": "Prefers"})
    world.db.q(
        "UPDATE agent_memory_blocks SET content=%s WHERE tenant_id=%s AND block_name='preferences'",
        (before, TENANT),
    )

    async def proposal(**kwargs: Any) -> str:
        return json.dumps({"preference": "Prefers daylight", "applies": True})

    visible = json.loads(blocks.read_block("preferences", tenant_id=TENANT)["content"])
    assert visible["preferences"] == [manual] and "Prefers" not in visible["summary"]
    assert _stored_preferences(world) == before
    monkeypatch.setattr(preferences.generation, "generate", proposal)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert result["new"] == 1
    note, learned = json.loads(_stored_preferences(world))["preferences"]
    assert note == manual
    assert learned["preference"] == "Prefers daylight"
    assert learned["evidence_fact_ids"] == [source]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["real", "legacy", "ordinary", "mismatch", "expired"])
async def test_preference_retains_only_verified_consolidated_evidence(
    world: World, case: str
) -> None:
    from robothor.memory import lifecycle, preferences
    from robothor.memory.withdrawal import invalidate_fact_evidence

    anchor = "The reader prefers paper."
    first = _seed(world, anchor, origin="user_stated")
    second = _seed(
        world, "The reader chooses paper for drafts.", origin="user_stated", anchor=anchor
    )
    world.db.q("UPDATE memory_facts SET category='preference' WHERE id=ANY(%s)", ([first, second],))
    (group,) = await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=TENANT)
    learned = {
        "preference": "Prefers paper",
        "confidence": 0.75,
        "evidence_fact_ids": [first],
        "last_confirmed": "2026-01-01",
    }
    standalone = _seed(world, "Another request for paper.", origin="user_stated")
    _preference_record(world, dict(learned, evidence_fact_ids=[first, standalone]))
    summary = await lifecycle.store_consolidated(group, "The reader prefers paper for drafts.")
    assert summary
    if case == "legacy":
        world.db.q(
            "UPDATE memory_facts SET metadata=metadata-'source_fact_ids' WHERE id=%s", (summary,)
        )
    elif case == "ordinary":
        world.db.q("UPDATE memory_facts SET source_type='manual' WHERE id=%s", (summary,))
    elif case == "mismatch":
        world.db.q(
            "UPDATE memory_facts SET metadata=metadata || "
            "jsonb_build_object('source_fact_ids',jsonb_build_array(%s::int)) WHERE id=%s",
            (second, summary),
        )
    elif case == "expired":
        world.db.q("UPDATE memory_facts SET valid_to=NOW() WHERE id=%s", (first,))

    backed = case in {"real", "legacy"}
    (shown,) = preferences._load_preferences(TENANT)
    assert shown["evidence_fact_ids"] == ([first, standalone] if backed else [standalone])
    with psycopg2.connect(world.db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE memory_facts SET is_active=false WHERE id=%s", (standalone,))
        invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=standalone)
    expected = [learned] if backed else []
    assert preferences._load_preferences(TENANT) == expected
    assert json.loads(_stored_preferences(world))["preferences"] == expected
    if backed:
        with psycopg2.connect(world.db.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE memory_facts SET is_active=false WHERE id=%s", (summary,))
            invalidate_fact_evidence(conn, tenant_id=TENANT, fact_id=summary)
        assert preferences._load_preferences(TENANT) == []
        assert "Prefers paper" not in _stored_preferences(world)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same", "replace", "expire"])
async def test_drift_matches_visible_support_without_removing_the_rest(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from datetime import UTC, datetime

    from robothor.memory import preferences

    ended = _seed(world, "Earlier preference for tea.", origin="user_stated")
    live = _seed(world, "Prefers tea.", origin="user_stated")
    other = _seed(world, "Now drinks water.", origin="user_stated")
    world.db.q("UPDATE memory_facts SET valid_to=NOW() WHERE id=%s", (ended,))
    entry = {"preference": "Prefers tea", "evidence_fact_ids": [ended, live]}
    _preference_record(world, entry)

    async def search(query: str, **kwargs: Any) -> list[dict[str, Any]]:
        if change == "replace":
            _preference_record(world, dict(entry, evidence_fact_ids=[other]))
        if change == "expire":
            world.db.q("UPDATE memory_facts SET valid_to=NOW() WHERE id=%s", (live,))
        return [
            {
                "id": other,
                "created_at": datetime.now(UTC),
                "fact_text": "Now drinks water.",
                "similarity": 0.9,
                "kind": "fact",
            }
        ]

    monkeypatch.setattr("robothor.memory.facts.search_facts", search)
    result = await preferences.detect_drift(tenant_id=TENANT)
    assert result == {"checked": 1, "marked_stale": int(change == "same")}
    (saved,) = json.loads(_stored_preferences(world))["preferences"]
    if change == "same":
        assert saved == dict(entry, stale=True, stale_evidence_fact_ids=[other])
    else:
        assert "stale" not in saved


@pytest.mark.asyncio
async def test_a_consolidation_cannot_reconfirm_its_own_preference(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.memory import lifecycle, preferences

    anchor = "The reader prefers tea."
    first = _seed(world, anchor, origin="user_stated")
    second = _seed(world, "The reader chooses tea.", origin="user_stated", anchor=anchor)
    world.db.q("UPDATE memory_facts SET category='preference' WHERE id=ANY(%s)", ([first, second],))
    (group,) = await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=TENANT)
    original = _preference_record(
        world,
        {
            "preference": "Prefers tea",
            "confidence": 0.75,
            "evidence_fact_ids": [first, second],
            "last_confirmed": "2026-01-01",
        },
    )
    summary = await lifecycle.store_consolidated(group, "The reader likes tea best.")
    assert summary
    world.db.q("UPDATE memory_facts SET importance_score=0.9 WHERE id=%s", (summary,))

    async def propose(**kwargs: Any) -> str:
        return json.dumps({"preference": "Prefers tea", "applies": True})

    monkeypatch.setattr(preferences.generation, "generate", propose)
    result = await preferences.extract_preferences_from_facts(tenant_id=TENANT)
    assert not result["reinforced"] and not result["new"]
    assert _stored_preferences(world) == original


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["own", "legacy", "independent", "mixed", "nested"])
@pytest.mark.parametrize("already_saved", [False, True])
async def test_drift_requires_evidence_outside_the_cited_summary(
    world: World, monkeypatch: pytest.MonkeyPatch, source: str, already_saved: bool
) -> None:
    from datetime import UTC, datetime

    from robothor.memory import lifecycle, preferences

    anchor = "The reader prefers paper."
    first = _seed(world, anchor, origin="user_stated")
    second = _seed(world, "The reader likes paper for drafts.", origin="user_stated", anchor=anchor)
    (group,) = await lifecycle.find_consolidation_candidates(min_group_size=2, tenant_id=TENANT)
    words = "The reader prefers paper for drafts."
    summary = await lifecycle.store_consolidated(group, words)
    assert summary
    evidence = [first, second]
    if source == "legacy":
        world.db.q(
            "UPDATE memory_facts SET metadata=metadata-'source_fact_ids' WHERE id=%s", (summary,)
        )
    elif source == "nested":
        other = _seed(world, "The reader uses paper.", origin="user_stated")
        evidence.append(other)
        combined = _seed(world, words, origin="user_stated")
        world.db.q(
            "UPDATE memory_facts SET source_type='consolidation', "
            "source_content='[consolidated from similar facts]', "
            "metadata=jsonb_build_object('source_fact_ids',%s::int[]) WHERE id=%s",
            ([summary, other], combined),
        )
        world.db.q(
            "UPDATE memory_facts SET is_active=false,superseded_by=%s WHERE id=ANY(%s)",
            (combined, [summary, other]),
        )
        summary = combined
    candidates = [(summary, words)]
    expected = []
    if source == "mixed":
        evidence = [first]
        expected = [summary]
    if source == "independent":
        change = "The reader now prefers electronic drafts."
        newer = _seed(world, change, origin="user_stated")
        candidates.append((newer, change))
        expected = [newer]

    entry = {"preference": "Prefers paper", "evidence_fact_ids": evidence}
    if already_saved:
        entry.update(stale=True, stale_evidence_fact_ids=[fid for fid, _ in candidates])
    original = _preference_record(world, entry)
    if not already_saved:

        async def search(query: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [
                {
                    "id": fid,
                    "created_at": datetime.now(UTC),
                    "kind": "fact",
                    "similarity": 0.9,
                    "fact_text": text,
                }
                for fid, text in candidates
            ]

        monkeypatch.setattr("robothor.memory.facts.search_facts", search)
        result = await preferences.detect_drift(tenant_id=TENANT)
        assert result == {"checked": 1, "marked_stale": int(bool(expected))}
    (visible,) = preferences._load_preferences(TENANT)
    assert visible["evidence_fact_ids"] == evidence
    assert bool(visible.get("stale")) == bool(expected)
    assert visible.get("stale_evidence_fact_ids", []) == expected
    if already_saved or not expected:
        assert _stored_preferences(world) == original
    else:
        (saved,) = json.loads(_stored_preferences(world))["preferences"]
        assert saved["stale_evidence_fact_ids"] == expected
