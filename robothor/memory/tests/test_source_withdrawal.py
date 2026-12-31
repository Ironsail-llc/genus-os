"""Source withdrawal uses only proven conversation turns and keeps chat rows."""

from datetime import UTC, datetime

import pytest

from robothor.memory import source_withdrawal


def test_trusted_refs_require_authoritative_matching_ingest_provenance():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 12,
            "turn_refs": [10, 12],
        },
    }
    assert source_withdrawal.trusted_source_refs(
        "conversation", "conversation:session-a#10-12", metadata
    ) == ("session-a", [10, 12])
    assert (
        source_withdrawal.trusted_source_refs(
            "conversation", "conversation:session-b#10-12", metadata
        )
        is None
    )
    assert (
        source_withdrawal.trusted_source_refs(
            "conversation",
            "conversation:session-a#10-12",
            {
                **metadata,
                "source": {**metadata["source"], "turn_refs": [10, True]},
            },
        )
        is None
    )


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []
        self.rowcount = 0

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        self.rowcount = 0

    def fetchone(self):
        return self.rows.pop(0)

    def fetchall(self):
        return self.rows.pop(0)


def test_source_write_rejects_withdrawn_exact_turn_under_message_lock():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 12,
            "turn_refs": [10, 12],
        },
    }
    cur = Cursor([(9,), [(10, None), (12, object())]])
    assert not source_withdrawal.source_write_allowed(
        cur,
        tenant_id="test-tenant",
        source_type="conversation",
        source_content="conversation:session-a#10-12",
        metadata=metadata,
    )
    assert "FOR SHARE" in cur.calls[-1][0]
    assert cur.calls[-1][1] == (9, [10, 12])


def test_source_write_requires_recall_free_cited_turns():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 10,
            "turn_refs": [10],
        },
    }
    cur = Cursor([(9,), []])
    assert not source_withdrawal.source_write_allowed(
        cur,
        tenant_id="test-tenant",
        source_type="conversation",
        source_content="conversation:session-a#10-10",
        metadata=metadata,
    )
    assert "memory_withdrawn_at" in cur.calls[-1][0]


def test_segment_writer_rechecks_recall_free_source_turns():
    cur = Cursor([(1,)])
    assert source_withdrawal.source_turns_available(cur, 9, [10])
    assert "memory_withdrawn_at" in cur.calls[-1][0]


def test_source_write_allows_other_sources_without_database_reads():
    cur = Cursor([])
    assert source_withdrawal.source_write_allowed(
        cur,
        tenant_id="test-tenant",
        source_type="document",
        source_content="document:one",
        metadata={},
    )
    assert not cur.calls


def test_source_write_rejects_missing_turn_and_malformed_ingest_provenance():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 12,
            "turn_refs": [10, 12],
        },
    }
    cur = Cursor([(9,), [(10, None)]])
    assert not source_withdrawal.source_write_allowed(
        cur,
        tenant_id="test-tenant",
        source_type="conversation",
        source_content="conversation:session-a#10-12",
        metadata=metadata,
    )
    malformed = {**metadata, "source": {**metadata["source"], "turn_refs": [True]}}
    assert not source_withdrawal.source_write_allowed(
        Cursor([]),
        tenant_id="test-tenant",
        source_type="conversation",
        source_content="conversation:session-a#10-12",
        metadata=malformed,
    )
    assert not source_withdrawal.source_write_allowed(
        Cursor([]),
        tenant_id="test-tenant",
        source_type="conversation",
        source_content="conversation:session-a#10-12",
        metadata={},
    )


def test_withdrawal_requires_real_cited_rows_and_does_not_mark_partial_match():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 12,
            "turn_refs": [10, 12],
        },
    }
    cur = Cursor(
        [
            ("conversation", "conversation:session-a#10-12", metadata),
            (9,),
            [(10, {"role": "user"})],
        ]
    )
    assert source_withdrawal.withdraw_fact_turns(cur, tenant_id="test-tenant", fact_id=5) == 0
    assert not any("UPDATE chat_messages" in sql for sql, _ in cur.calls)


