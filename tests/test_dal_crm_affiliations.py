"""Company hierarchy, external identifiers and affiliations in the CRM DAL.

A plugin that syncs an organization chart from an outside system keys every
row by that system's id, never by name: a renamed company stays one row, two
companies that share a name stay two. These run against the real test
database; each test rolls back.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

import psycopg2
import pytest

from robothor.constants import DEFAULT_TENANT

pytestmark = pytest.mark.integration

SYSTEM = "test-system"
OTHER_TENANT = "test-tenant-b"


@pytest.fixture
def other_tenant(db_cursor):
    db_cursor.execute(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Tenant B') ON CONFLICT DO NOTHING",
        (OTHER_TENANT,),
    )
    return OTHER_TENANT


def _ext(prefix: str = "x") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _count(cur: Any, sql: str, params: tuple[Any, ...]) -> int:
    cur.execute(sql, params)
    row = cur.fetchone()
    return int(next(iter(row.values())) if isinstance(row, dict) else row[0])


# ── upsert_company_by_identifier ─────────────────────────────────────────────


class TestUpsertCompanyByIdentifier:
    def test_creates_then_is_a_no_op(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import get_company, upsert_company_by_identifier

        ext = _ext()
        first = upsert_company_by_identifier(SYSTEM, ext, name="Acme Holdings")
        assert first["created"] is True
        assert get_company(first["id"])["name"] == "Acme Holdings"
        db_cursor.execute("SELECT updated_at FROM crm_companies WHERE id = %s", (first["id"],))
        stamp = db_cursor.fetchone()["updated_at"]

        again = upsert_company_by_identifier(SYSTEM, ext, name="Acme Holdings")
        assert again == {**first, "created": False, "updated": False}
        db_cursor.execute("SELECT updated_at FROM crm_companies WHERE id = %s", (first["id"],))
        assert db_cursor.fetchone()["updated_at"] == stamp
        assert (
            _count(
                db_cursor, "SELECT count(*) FROM crm_companies WHERE name = %s", ("Acme Holdings",)
            )
            == 1
        )

    def test_a_changed_name_renames_the_same_row(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import get_company, upsert_company_by_identifier

        ext = _ext()
        first = upsert_company_by_identifier(SYSTEM, ext, name="Old Name")
        renamed = upsert_company_by_identifier(SYSTEM, ext, name="New Name")
        assert renamed["id"] == first["id"]
        assert renamed["created"] is False
        assert renamed["updated"] is True
        assert get_company(first["id"])["name"] == "New Name"

    def test_never_matches_by_name(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import create_company, upsert_company_by_identifier

        existing = create_company("Same Name Co")
        a = upsert_company_by_identifier(SYSTEM, _ext(), name="Same Name Co")
        b = upsert_company_by_identifier(SYSTEM, _ext(), name="Same Name Co")
        assert len({existing, a["id"], b["id"]}) == 3

    def test_sets_parent_and_fields(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import get_company, upsert_company_by_identifier

        parent = upsert_company_by_identifier(SYSTEM, _ext(), name="Parent Co")
        child = upsert_company_by_identifier(
            SYSTEM,
            _ext(),
            name="Child Co",
            parent_company_id=parent["id"],
            fields={"address_city": "Springfield", "domain_name": "example.com"},
        )
        got = get_company(child["id"])
        assert got["parentCompanyId"] == parent["id"]
        assert got["domainName"] == "example.com"

    def test_rejects_unknown_fields_and_blank_keys(self, mock_get_connection):
        from robothor.crm.dal import upsert_company_by_identifier

        with pytest.raises(ValueError):
            upsert_company_by_identifier(SYSTEM, _ext(), name="Acme", fields={"tenant_id": "x"})
        with pytest.raises(ValueError):
            upsert_company_by_identifier(SYSTEM, "  ", name="Acme")
        with pytest.raises(ValueError):
            upsert_company_by_identifier("", _ext(), name="Acme")
        with pytest.raises(ValueError):
            upsert_company_by_identifier(SYSTEM, _ext(), name=" ")

    def test_a_soft_deleted_company_is_reported_not_resurrected(
        self, db_cursor, mock_get_connection
    ):
        from robothor.crm.dal import delete_company, get_company, upsert_company_by_identifier

        ext = _ext()
        first = upsert_company_by_identifier(SYSTEM, ext, name="Gone Co")
        assert delete_company(first["id"])

        again = upsert_company_by_identifier(SYSTEM, ext, name="Gone Co Renamed")
        assert again["id"] == first["id"]
        assert again["deleted"] is True
        assert again["created"] is False
        assert get_company(first["id"]) is None
        db_cursor.execute("SELECT name FROM crm_companies WHERE id = %s", (first["id"],))
        assert db_cursor.fetchone()["name"] == "Gone Co"

        restored = upsert_company_by_identifier(SYSTEM, ext, name="Back Co", restore=True)
        assert restored["deleted"] is False
        assert get_company(first["id"])["name"] == "Back Co"

    def test_identifiers_are_per_tenant(self, other_tenant, mock_get_connection):
        from robothor.crm.dal import get_company_by_identifier, upsert_company_by_identifier

        ext = _ext()
        a = upsert_company_by_identifier(SYSTEM, ext, name="Acme")
        b = upsert_company_by_identifier(SYSTEM, ext, name="Acme", tenant_id=other_tenant)
        assert a["id"] != b["id"]
        assert get_company_by_identifier(SYSTEM, ext)["id"] == a["id"]
        assert get_company_by_identifier(SYSTEM, ext, tenant_id=other_tenant)["id"] == b["id"]

    def test_a_parent_in_another_tenant_is_refused(self, other_tenant, mock_get_connection):
        from robothor.crm.dal import upsert_company_by_identifier

        foreign = upsert_company_by_identifier(SYSTEM, _ext(), name="B", tenant_id=other_tenant)
        with pytest.raises(ValueError):
            upsert_company_by_identifier(SYSTEM, _ext(), name="A", parent_company_id=foreign["id"])


class TestHierarchy:
    def test_children_and_parent_chain(self, mock_get_connection):
        from robothor.crm.dal import (
            delete_company,
            get_company_parent_chain,
            list_company_children,
            upsert_company_by_identifier,
        )

        top = upsert_company_by_identifier(SYSTEM, _ext(), name="Top")
        mid = upsert_company_by_identifier(SYSTEM, _ext(), name="Mid", parent_company_id=top["id"])
        leaf_a = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Leaf A", parent_company_id=mid["id"]
        )
        leaf_b = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Leaf B", parent_company_id=mid["id"]
        )
        assert [c["id"] for c in list_company_children(mid["id"])] == [leaf_a["id"], leaf_b["id"]]
        assert [c["id"] for c in get_company_parent_chain(leaf_a["id"])] == [mid["id"], top["id"]]
        assert get_company_parent_chain(top["id"]) == []

        delete_company(leaf_b["id"])
        assert [c["id"] for c in list_company_children(mid["id"])] == [leaf_a["id"]]

    def test_deleting_a_parent_keeps_the_tree_consistent(self, mock_get_connection):
        """A soft-deleted parent leaves nothing pointing at it, so the child's
        ``parentCompanyId``, the view's ``parent`` and the children lists agree."""
        from robothor.crm.dal import (
            delete_company,
            get_company,
            get_company_view,
            list_company_children,
            upsert_company_by_identifier,
        )

        top = upsert_company_by_identifier(SYSTEM, _ext(), name="Top")["id"]
        mid = upsert_company_by_identifier(SYSTEM, _ext(), name="Mid", parent_company_id=top)["id"]
        leaf = upsert_company_by_identifier(SYSTEM, _ext(), name="Leaf", parent_company_id=mid)[
            "id"
        ]

        assert delete_company(mid) is True

        assert get_company(leaf)["parentCompanyId"] is None
        view = get_company_view(leaf)
        assert view["company"]["parentCompanyId"] is None
        assert view["parent"] is None
        assert view["parentChain"] == []
        assert list_company_children(top) == []

    def test_set_company_parent_refuses_a_cycle_and_can_clear(self, mock_get_connection):
        from robothor.crm.dal import get_company, set_company_parent, upsert_company_by_identifier

        top = upsert_company_by_identifier(SYSTEM, _ext(), name="Top")
        leaf = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Leaf", parent_company_id=top["id"]
        )
        with pytest.raises(ValueError):
            set_company_parent(top["id"], leaf["id"])
        assert set_company_parent(leaf["id"], None) is True
        assert get_company(leaf["id"])["parentCompanyId"] is None


