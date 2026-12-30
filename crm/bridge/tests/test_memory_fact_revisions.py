"""A draft or forget preview refers to the fact the editor read."""

from __future__ import annotations

import re

import pytest
from fastapi import HTTPException

from robothor.constants import DEFAULT_TENANT

pytestmark = pytest.mark.integration


@pytest.fixture
def fact(db_conn):
    from routers import memory_facts

    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO memory_facts (fact_text, category, entities, tenant_id, is_active) "
            "VALUES (%s, 'fact', %s, %s, true) RETURNING id",
            ("The review is on Wednesday", ["Weekly review"], DEFAULT_TENANT),
        )
        identifier = int(cur.fetchone()[0])
        yield cur, identifier, memory_facts


@pytest.mark.parametrize(
    "change",
    [
        "fact_text = 'The review is on Friday'",
        "category = 'event'",
        "entities = ARRAY['Monthly review']",
        "metadata = jsonb_build_object('operator_confirmed', jsonb_build_object('at', now()))",
        "is_active = false, valid_to = now()",
    ],
)
def test_a_draft_and_a_preview_distinguish_newer_decisions(fact, change):
    cur, identifier, page = fact
    before = page._load(cur, identifier, DEFAULT_TENANT)
    cur.execute(
        f"UPDATE memory_facts SET {change} WHERE id = %s",  # noqa: S608 -- fixed cases above
        (identifier,),
    )
    after = page._load(cur, identifier, DEFAULT_TENANT)
    assert before.get("read_stamp") != after.get("read_stamp")
    for request in (page.EditRequest, page.ForgetRequest):
        body = request(read_stamp=before["read_stamp"])
        with pytest.raises(HTTPException) as stale:
            page._check_read_stamp(cur, identifier, DEFAULT_TENANT, body)
        assert stale.value.status_code == 412
        assert "Friday" not in stale.value.detail
        assert page._load(cur, identifier, DEFAULT_TENANT) == after
        current = request(read_stamp=after["read_stamp"])
        page._check_read_stamp(cur, identifier, DEFAULT_TENANT, current)


def test_refreshes_and_usage_do_not_invalidate_a_draft(fact):
    cur, identifier, page = fact
    before = page._load(cur, identifier, DEFAULT_TENANT)
    cur.execute(
        "UPDATE memory_facts SET access_count = access_count + 1, last_accessed = now(), "
        "importance_score = 0.4, updated_at = now() WHERE id = %s",
        (identifier,),
    )
    after = page._load(cur, identifier, DEFAULT_TENANT)
    stamp = before.get("read_stamp")
    assert stamp and re.fullmatch("[0-9a-f]{64}", stamp)
    assert stamp == after["read_stamp"]
    page._check_read_stamp(cur, identifier, DEFAULT_TENANT, page.EditRequest(read_stamp=stamp))


def test_a_supplied_invalid_stamp_cannot_be_treated_as_an_older_client(fact):
    cur, identifier, page = fact
    for request in (page.EditRequest, page.ForgetRequest):
        page._check_read_stamp(cur, identifier, DEFAULT_TENANT, request(reason="old client"))
        for invalid in (None, False, [], "", "abc", "q" * 64):
            with pytest.raises(HTTPException) as malformed:
                page._check_read_stamp(cur, identifier, DEFAULT_TENANT, request(read_stamp=invalid))
            assert malformed.value.status_code == 422
            assert isinstance(malformed.value.detail, str)


def test_reconfirming_the_same_text_is_a_new_decision(fact):
    cur, identifier, page = fact
    stamps = []
    for when in ("2025-01-02", "2025-01-03"):
        cur.execute(
            "UPDATE memory_facts SET metadata = jsonb_build_object("
            "'operator_confirmed', jsonb_build_object('at', %s::text)) WHERE id = %s",
            (when, identifier),
        )
        stamps.append(page._load(cur, identifier, DEFAULT_TENANT).get("read_stamp"))
    assert stamps[0] != stamps[1]