def test_withdrawal_repairs_retained_turns_without_withdrawn_echo(monkeypatch):
    def record_batch(cur, sql, values, *, fetch=False):
        cur.calls.extend((sql, params) for params in values)
        if fetch:
            return [(row[3], row[5], n + 10) for n, row in enumerate(values)]
        return None

    monkeypatch.setattr("psycopg2.extras.execute_values", record_batch)
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 2,
            "end_ref": 2,
            "turn_refs": [2],
        },
    }
    now = datetime(2026, 1, 1, tzinfo=UTC)
    cur = Cursor(
        [
            ("conversation", "conversation:session-a#1-4", metadata),
            (9,),
            [(2, {"role": "user", "content": "wrong claim"}, None)],
            (3, {"role": "assistant", "content": "wrong claim echoed"}, None),
            [(1, 4, None, "user", "user:alice")],
            [],  # No surviving window had a usable embedding.
            (0,),
            [
                (1, 1, {"role": "user", "content": "independent first"}, now, None),
                (1, 4, {"role": "user", "content": "independent later"}, now, None),
            ],
        ]
    )
    assert source_withdrawal.withdraw_fact_turns(cur, tenant_id="test-tenant", fact_id=5) == 2
    update = next(params for sql, params in cur.calls if sql.startswith("UPDATE chat_messages"))
    assert update == (9, [2, 3])
    rebuilt = [params for sql, params in cur.calls if sql.startswith("INSERT INTO memory_segments")]
    assert len(rebuilt) == 2
    assert {params[3] for params in rebuilt} == {1, 4}
    assert all("wrong claim" not in params[9] for params in rebuilt)
    windows = [
        params for sql, params in cur.calls if sql.startswith("INSERT INTO memory_segment_windows")
    ]
    assert [params[:3] for params in windows] == [(10, 0, 1), (11, 1, 4)]
    assert all("wrong claim" not in params[-1] for params in windows)
    repair_read = next(
        sql
        for sql, _ in cur.calls
        if "FROM chat_messages WHERE session_id" in sql and "BETWEEN" in sql
    )
    assert "memory_withdrawn_at IS NULL" in repair_read


def test_a_second_change_withdraws_only_remaining_proven_citations():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 2,
            "end_ref": 4,
            "turn_refs": [2, 4],
        },
    }
    cur = Cursor(
        [
            ("conversation", "conversation:session-a#2-4", metadata),
            (9,),
            [
                (2, {"role": "user", "content": "old sentence"}, object()),
                (4, {"role": "assistant", "content": "remaining independent citation"}, None),
            ],
            (3, {"role": "assistant", "content": "later live reply"}, None),
        ]
    )
    evidence = source_withdrawal.fact_source_turns(
        cur, tenant_id="test-tenant", fact_id=5, lock=True
    )
    assert evidence is not None and evidence.ids == [4]
    assert evidence.linked_ids == [2, 4]
    assert "memory_withdrawn_at" in cur.calls[-1][0]


def test_same_turn_duplicates_are_linked_but_distinct_statements_survive(monkeypatch):
    from robothor.memory import withdrawal

    cited = source_withdrawal.TurnEvidence(
        "session-a", 9, [10, 11], {10: "Old statement. Independent statement."}
    )
    monkeypatch.setattr(withdrawal, "fact_source_turns", lambda *_a, **_kw: cited)
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 10,
            "end_ref": 10,
            "turn_refs": [10],
        },
    }
    cur = Cursor(
        [
            ("shared", None),
            [
                (21, "Old statement in other words.", "conversation:session-a#10-11", metadata),
                (22, "Independent statement.", "conversation:session-a#10-11", metadata),
            ],
        ]
    )
    siblings, turns = withdrawal._same_turn_dependents(
        cur, tenant_id="test-tenant", fact_id=20, previous_text="Old statement."
    )
    assert siblings == [21]
    assert turns is cited
    assert "scope_id IS NOT DISTINCT FROM" in cur.calls[-1][0]
    assert "personal_correction" in cur.calls[-1][0]


def test_fact_changes_take_a_transaction_lock_before_row_locks():
    from robothor.memory import withdrawal

    cur = Cursor([])
    withdrawal.lock_fact_changes(cur, "test-tenant")
    assert "pg_advisory_xact_lock" in cur.calls[0][0]
    assert cur.calls[0][1] == ("test-tenant",)