# ── upsert_person_by_identifier ──────────────────────────────────────────────


class TestUpsertPersonByIdentifier:
    def test_creates_maps_and_is_idempotent(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import (
            get_person,
            get_person_by_identifier,
            upsert_person_by_identifier,
        )

        ext = _ext("user")
        first = upsert_person_by_identifier(
            SYSTEM, ext, first_name="Alice", last_name="Example", email="Alice@Example.com"
        )
        assert first["created"] is True
        person = get_person(first["id"])
        assert person["name"]["firstName"] == "Alice"
        assert get_person_by_identifier(SYSTEM, ext)["id"] == first["id"]
        db_cursor.execute(
            "SELECT person_id FROM contact_identifiers WHERE tenant_id = %s AND channel = %s "
            "AND identifier = %s",
            (DEFAULT_TENANT, SYSTEM, ext),
        )
        assert str(db_cursor.fetchone()["person_id"]) == first["id"]

        again = upsert_person_by_identifier(
            SYSTEM, ext, first_name="Alice", last_name="Example", email="alice@example.com"
        )
        assert again == {**first, "created": False, "updated": False}

    def test_a_changed_name_updates_the_same_person(self, mock_get_connection):
        from robothor.crm.dal import get_person, upsert_person_by_identifier

        ext = _ext("user")
        first = upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", last_name="Old")
        second = upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", last_name="New")
        assert second["id"] == first["id"]
        assert second["updated"] is True
        assert get_person(first["id"])["name"]["lastName"] == "New"

    def test_never_matches_by_name_or_email(self, mock_get_connection):
        from robothor.crm.dal import create_person, upsert_person_by_identifier

        existing = create_person("Bob", "Example", email="bob@example.com")
        made = upsert_person_by_identifier(
            SYSTEM, _ext("user"), first_name="Bob", last_name="Example", email="bob@example.com"
        )
        assert made["id"] != existing

    def test_claims_an_identifier_row_with_no_person(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import upsert_person_by_identifier

        ext = _ext("user")
        db_cursor.execute(
            "INSERT INTO contact_identifiers (tenant_id, channel, identifier) VALUES (%s, %s, %s)",
            (DEFAULT_TENANT, SYSTEM, ext),
        )
        made = upsert_person_by_identifier(SYSTEM, ext, first_name="Carol")
        assert made["created"] is True
        db_cursor.execute(
            "SELECT person_id FROM contact_identifiers WHERE tenant_id = %s AND channel = %s "
            "AND identifier = %s",
            (DEFAULT_TENANT, SYSTEM, ext),
        )
        assert str(db_cursor.fetchone()["person_id"]) == made["id"]

    def test_a_soft_deleted_person_is_reported_not_resurrected(self, mock_get_connection):
        from robothor.crm.dal import delete_person, get_person, upsert_person_by_identifier

        ext = _ext("user")
        first = upsert_person_by_identifier(SYSTEM, ext, first_name="Dana")
        delete_person(first["id"])
        again = upsert_person_by_identifier(SYSTEM, ext, first_name="Dana")
        assert again["deleted"] is True and again["id"] == first["id"]
        assert get_person(first["id"]) is None
        restored = upsert_person_by_identifier(SYSTEM, ext, first_name="Dana", restore=True)
        assert restored["deleted"] is False
        assert get_person(first["id"]) is not None

    def test_rejects_an_invalid_name(self, mock_get_connection):
        from robothor.crm.dal import upsert_person_by_identifier

        with pytest.raises(ValueError):
            upsert_person_by_identifier(SYSTEM, _ext("user"), first_name="x")


# ── memory link ──────────────────────────────────────────────────────────────


@pytest.fixture
def memory_links(monkeypatch):
    """Every memory-link call the DAL makes, as (tenant, kind, record id)."""
    from robothor.crm import hooks

    seen: list[tuple[str, str, str]] = []
    monkeypatch.setattr(hooks, "sync_crm_record", lambda *a: seen.append(a))
    return seen


class TestUpsertsKeepTheMemoryLink:
    """Like create_* and update_*, an upsert that writes a row links its memory node."""

    def test_a_company_is_linked_when_created_and_when_changed(
        self, memory_links, mock_get_connection
    ):
        from robothor.crm.dal import upsert_company_by_identifier

        ext = _ext()
        made = upsert_company_by_identifier(SYSTEM, ext, name="Linked Co")
        assert memory_links == [(DEFAULT_TENANT, "company", made["id"])]

        upsert_company_by_identifier(SYSTEM, ext, name="Linked Co")
        assert len(memory_links) == 1, "an unchanged upsert writes nothing"

        upsert_company_by_identifier(SYSTEM, ext, name="Linked Co Renamed")
        assert memory_links[-1] == (DEFAULT_TENANT, "company", made["id"])
        assert len(memory_links) == 2

    def test_a_person_is_linked_when_created_and_when_changed(
        self, memory_links, mock_get_connection
    ):
        from robothor.crm.dal import upsert_person_by_identifier

        ext = _ext("user")
        made = upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", last_name="Old")
        assert memory_links == [(DEFAULT_TENANT, "person", made["id"])]

        upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", last_name="Old")
        assert len(memory_links) == 1, "an unchanged upsert writes nothing"

        upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", last_name="New")
        assert memory_links[-1] == (DEFAULT_TENANT, "person", made["id"])
        assert len(memory_links) == 2

    def test_a_failing_link_never_fails_the_upsert(self, monkeypatch, mock_get_connection):
        from robothor.crm import hooks
        from robothor.crm.dal import get_company, upsert_company_by_identifier

        def _down(*_a: Any) -> None:
            raise RuntimeError("memory store down")

        monkeypatch.setattr(hooks, "sync_crm_record", _down)
        made = upsert_company_by_identifier(SYSTEM, _ext(), name="Still Made")
        assert made["created"] is True
        assert get_company(made["id"]) is not None


# ── affiliations ─────────────────────────────────────────────────────────────


@pytest.fixture
def org(mock_get_connection):
    from robothor.crm.dal import upsert_company_by_identifier, upsert_person_by_identifier

    parent = upsert_company_by_identifier(SYSTEM, _ext(), name="Parent Group")["id"]
    company = upsert_company_by_identifier(
        SYSTEM, _ext(), name="Child Office", parent_company_id=parent
    )["id"]
    alice = upsert_person_by_identifier(SYSTEM, _ext("user"), first_name="Alice")["id"]
    bob = upsert_person_by_identifier(SYSTEM, _ext("user"), first_name="Bob")["id"]
    return {"parent": parent, "company": company, "alice": alice, "bob": bob}


class TestAffiliations:
    def test_set_is_idempotent_and_updates_attributes(self, db_cursor, org):
        from robothor.crm.dal import list_affiliations, set_affiliation

        first = set_affiliation(org["alice"], org["company"], "Owner", attributes={"a": 1})
        assert first["created"] is True and first["changed"] is True
        assert first["role"] == "owner"
        assert first["isActive"] is True and first["until"] is None

        again = set_affiliation(org["alice"], org["company"], "owner", attributes={"a": 1})
        assert again["id"] == first["id"]
        assert again["created"] is False and again["changed"] is False
        assert again["updatedAt"] == first["updatedAt"]

        changed = set_affiliation(org["alice"], org["company"], "owner", attributes={"a": 2})
        assert changed["changed"] is True and changed["attributes"] == {"a": 2}

        kept = set_affiliation(org["alice"], org["company"], "owner")
        assert kept["changed"] is False and kept["attributes"] == {"a": 2}
        assert len(list_affiliations(person_id=org["alice"])) == 1

    def test_close_keeps_the_row(self, db_cursor, org):
        from robothor.crm.dal import close_affiliation, list_affiliations, set_affiliation

        made = set_affiliation(org["alice"], org["company"], "manager")
        closed = close_affiliation(org["alice"], org["company"], "manager")
        assert closed["id"] == made["id"]
        assert closed["isActive"] is False and closed["until"] is not None
        assert list_affiliations(person_id=org["alice"]) == []
        assert [a["id"] for a in list_affiliations(person_id=org["alice"], active_only=False)] == [
            made["id"]
        ]
        assert (
            close_affiliation(org["alice"], org["company"], "manager")["until"] == closed["until"]
        )
        assert close_affiliation(org["bob"], org["company"], "manager") is None

        reopened = set_affiliation(org["alice"], org["company"], "manager")
        assert reopened["isActive"] is True and reopened["until"] is None

    def test_list_filters_and_names(self, org):
        from robothor.crm.dal import list_affiliations, set_affiliation

        set_affiliation(org["alice"], org["company"], "owner")
        set_affiliation(org["bob"], org["company"], "provider")
        set_affiliation(org["bob"], org["parent"], "admin")

        at_company = list_affiliations(company_id=org["company"])
        assert {(a["personId"], a["role"]) for a in at_company} == {
            (org["alice"], "owner"),
            (org["bob"], "provider"),
        }
        assert at_company[0]["companyName"] == "Child Office"
        assert all(a["personName"] for a in at_company)
        assert [
            a["role"] for a in list_affiliations(company_id=org["company"], role="provider")
        ] == ["provider"]
        assert {a["companyId"] for a in list_affiliations(person_id=org["bob"])} == {
            org["company"],
            org["parent"],
        }

    def test_refuses_unknown_or_foreign_rows(self, other_tenant, org):
        from robothor.crm.dal import (
            list_affiliations,
            set_affiliation,
            upsert_company_by_identifier,
        )

        foreign = upsert_company_by_identifier(SYSTEM, _ext(), name="B Co", tenant_id=other_tenant)
        with pytest.raises(ValueError):
            set_affiliation(org["alice"], foreign["id"], "owner")
        with pytest.raises(ValueError):
            set_affiliation(org["alice"], foreign["id"], "owner", tenant_id=other_tenant)
        with pytest.raises(ValueError):
            set_affiliation(org["alice"], org["company"], "  ")
        set_affiliation(org["alice"], org["company"], "owner")
        assert list_affiliations(person_id=org["alice"], tenant_id=other_tenant) == []

    def test_contact_360_carries_affiliations_with_the_parent_chain(self, org):
        from robothor.crm.dal import get_contact_360, set_affiliation

        set_affiliation(org["alice"], org["company"], "owner")
        view = get_contact_360(org["alice"])
        assert "person" in view and "timeline" in view  # existing shape kept
        (aff,) = view["affiliations"]
        assert aff["companyId"] == org["company"]
        assert [c["id"] for c in aff["parentChain"]] == [org["parent"]]

    def test_company_view(self, org):
        from robothor.crm.dal import get_company_view, set_affiliation

        set_affiliation(org["alice"], org["parent"], "owner")
        set_affiliation(org["bob"], org["company"], "provider")
        view = get_company_view(org["parent"])
        assert view["company"]["id"] == org["parent"]
        assert view["parent"] is None
        assert [c["id"] for c in view["children"]] == [org["company"]]
        assert [(a["personId"], a["role"]) for a in view["affiliations"]] == [
            (org["alice"], "owner")
        ]
        assert len(view["identifiers"]) == 1
        child_view = get_company_view(org["company"])
        assert child_view["parent"]["id"] == org["parent"]
        assert get_company_view(str(uuid.uuid4())) is None


# ── merges carry the new rows ────────────────────────────────────────────────


class TestMerges:
    def test_merge_people_moves_and_dedupes_affiliations(self, db_cursor, org):
        from robothor.crm.dal import list_affiliations, merge_people, set_affiliation

        set_affiliation(org["alice"], org["company"], "owner", attributes={"keep": "alice"})
        set_affiliation(org["bob"], org["company"], "owner", attributes={"from": "bob"})
        set_affiliation(org["bob"], org["parent"], "admin")
        set_affiliation(org["alice"], org["parent"], "manager", is_active=False)
        set_affiliation(org["bob"], org["parent"], "manager")

        assert merge_people(org["alice"], org["bob"]) is not None

        rows = {
            (a["companyId"], a["role"]): a
            for a in list_affiliations(person_id=org["alice"], active_only=False)
        }
        assert set(rows) == {
            (org["company"], "owner"),
            (org["parent"], "admin"),
            (org["parent"], "manager"),
        }
        assert rows[(org["company"], "owner")]["attributes"] == {"keep": "alice", "from": "bob"}
        assert rows[(org["parent"], "manager")]["isActive"] is True
        assert (
            _count(
                db_cursor,
                "SELECT count(*) FROM crm_affiliations WHERE person_id = %s",
                (org["bob"],),
            )
            == 0
        )

    def test_merge_companies_moves_identifiers_affiliations_and_children(self, db_cursor, org):
        from robothor.crm.dal import (
            get_company,
            get_company_by_identifier,
            list_affiliations,
            list_company_children,
            merge_companies,
            set_affiliation,
            upsert_company_by_identifier,
        )

        loser_ext = _ext()
        loser = upsert_company_by_identifier(SYSTEM, loser_ext, name="Duplicate Office")["id"]
        grandchild = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Satellite", parent_company_id=loser
        )["id"]
        set_affiliation(org["alice"], org["company"], "owner")
        set_affiliation(org["alice"], loser, "owner", attributes={"x": 1})
        set_affiliation(org["bob"], loser, "provider")

        assert merge_companies(org["company"], loser) is not None

        assert get_company_by_identifier(SYSTEM, loser_ext)["id"] == org["company"]
        assert {
            (a["personId"], a["role"]) for a in list_affiliations(company_id=org["company"])
        } == {
            (org["alice"], "owner"),
            (org["bob"], "provider"),
        }
        assert [c["id"] for c in list_company_children(org["company"])] == [grandchild]
        assert get_company(org["company"])["parentCompanyId"] == org["parent"]

    def test_merge_companies_when_keeper_sits_under_loser(self, org):
        from robothor.crm.dal import (
            get_company,
            list_company_children,
            merge_companies,
            upsert_company_by_identifier,
        )

        # parent -> company(keeper candidate) ; merge parent INTO company.
        sibling = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Sibling", parent_company_id=org["parent"]
        )["id"]
        assert merge_companies(org["company"], org["parent"]) is not None
        assert get_company(org["company"])["parentCompanyId"] is None
        assert [c["id"] for c in list_company_children(org["company"])] == [sibling]

    def test_merge_companies_fills_an_empty_parent_without_a_cycle(self, org):
        from robothor.crm.dal import get_company, merge_companies, upsert_company_by_identifier

        # keeper = parent (no parent of its own); loser hangs under keeper's child.
        loser = upsert_company_by_identifier(
            SYSTEM, _ext(), name="Under Child", parent_company_id=org["company"]
        )["id"]
        assert merge_companies(org["parent"], loser) is not None
        assert get_company(org["parent"])["parentCompanyId"] is None


# ── concurrency (real connections, committed rows) ───────────────────────────


@pytest.fixture
def committed_tenant(db_dsn):
    tenant = f"test-tenant-{uuid.uuid4().hex[:8]}"
    conn = psycopg2.connect(db_dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Race')", (tenant,))
    yield tenant
    with conn.cursor() as cur:
        # DAL writes link each person and company to a memory node, and a merge
        # records how the loser's node resolves; both reference the tenant.
        cur.execute("DELETE FROM memory_resolution_decisions WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM memory_entities WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_affiliations WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_company_identifiers WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM contact_identifiers WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_people WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_companies WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_tenants WHERE id = %s", (tenant,))
    conn.close()


def _race(fn, n: int = 8) -> list[Any]:
    barrier = threading.Barrier(n)
    results: list[Any] = [None] * n
    errors: list[BaseException] = []

    def run(i: int) -> None:
        try:
            barrier.wait()
            results[i] = fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    return results


def test_concurrent_upserts_make_one_row(committed_tenant, db_dsn):
    from robothor.crm.dal import (
        set_affiliation,
        upsert_company_by_identifier,
        upsert_person_by_identifier,
    )

    companies = _race(
        lambda: upsert_company_by_identifier(
            SYSTEM, "race-1", name="Race Co", tenant_id=committed_tenant
        )
    )
    people = _race(
        lambda: upsert_person_by_identifier(
            SYSTEM, "race-u1", first_name="Alice", tenant_id=committed_tenant
        )
    )
    assert len({c["id"] for c in companies}) == 1
    assert sum(c["created"] for c in companies) == 1
    assert len({p["id"] for p in people}) == 1
    assert sum(p["created"] for p in people) == 1

    affs = _race(
        lambda: set_affiliation(
            people[0]["id"], companies[0]["id"], "owner", tenant_id=committed_tenant
        )
    )
    assert len({a["id"] for a in affs}) == 1

    conn = psycopg2.connect(db_dsn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM crm_companies WHERE tenant_id = %s", (committed_tenant,))
        assert cur.fetchone() == (1,)
        cur.execute("SELECT count(*) FROM crm_people WHERE tenant_id = %s", (committed_tenant,))
        assert cur.fetchone() == (1,)
    conn.close()


# ── paging: a caller can tell a list was cut ─────────────────────────────────


class TestAffiliationPaging:
    def _many(self, n: int) -> str:
        from robothor.crm.dal import (
            set_affiliation,
            upsert_company_by_identifier,
            upsert_person_by_identifier,
        )

        company = upsert_company_by_identifier(SYSTEM, _ext(), name="Big Office")["id"]
        for i in range(n):
            pid = upsert_person_by_identifier(SYSTEM, _ext("user"), first_name=f"Person{i:03d}")[
                "id"
            ]
            set_affiliation(pid, company, "manager" if i % 2 else "provider")
        return company

    def test_page_reports_the_total_and_whether_more_follow(self, mock_get_connection):
        from robothor.crm.dal import list_affiliations_page

        company = self._many(7)
        first = list_affiliations_page(company_id=company, limit=3)
        assert first["total"] == 7
        assert (first["offset"], first["limit"], first["hasMore"]) == (0, 3, True)
        assert len(first["affiliations"]) == 3
        rest = list_affiliations_page(company_id=company, limit=3, offset=6)
        assert len(rest["affiliations"]) == 1 and rest["hasMore"] is False
        seen = [
            a["id"]
            for off in (0, 3, 6)
            for a in list_affiliations_page(company_id=company, limit=3, offset=off)["affiliations"]
        ]
        assert len(seen) == len(set(seen)) == 7
        assert list_affiliations_page(company_id=company, role="manager")["total"] == 3

    def test_offset_is_additive_on_the_plain_list(self, mock_get_connection):
        from robothor.crm.dal import list_affiliations

        company = self._many(4)
        everything = list_affiliations(company_id=company)
        assert len(everything) == 4
        assert list_affiliations(company_id=company, limit=2, offset=2) == everything[2:]

    def test_company_view_carries_the_total(self, mock_get_connection):
        from robothor.crm.dal import get_company_view

        company = self._many(3)
        view = get_company_view(company)
        assert view["affiliationsTotal"] == 3
        assert len(view["affiliations"]) == 3

    def test_company_view_for_one_person_finds_that_persons_rows(self, mock_get_connection):
        """Narrowed to one person, the view lists and counts only that person's
        rows, however many other people the company has."""
        from robothor.crm.dal import get_company_view, set_affiliation, upsert_person_by_identifier

        company = self._many(4)
        zoe = upsert_person_by_identifier(SYSTEM, _ext("user"), first_name="Zz Last")["id"]
        set_affiliation(zoe, company, "owner")

        view = get_company_view(company, person_id=zoe)
        assert [a["personId"] for a in view["affiliations"]] == [zoe]
        assert view["affiliationsTotal"] == 1
        assert get_company_view(company)["affiliationsTotal"] == 5


# ── lock order: hierarchy writes take the tenant lock before any row lock ────


def _hierarchy_lock_key(tenant: str) -> str:
    return f"crm_company_hierarchy:{tenant}"


def _while_the_hierarchy_lock_is_held(db_dsn, tenant: str, write) -> list[str]:
    """Run ``write`` while another session holds the tenant's hierarchy lock.

    Returns the ids of companies the blocked write had already row-locked:
    a write that takes the tenant lock first holds none while it waits, so it
    cannot deadlock against a writer that holds a row and waits for the lock.
    """
    import time

    holder = psycopg2.connect(db_dsn)
    holder.autocommit = True
    probe = psycopg2.connect(db_dsn)
    probe.autocommit = True
    with holder.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_lock(hashtextextended(%s, 0))", (_hierarchy_lock_key(tenant),)
        )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            write()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    locked: list[str] = []
    try:
        with probe.cursor() as cur:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cur.execute(
                    "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                    "WHERE l.locktype = 'advisory' AND NOT l.granted "
                    "AND d.datname = current_database()"
                )
                if cur.fetchone()[0]:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the write never waited for the hierarchy lock")
            cur.execute("SELECT id FROM crm_companies WHERE tenant_id = %s", (tenant,))
            for (company_id,) in cur.fetchall():
                try:
                    cur.execute(
                        "SELECT 1 FROM crm_companies WHERE id = %s FOR UPDATE NOWAIT", (company_id,)
                    )
                except psycopg2.errors.LockNotAvailable:
                    locked.append(str(company_id))
    finally:
        with holder.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
                (_hierarchy_lock_key(tenant),),
            )
        worker.join(timeout=30)
        holder.close()
        probe.close()
    assert not errors, errors
    return locked