def test_shared_citation_does_not_link_unrelated_first_person_or_reply_facts(monkeypatch):
    from robothor.memory import withdrawal

    cited = source_withdrawal.TurnEvidence(
        "session-a", 9, [10, 11], {10: "I live in Boston, work at Acme and have a Friday flight."}
    )
    monkeypatch.setattr(withdrawal, "fact_source_turns", lambda *_a, **_kw: cited)

    def sibling(key, text, turn=10):
        metadata = {
            "extraction": "conversation",
            "source": {
                "kind": "conversation",
                "ref": "session-a",
                "start_ref": turn,
                "end_ref": turn,
                "turn_refs": [turn],
            },
        }
        return key, text, "conversation:session-a#10-11", metadata

    cur = Cursor(
        [
            ("shared", None),
            [
                sibling(21, "The user lives in Boston."),
                sibling(22, "The user works at Acme."),
                sibling(23, "The assistant confirmed the user's Friday flight.", 11),
                sibling(24, "The assistant suggested a morning train.", 11),
                sibling(25, "The user's return flight is on Sunday."),
            ],
        ]
    )
    siblings, _ = withdrawal._same_turn_dependents(
        cur, tenant_id="test-tenant", fact_id=20, previous_text="The user's flight is on Friday."
    )
    assert siblings == [23]