def _tree(tenant: str) -> dict[str, str]:
    from robothor.crm.dal import upsert_company_by_identifier

    def make(name: str, parent: str | None = None) -> str:
        return upsert_company_by_identifier(
            SYSTEM, _ext(), name=name, parent_company_id=parent, tenant_id=tenant
        )["id"]

    top = make("Top")
    keeper = make("Keeper", top)
    loser = make("Loser", top)
    return {
        "top": top,
        "keeper": keeper,
        "loser": loser,
        "child_a": make("Child A", loser),
        "child_b": make("Child B", loser),
    }


def test_merge_companies_takes_the_hierarchy_lock_before_any_row(committed_tenant, db_dsn):
    from robothor.crm.dal import get_company, merge_companies

    tree = _tree(committed_tenant)
    locked = _while_the_hierarchy_lock_is_held(
        db_dsn,
        committed_tenant,
        lambda: merge_companies(tree["keeper"], tree["loser"], tenant_id=committed_tenant),
    )
    assert locked == []
    for child in ("child_a", "child_b"):
        assert get_company(tree[child], committed_tenant)["parentCompanyId"] == tree["keeper"]


def test_set_company_parent_takes_the_hierarchy_lock_before_the_row(committed_tenant, db_dsn):
    from robothor.crm.dal import get_company, set_company_parent

    tree = _tree(committed_tenant)
    locked = _while_the_hierarchy_lock_is_held(
        db_dsn,
        committed_tenant,
        lambda: set_company_parent(tree["child_a"], tree["keeper"], tenant_id=committed_tenant),
    )
    assert locked == []
    assert get_company(tree["child_a"], committed_tenant)["parentCompanyId"] == tree["keeper"]


def test_upsert_with_a_new_parent_takes_the_hierarchy_lock_first(committed_tenant, db_dsn):
    from robothor.crm.dal import get_company, upsert_company_by_identifier

    tree = _tree(committed_tenant)
    upsert_company_by_identifier(
        SYSTEM, "lock-ext", name="Moved", parent_company_id=tree["top"], tenant_id=committed_tenant
    )
    locked = _while_the_hierarchy_lock_is_held(
        db_dsn,
        committed_tenant,
        lambda: upsert_company_by_identifier(
            SYSTEM,
            "lock-ext",
            name="Moved",
            parent_company_id=tree["keeper"],
            tenant_id=committed_tenant,
        ),
    )
    assert locked == []
    moved = upsert_company_by_identifier(
        SYSTEM, "lock-ext", name="Moved", tenant_id=committed_tenant
    )["id"]
    assert get_company(moved, committed_tenant)["parentCompanyId"] == tree["keeper"]


def test_delete_company_takes_the_hierarchy_lock_before_any_row(committed_tenant, db_dsn):
    from robothor.crm.dal import delete_company, get_company

    tree = _tree(committed_tenant)
    locked = _while_the_hierarchy_lock_is_held(
        db_dsn,
        committed_tenant,
        lambda: delete_company(tree["loser"], committed_tenant),
    )
    assert locked == []
    assert get_company(tree["child_a"], committed_tenant)["parentCompanyId"] is None