async def test_delayed_source_write_takes_locks_before_touching_any_fact(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from robothor.memory import facts

    calls = []

    class WriteCursor:
        def execute(self, sql, params=()):
            if "pg_advisory_xact_lock_shared" in sql:
                calls.append("writer lock")
            if "FOR SHARE" in sql:
                calls.append("source")

        def fetchone(self):
            return (9,)

        def fetchall(self):
            return [(10, None)]

    conn = SimpleNamespace(cursor=WriteCursor)
    monkeypatch.setattr(facts, "get_connection", lambda: nullcontext(conn))
    monkeypatch.setattr(facts, "_insert_fact", lambda *a, **kw: calls.append("fact") or 77)

    saved = await facts.store_fact(
        {"fact_text": "The user lives in Boston.", "category": "personal"},
        "conversation:session-a#10-10",
        "conversation",
        {
            "extraction": "conversation",
            "source": {
                "kind": "conversation",
                "ref": "session-a",
                "start_ref": 10,
                "end_ref": 10,
                "turn_refs": [10],
            },
        },
        tenant_id="test-tenant",
        embedding=[1.0],
        after_insert=lambda *_: calls.append("close"),
    )
    assert saved == 77
    assert calls == ["writer lock", "source", "fact", "close"]


def test_shared_subject_words_alone_do_not_prove_a_copy():
    from robothor.memory.withdrawal import _repeats_claim

    assert not _repeats_claim(
        "Alice manages all incoming workshop supply orders.",
        "Morgan manages all incoming workshop supply orders.",
        None,
    )
    assert not _repeats_claim(
        "The user ordered a blue folder.", "The user never ordered a blue folder.", None
    )
    assert not _repeats_claim(
        "The user signed the permit in May.", "The user signed the permit in May last year.", None
    )


@pytest.mark.parametrize("owner", [None, "person:sample"])
@pytest.mark.parametrize(
    "first,second",
    [
        ("The user helps Morgan.", "Morgan helps the user."),
        ("The user is Morgan's backup.", "Morgan is the user's backup."),
        ("You are Morgan's contact.", "Morgan is your contact."),
        ("The user follows Morgan.", "Morgan follows the user."),
        ("The user has a dog.", "The user's daughter has a dog."),
        ("The user has a dog.", "The user has a dog collar."),
        (
            "The user has a ticket from Denver to Boston.",
            "The user has a ticket to Denver from Boston.",
        ),
        ("The user keeps a map in the car.", "The user keeps a map on the car."),
        (
            "The user put the red box on the top shelf of the west cabinet.",
            "The assistant recommended the user to keep the red box on the top shelf.",
        ),
        ("The user has a dog.", "The assistant has a dog."),
        (
            "The user said the return flight is on Friday at noon.",
            "The assistant said the return flight is on Friday at midnight.",
        ),
        ("The user lives in Boston.", "The user's daughter lives in Boston."),
        ("The user is attending the Denver offsite.", "Bob is attending the Denver offsite."),
        ("I keep a red notebook.", "Morgan and I keep a red notebook."),
        (
            "The user said Alice handles the weekend supply orders.",
            "The assistant said Morgan handles the weekend supply orders.",
        ),
    ],
)
def test_another_subject_can_share_a_predicate_in_either_direction(owner, first, second):
    from robothor.memory.withdrawal import _repeats_claim

    assert not _repeats_claim(first, second, owner)
    assert not _repeats_claim(second, first, owner)


@pytest.mark.parametrize(
    "first,second",
    [
        ("Use the left shelf.", "The left shelf is recommended."),
        (
            "The user said the return flight is on Friday at noon.",
            "The assistant said the return flight is on Friday.",
        ),
        (
            "The user said the train leaves on Tuesday at 4pm.",
            "The assistant confirmed the train leaves on Tuesday.",
        ),
        ("The user has a dog.", "The assistant confirmed that the user has a dog."),
        ("The user is Morgan's backup.", "The assistant confirmed that you are Morgan's backup."),
        ("The user is Morgan's backup.", "Morgan's backup is you."),
        ("My contact is Morgan.", "Morgan is your contact."),
        (
            "The user placed the yellow stamp roll in the back drawer on Tuesday.",
            "The assistant recommended the user to keep the yellow stamp roll in the back drawer.",
        ),
    ],
)
def test_explicit_reporting_phrases_still_link_both_directions(first, second):
    from robothor.memory.withdrawal import _repeats_claim

    assert _repeats_claim(first, second, None)
    assert _repeats_claim(second, first, None)


@pytest.mark.parametrize(
    ("ending", "repeated"),
    [
        ("on March 2, 2026", True),
        ("on 2026-03-02", True),
        ("on February 30, 2026", False),
        ("on the bottom shelf", False),
    ],
)
def test_placement_reply_can_omit_a_date_but_not_location_details(ending, repeated):
    from robothor.memory.withdrawal import _repeats_claim

    claim = f"The user stored the yellow stamp roll in the back drawer {ending}."
    reply = "The assistant recommended the user to keep the yellow stamp roll in the back drawer."
    assert _repeats_claim(claim, reply, None) is repeated
    assert _repeats_claim(reply, claim, None) is repeated


@pytest.mark.parametrize(
    ("restatement", "matches"),
    [
        ("store the stamp roll in the west drawer", True),
        ("store the stamp roll on the west drawer", False),
        ("store the stamp roll in the east drawer", False),
        ("store the stamp rack in the west drawer", False),
        ("store the stamp roll in the west drawer on March 3, 2026", False),
        ("store the stamp roll in the west drawer next month", False),
        ("move the stamp roll from the west drawer", False),
    ],
)
def test_storage_echo_requires_the_whole_placement(restatement, matches):
    from robothor.memory.withdrawal import _repeats_claim

    original = "The user stored the stamp roll in the west drawer on March 2, 2026."
    reply = f"The assistant recommended the user to {restatement}."
    assert _repeats_claim(original, reply, "user:sample") is matches
    assert _repeats_claim(reply, original, "user:sample") is matches
    assert not _repeats_claim(original, reply.replace("the user", "Morgan"), None)


def test_already_withdrawn_citation_still_links_its_echo_without_rewriting_history():
    metadata = {
        "extraction": "conversation",
        "source": {
            "kind": "conversation",
            "ref": "session-a",
            "start_ref": 2,
            "end_ref": 2,
            "turn_refs": [2],
        },
    }
    cur = Cursor(
        [
            ("conversation", "conversation:session-a#2-3", metadata),
            (9,),
            [(2, {"role": "user", "content": "First. Second."}, object())],
            (3, {"role": "assistant", "content": "Second."}, object()),
        ]
    )
    evidence = source_withdrawal.fact_source_turns(
        cur, tenant_id="test-tenant", fact_id=5, lock=True
    )
    assert evidence is not None and evidence.ids == []
    assert evidence.linked_ids == [2, 3]
    assert evidence.separate_statement([2], "First.", "Second.")
    before = len(cur.calls)
    assert source_withdrawal.withdraw_turns(cur, "test-tenant", evidence) == 0
    assert len(cur.calls) == before