# ── writes that race a merge or a delete ─────────────────────────────────────


def _run_while_blocked(db_dsn, hold, write, during=None) -> tuple[Any, BaseException | None]:
    """Run ``write`` while another transaction holds what ``hold`` locks.

    Waits until ``write`` is blocked on a lock, runs ``during`` in the holding
    transaction, commits it, and returns ``write``'s result or its error.
    """
    import time

    holder = psycopg2.connect(db_dsn)
    probe = psycopg2.connect(db_dsn)
    probe.autocommit = True
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["result"] = write()
        except BaseException as exc:  # noqa: BLE001 - returned to the test
            box["error"] = exc

    try:
        with holder.cursor() as cur:
            hold(cur)
            cur.execute("SELECT pg_backend_pid()")
            holder_pid = cur.fetchone()[0]
        worker = threading.Thread(target=run)
        worker.start()
        with probe.cursor() as cur:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cur.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock' AND pid <> %s",
                    (holder_pid,),
                )
                if cur.fetchone()[0]:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the write never waited for the held lock")
        with holder.cursor() as cur:
            if during is not None:
                during(cur)
        holder.commit()
        worker.join(timeout=30)
    finally:
        holder.close()
        probe.close()
    return box.get("result"), box.get("error")


def test_an_upsert_checks_its_parent_after_taking_the_hierarchy_lock(committed_tenant, db_dsn):
    from robothor.crm.dal import upsert_company_by_identifier

    tree = _tree(committed_tenant)
    key = _hierarchy_lock_key(committed_tenant)

    def hold(cur):
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))

    def delete_the_parent(cur):
        cur.execute("UPDATE crm_companies SET deleted_at = now() WHERE id = %s", (tree["keeper"],))

    _, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: upsert_company_by_identifier(
            SYSTEM,
            _ext(),
            name="Late Child",
            parent_company_id=tree["keeper"],
            tenant_id=committed_tenant,
        ),
        delete_the_parent,
    )
    assert isinstance(error, ValueError)


def test_an_affiliation_to_a_company_being_merged_away_is_refused(committed_tenant, db_dsn):
    from robothor.crm.dal import set_affiliation, upsert_person_by_identifier

    tree = _tree(committed_tenant)
    alice = upsert_person_by_identifier(
        SYSTEM, _ext("user"), first_name="Alice", tenant_id=committed_tenant
    )["id"]

    def hold(cur):  # a merge in progress holds the loser
        cur.execute("SELECT 1 FROM crm_companies WHERE id = %s FOR UPDATE", (tree["loser"],))

    def finish_the_merge(cur):
        cur.execute("UPDATE crm_companies SET deleted_at = now() WHERE id = %s", (tree["loser"],))

    _, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: set_affiliation(alice, tree["loser"], "owner", tenant_id=committed_tenant),
        finish_the_merge,
    )
    assert isinstance(error, ValueError)


def test_a_merge_waits_for_an_affiliation_write_and_carries_it(committed_tenant, db_dsn):
    from robothor.crm.dal import list_affiliations, merge_companies, upsert_person_by_identifier

    tree = _tree(committed_tenant)
    alice = upsert_person_by_identifier(
        SYSTEM, _ext("user"), first_name="Alice", tenant_id=committed_tenant
    )["id"]

    def hold(cur):  # an affiliation write in progress on the loser
        cur.execute("SELECT 1 FROM crm_companies WHERE id = %s FOR SHARE", (tree["loser"],))
        cur.execute(
            "INSERT INTO crm_affiliations (tenant_id, person_id, company_id, role) "
            "VALUES (%s, %s, %s, 'owner')",
            (committed_tenant, alice, tree["loser"]),
        )

    result, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: merge_companies(tree["keeper"], tree["loser"], tenant_id=committed_tenant),
    )
    assert error is None and result is not None
    rows = list_affiliations(person_id=alice, tenant_id=committed_tenant)
    assert [(a["companyId"], a["role"]) for a in rows] == [(tree["keeper"], "owner")]


def test_a_company_upsert_follows_its_outside_id_through_a_merge(committed_tenant, db_dsn):
    from robothor.crm.dal import upsert_company_by_identifier

    loser_ext, keeper_ext = _ext(), _ext()
    loser = upsert_company_by_identifier(
        SYSTEM, loser_ext, name="Loser", tenant_id=committed_tenant
    )["id"]
    keeper = upsert_company_by_identifier(
        SYSTEM, keeper_ext, name="Keeper", tenant_id=committed_tenant
    )["id"]

    def hold(cur):  # a merge in progress holds the loser
        cur.execute("SELECT 1 FROM crm_companies WHERE id = %s FOR UPDATE", (loser,))

    def finish_the_merge(cur):
        cur.execute(
            "UPDATE crm_company_identifiers SET company_id = %s WHERE company_id = %s",
            (keeper, loser),
        )
        cur.execute("UPDATE crm_companies SET deleted_at = now() WHERE id = %s", (loser,))

    result, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: upsert_company_by_identifier(
            SYSTEM, loser_ext, name="Renamed", tenant_id=committed_tenant
        ),
        finish_the_merge,
    )
    assert error is None
    assert result["id"] == keeper and result["deleted"] is False


def test_a_person_upsert_follows_its_outside_id_through_a_merge(committed_tenant, db_dsn):
    from robothor.crm.dal import upsert_person_by_identifier

    loser_ext = _ext("user")
    loser = upsert_person_by_identifier(
        SYSTEM, loser_ext, first_name="Alice", tenant_id=committed_tenant
    )["id"]
    keeper = upsert_person_by_identifier(
        SYSTEM, _ext("user"), first_name="Alice", tenant_id=committed_tenant
    )["id"]

    def hold(cur):  # a merge in progress holds the loser
        cur.execute("SELECT 1 FROM crm_people WHERE id = %s FOR UPDATE", (loser,))

    def finish_the_merge(cur):
        cur.execute(
            "UPDATE contact_identifiers SET person_id = %s WHERE person_id = %s", (keeper, loser)
        )
        cur.execute("UPDATE crm_people SET deleted_at = now() WHERE id = %s", (loser,))

    result, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: upsert_person_by_identifier(
            SYSTEM, loser_ext, first_name="Alice", tenant_id=committed_tenant
        ),
        finish_the_merge,
    )
    assert error is None
    assert result["id"] == keeper and result["deleted"] is False


# ── merges, audit, input ─────────────────────────────────────────────────────


class TestReviewFollowUps:
    def test_a_person_cannot_be_merged_into_itself(self, org):
        from robothor.crm.dal import list_affiliations, merge_people, set_affiliation

        set_affiliation(org["alice"], org["company"], "owner")
        assert merge_people(org["alice"], org["alice"]) is None
        assert len(list_affiliations(person_id=org["alice"])) == 1

    def test_a_company_cannot_be_merged_into_itself(self, org):
        from robothor.crm.dal import get_company, list_affiliations, merge_companies
        from robothor.crm.dal import set_affiliation as set_aff

        set_aff(org["alice"], org["company"], "owner")
        assert merge_companies(org["company"], org["company"]) is None
        assert len(list_affiliations(company_id=org["company"])) == 1
        assert get_company(org["company"]) is not None

    def test_sync_writes_are_audited_under_their_tenant(self, org):
        from unittest.mock import patch

        from robothor.crm.dal import (
            close_affiliation,
            set_affiliation,
            set_company_parent,
            upsert_company_by_identifier,
            upsert_person_by_identifier,
        )

        with patch("robothor.audit.logger.log_event") as log_event:
            upsert_company_by_identifier(SYSTEM, _ext(), name="Audited", tenant_id=DEFAULT_TENANT)
            upsert_person_by_identifier(
                SYSTEM, _ext("user"), first_name="Bob", tenant_id=DEFAULT_TENANT
            )
            set_company_parent(org["company"], None, tenant_id=DEFAULT_TENANT)
            set_affiliation(org["alice"], org["company"], "owner", tenant_id=DEFAULT_TENANT)
            close_affiliation(org["alice"], org["company"], "owner", tenant_id=DEFAULT_TENANT)
        assert log_event.call_count == 5
        assert all(c.kwargs.get("tenant_id") == DEFAULT_TENANT for c in log_event.call_args_list)

    @pytest.mark.parametrize("bad", ["not-an-email", "  no-at-sign  "])
    def test_a_malformed_email_is_refused_not_dropped(self, mock_get_connection, bad):
        from robothor.crm.dal import upsert_person_by_identifier

        ext = _ext("user")
        with pytest.raises(ValueError):
            upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", email=bad)
        upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", email="alice@example.com")
        with pytest.raises(ValueError):
            upsert_person_by_identifier(SYSTEM, ext, first_name="Alice", email=bad)


# ── a company merge against concurrent person and affiliation writes ─────────


def test_a_merge_lets_a_person_move_to_the_keeper_meanwhile(committed_tenant, db_dsn):
    """A person update that switches its primary company to the keeper needs a
    key-share lock on the keeper for the foreign key. The merge must not hold a
    lock that refuses it, or the two deadlock: the merge waits for the person,
    the person update for the keeper."""
    from robothor.crm.dal import get_person, merge_companies, upsert_person_by_identifier

    tree = _tree(committed_tenant)
    alice = upsert_person_by_identifier(
        SYSTEM,
        _ext("user"),
        first_name="Alice",
        fields={"company_id": tree["loser"]},
        tenant_id=committed_tenant,
    )["id"]

    def hold(cur):  # a person update in progress
        cur.execute("SELECT 1 FROM crm_people WHERE id = %s FOR UPDATE", (alice,))

    def move_to_the_keeper(cur):
        cur.execute(
            "SET LOCAL lock_timeout = '3s'; UPDATE crm_people SET company_id = %s WHERE id = %s",
            (tree["keeper"], alice),
        )

    result, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: merge_companies(tree["keeper"], tree["loser"], tenant_id=committed_tenant),
        move_to_the_keeper,
    )
    assert error is None and result is not None
    assert get_person(alice, committed_tenant)["company"]["id"] == tree["keeper"]


def test_a_merge_locks_the_children_before_it_moves_people(committed_tenant, db_dsn):
    """An affiliation write locks its company, then its person. A company merge
    re-parents the loser's children and moves the loser's people; it must lock
    the children first, or it can hold a person the writer needs while waiting
    for a child the writer holds."""
    from robothor.crm.dal import get_company, merge_companies, upsert_person_by_identifier

    tree = _tree(committed_tenant)
    alice = upsert_person_by_identifier(
        SYSTEM,
        _ext("user"),
        first_name="Alice",
        fields={"company_id": tree["loser"]},
        tenant_id=committed_tenant,
    )["id"]

    def hold(cur):  # set_affiliation in progress at a child: company first
        cur.execute("SELECT 1 FROM crm_companies WHERE id = %s FOR SHARE", (tree["child_a"],))

    def then_the_person(cur):
        cur.execute(
            "SET LOCAL lock_timeout = '3s'; SELECT 1 FROM crm_people WHERE id = %s FOR SHARE",
            (alice,),
        )
        cur.execute(
            "INSERT INTO crm_affiliations (tenant_id, person_id, company_id, role) "
            "VALUES (%s, %s, %s, 'owner')",
            (committed_tenant, alice, tree["child_a"]),
        )

    result, error = _run_while_blocked(
        db_dsn,
        hold,
        lambda: merge_companies(tree["keeper"], tree["loser"], tenant_id=committed_tenant),
        then_the_person,
    )
    assert error is None and result is not None
    assert get_company(tree["child_a"], committed_tenant)["parentCompanyId"] == tree["keeper"]
