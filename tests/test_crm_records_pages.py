"""Paged people and company lists, history and edits behind the Records screen.

Everything is decided in SQL: a tenant can hold thousands of people, so the
search, the filters, the order and the total all come from the database and
never from the page that happens to be loaded. Runs against the real test
database; each test rolls back.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.integration

OTHER = "test-tenant-records-b"


@pytest.fixture
def seed(db_cursor, mock_get_connection):
    """Rows under a tenant of their own, so totals are exact."""
    tenant = f"test-tenant-records-{uuid.uuid4().hex[:8]}"
    for tid in (tenant, OTHER):
        db_cursor.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Records') "
            "ON CONFLICT DO NOTHING",
            (tid,),
        )

    class Seed:
        tenant_id = tenant

        def person(self, first, last="", *, tenant_id=tenant, updated=0, **cols):
            pid = str(uuid.uuid4())
            row = {
                "id": pid,
                "first_name": first,
                "last_name": last,
                "tenant_id": tenant_id,
                "updated_at": datetime.now(UTC) - timedelta(minutes=updated),
                **cols,
            }
            names = ", ".join(row)
            marks = ", ".join(["%s"] * len(row))
            db_cursor.execute(
                f"INSERT INTO crm_people ({names}) VALUES ({marks})", list(row.values())
            )
            return pid

        def company(self, name, *, tenant_id=tenant, **cols):
            cid = str(uuid.uuid4())
            row = {"id": cid, "name": name, "tenant_id": tenant_id, **cols}
            names = ", ".join(row)
            marks = ", ".join(["%s"] * len(row))
            db_cursor.execute(
                f"INSERT INTO crm_companies ({names}) VALUES ({marks})", list(row.values())
            )
            return cid

        def link(self, person, company, role="member", active=True):
            db_cursor.execute(
                "INSERT INTO crm_affiliations (tenant_id, person_id, company_id, role, is_active) "
                "VALUES (%s, %s, %s, %s, %s)",
                (tenant, person, company, role, active),
            )

        def activity(
            self, person, kind="email", days_ago=0, tenant_id=tenant, title="t", source="message"
        ):
            db_cursor.execute(
                "INSERT INTO timeline_activity (tenant_id, person_id, occurred_at, activity_type, "
                "source_table, source_id, title) VALUES (%s, %s, now() - make_interval(days => %s), "
                "%s, %s, %s, %s)",
                (tenant_id, person, days_ago, kind, source, uuid.uuid4().hex, title),
            )

    return Seed()


def _names(page):
    return [p["name"]["firstName"] for p in page["people"]]


class TestPeoplePage:
    def test_total_counts_every_match_and_pages_do_not_overlap(self, seed):
        from robothor.crm.records import list_people_page

        for i in range(5):
            seed.person(f"P{i}", "Example", updated=i)
        first = list_people_page(limit=2, tenant_id=seed.tenant_id)
        second = list_people_page(limit=2, offset=2, tenant_id=seed.tenant_id)
        last = list_people_page(limit=2, offset=4, tenant_id=seed.tenant_id)
        assert (first["total"], first["hasMore"]) == (5, True)
        assert (last["total"], last["hasMore"]) == (5, False)
        assert _names(first) + _names(second) + _names(last) == ["P0", "P1", "P2", "P3", "P4"]

    def test_search_reads_full_name_email_phone_and_company(self, seed):
        from robothor.crm.records import list_people_page

        acme = seed.company("Acme Clinic")
        alice = seed.person("Alice", "Moreno", email="alice@example.com", phone="+15551230000")
        seed.person("Bob", "Moreno")
        seed.link(alice, acme, "owner")
        for text in ("alice moreno", "ALICE@example", "1230000", "acme"):
            page = list_people_page(text, tenant_id=seed.tenant_id)
            assert _names(page) == ["Alice"], text
            assert page["total"] == 1

    def test_search_wildcards_are_text(self, seed):
        from robothor.crm.records import list_people_page

        seed.person("Alice")
        assert list_people_page("%", tenant_id=seed.tenant_id)["total"] == 0
        assert list_people_page("_", tenant_id=seed.tenant_id)["total"] == 0

    def test_role_and_company_must_be_the_same_link(self, seed):
        from robothor.crm.records import list_people_page

        a, b = seed.company("A"), seed.company("B")
        alice, bob = seed.person("Alice"), seed.person("Bob")
        seed.link(alice, a, "owner")
        seed.link(alice, b, "member")
        seed.link(bob, b, "owner")
        assert _names(list_people_page(role="Owner", company_id=b, tenant_id=seed.tenant_id)) == [
            "Bob"
        ]
        assert list_people_page(company_id=b, tenant_id=seed.tenant_id)["total"] == 2

    def test_the_company_column_counts_as_a_link(self, seed):
        from robothor.crm.records import list_people_page

        a = seed.company("A")
        seed.person("Alice", company_id=a)
        seed.person("Bob")
        assert _names(list_people_page(company_id=a, tenant_id=seed.tenant_id)) == ["Alice"]
        assert _names(list_people_page(unaffiliated=True, tenant_id=seed.tenant_id)) == ["Bob"]

    def test_an_ended_link_is_not_an_affiliation(self, seed):
        from robothor.crm.records import list_people_page

        a = seed.company("A")
        alice = seed.person("Alice")
        seed.link(alice, a, "owner", active=False)
        page = list_people_page(unaffiliated=True, tenant_id=seed.tenant_id)
        assert _names(page) == ["Alice"]
        assert page["people"][0]["affiliations"] == []

    def test_recent_activity_filter_and_order(self, seed):
        from robothor.crm.records import list_people_page

        old, new, none = seed.person("Old"), seed.person("New"), seed.person("None")
        seed.activity(old, days_ago=60)
        seed.activity(new, days_ago=1)
        seed.activity(none, "agent_run")
        recent = list_people_page(active_within_days=30, tenant_id=seed.tenant_id)
        assert _names(recent) == ["New"]
        assert recent["people"][0]["lastActivityAt"]
        ordered = list_people_page(sort="lastActivity", tenant_id=seed.tenant_id)
        assert _names(ordered) == ["New", "Old", "None"]

    def test_a_meeting_still_to_come_is_not_recent_activity(self, seed):
        from robothor.crm.records import list_people_page

        booked, met = seed.person("Booked"), seed.person("Met")
        seed.activity(booked, "calendar_event", days_ago=-21)
        seed.activity(met, "calendar_event", days_ago=1)
        seed.activity(met, "calendar_event", days_ago=-5)
        kw = {"tenant_id": seed.tenant_id}
        assert _names(list_people_page(active_within_days=7, **kw)) == ["Met"]
        page = list_people_page(sort="lastActivity", **kw)
        assert _names(page) == ["Met", "Booked"]
        assert page["people"][1]["lastActivityAt"] is None
        assert datetime.fromisoformat(page["people"][0]["lastActivityAt"]) < datetime.now(UTC)

    def test_sort_by_company_uses_the_company_the_list_shows(self, seed):
        from robothor.crm.records import list_people_page

        alpha, beta, gamma = (seed.company(n) for n in ("alpha", "Beta", "Gamma"))
        by_link = seed.person("Link", updated=1)
        seed.link(by_link, beta)
        # Linked to Alpha, though the row itself still names Gamma.
        both = seed.person("Both", updated=2, company_id=gamma)
        seed.link(both, alpha)
        seed.link(both, gamma)
        seed.person("Row", updated=3, company_id=gamma)
        seed.person("None", updated=0)
        kw = {"sort": "company", "tenant_id": seed.tenant_id}
        up = list_people_page(direction="asc", **kw)
        assert _names(up) == ["Both", "Link", "Row", "None"]
        assert up["people"][0]["affiliations"][0]["companyName"] == "alpha"
        assert _names(list_people_page(direction="desc", **kw)) == ["Row", "Link", "Both", "None"]

    def test_private_chats_do_not_count_as_activity(self, seed):
        from robothor.crm.records import list_people_page

        alice = seed.person("Alice")
        seed.activity(alice, "telegram_message")
        kw = {"active_within_days": 7, "tenant_id": seed.tenant_id}
        assert list_people_page(**kw)["total"] == 1
        assert list_people_page(**kw, contact_only=True)["total"] == 0

    def test_sort_by_name_both_ways_and_unknown_sort_is_refused(self, seed):
        from robothor.crm.records import list_people_page

        for name in ("Bob", "alice", "Carol"):
            seed.person(name)
        up = list_people_page(sort="name", direction="asc", tenant_id=seed.tenant_id)
        down = list_people_page(sort="name", direction="desc", tenant_id=seed.tenant_id)
        assert _names(up) == ["alice", "Bob", "Carol"]
        assert _names(down) == ["Carol", "Bob", "alice"]
        with pytest.raises(ValueError, match="sort"):
            list_people_page(sort="id; DROP", tenant_id=seed.tenant_id)

    def test_rows_carry_links_opt_out_and_possible_duplicates(self, seed):
        from robothor.crm.records import list_people_page

        a = seed.company("A")
        alice = seed.person("Alice", "Moreno", email="A@example.com", do_not_contact=True)
        seed.person("Alicia", "M", email="a@example.com ")
        seed.person("Bob", "Lone")
        seed.link(alice, a, "owner")
        rows = {
            p["name"]["firstName"]: p for p in list_people_page(tenant_id=seed.tenant_id)["people"]
        }
        assert rows["Alice"]["affiliations"] == [
            {"companyId": a, "companyName": "A", "role": "owner"}
        ]
        assert rows["Alice"]["doNotContact"] is True
        assert rows["Alice"]["possibleDuplicate"] is True
        assert rows["Alicia"]["possibleDuplicate"] is True
        assert rows["Bob"]["possibleDuplicate"] is False
        opted_out = list_people_page(do_not_contact=True, tenant_id=seed.tenant_id)
        assert _names(opted_out) == ["Alice"]

    def test_another_tenants_rows_never_appear(self, seed):
        from robothor.crm.records import list_people_page

        theirs = seed.company("Theirs", tenant_id=OTHER)
        seed.person("Eve", tenant_id=OTHER, email="same@example.com")
        # A stray link to another tenant's company must not name it.
        seed.person("Alice", email="same@example.com", company_id=theirs)
        page = list_people_page(tenant_id=seed.tenant_id)
        assert _names(page) == ["Alice"]
        assert page["people"][0]["company"] is None
        assert page["people"][0]["possibleDuplicate"] is False
        assert list_people_page("theirs", tenant_id=seed.tenant_id)["total"] == 0


class TestCompaniesPage:
    def test_total_people_count_parent_and_search(self, seed, db_cursor):
        from robothor.crm.records import list_companies_page

        group = seed.company("Group", domain_name="group.example.com")
        branch = seed.company("Branch", parent_company_id=group)
        alice, bob, gone = seed.person("Alice"), seed.person("Bob"), seed.person("Gone")
        seed.link(alice, branch, "owner")
        seed.link(alice, branch, "member")
        seed.link(gone, branch, "member", active=False)
        page = list_companies_page(sort="people", tenant_id=seed.tenant_id)
        assert page["total"] == 2
        assert [(c["name"], c["peopleCount"], c["parentName"]) for c in page["companies"]] == [
            ("Branch", 1, "Group"),
            ("Group", 0, None),
        ]
        # A person linked both ways counts once; one on the row alone counts too.
        seed.link(bob, group)
        for name in ("Both", "Row"):
            seed.person(name, company_id=group)
        db_cursor.execute("UPDATE crm_people SET company_id = %s WHERE id = %s", (group, bob))
        assert (
            list_companies_page("group.example", tenant_id=seed.tenant_id)["companies"][0][
                "peopleCount"
            ]
            == 3
        )
        found = list_companies_page("group.example", tenant_id=seed.tenant_id)
        assert [c["name"] for c in found["companies"]] == ["Group"]
        seed.company("Empty")
        empty = list_companies_page(without_people=True, tenant_id=seed.tenant_id)
        assert [c["name"] for c in empty["companies"]] == ["Empty"]
        assert empty["total"] == 1

    def test_another_tenants_companies_never_appear(self, seed):
        from robothor.crm.records import list_companies_page

        seed.company("Theirs", tenant_id=OTHER)
        assert list_companies_page(tenant_id=seed.tenant_id)["total"] == 0


class TestRolesAndDuplicates:
    def test_roles_in_use_with_counts(self, seed):
        from robothor.crm.records import list_affiliation_roles

        a = seed.company("A")
        for name, role in (("Alice", "owner"), ("Bob", "member"), ("Carol", "member")):
            seed.link(seed.person(name), a, role)
        assert list_affiliation_roles(tenant_id=seed.tenant_id) == [
            {"role": "member", "count": 2},
            {"role": "owner", "count": 1},
        ]

    def test_duplicates_say_why(self, seed):
        from robothor.crm.records import find_possible_duplicates

        alice = seed.person("Alice", "Moreno", email="a@example.com")
        same_mail = seed.person("Ali", "M", email="A@example.com")
        same_name = seed.person("alice", "moreno")
        seed.person("Alice", "Moreno", tenant_id=OTHER)
        found = {
            d["id"]: d["reasons"]
            for d in find_possible_duplicates("person", alice, tenant_id=seed.tenant_id)
        }
        assert found == {same_mail: ["email"], same_name: ["name"]}

    def test_a_first_name_alone_is_not_a_duplicate(self, seed):
        from robothor.crm.records import find_possible_duplicates

        alice = seed.person("Alice")
        seed.person("Alice")
        assert find_possible_duplicates("person", alice, tenant_id=seed.tenant_id) == []

    def test_company_duplicates_by_name(self, seed):
        from robothor.crm.records import find_possible_duplicates

        a, b = seed.company("Acme"), seed.company(" ACME")
        assert find_possible_duplicates("company", a, tenant_id=seed.tenant_id) == [
            {"id": b, "name": " ACME", "reasons": ["name"]}
        ]


class TestHistory:
    def test_company_history_is_its_peoples_history(self, seed):
        from robothor.crm.records import get_company_timeline

        a = seed.company("A")
        alice, bob = seed.person("Alice", "Moreno"), seed.person("Bob")
        seed.link(alice, a, "owner")
        seed.link(alice, a, "member")
        seed.activity(alice, "email", title="Hello")
        seed.activity(alice, "agent_run", title="Secret run")
        seed.activity(bob, "email", title="Unrelated")
        rows = get_company_timeline(a, contact_only=True, tenant_id=seed.tenant_id)
        assert [(r["title"], r["person_name"]) for r in rows] == [("Hello", "Alice Moreno")]

    def test_company_tasks(self, seed, db_cursor):
        from robothor.crm.records import get_company_tasks

        a = seed.company("A")
        db_cursor.execute(
            "INSERT INTO crm_tasks (id, title, status, company_id, tenant_id) "
            "VALUES (%s, 'Call back', 'TODO', %s, %s)",
            (str(uuid.uuid4()), a, seed.tenant_id),
        )
        assert [t["title"] for t in get_company_tasks(a, tenant_id=seed.tenant_id)] == ["Call back"]
        assert get_company_tasks(a, tenant_id=OTHER) == []

    def test_person_history_and_summary_can_be_kept_to_contact(self, seed):
        from robothor.crm.dal import get_person_summary, get_person_timeline

        alice = seed.person("Alice")
        seed.activity(alice, "email", days_ago=2)
        for private in ("agent_run", "memory_fact", "telegram_message", "webchat_message"):
            seed.activity(alice, private)
        # A chat on any other channel, and an old CRM conversation, share a type.
        seed.activity(alice, "conversation_message", title="Chat", source="message")
        seed.activity(
            alice, "conversation_message", days_ago=3, title="Ticket", source="crm_messages"
        )
        kw = {"contact_only": True, "tenant_id": seed.tenant_id}
        kept = [(r["activity_type"], r["title"]) for r in get_person_timeline(alice, **kw)]
        assert kept == [("email", "t"), ("conversation_message", "Ticket")]
        summary = get_person_summary(alice, **kw)
        assert summary["counts"] == {"email": 1, "conversation_message": 1}
        assert len(get_person_timeline(alice, tenant_id=seed.tenant_id)) == 7

    def test_messages_are_the_newest_ones_newest_first(self, seed, db_cursor):
        from robothor.crm.dal import get_person_messages

        alice = seed.person("Alice")
        db_cursor.execute(
            "INSERT INTO message_thread (tenant_id, channel, external_thread_id) "
            "VALUES (%s, 'email', %s) RETURNING id",
            (seed.tenant_id, uuid.uuid4().hex),
        )
        thread = db_cursor.fetchone()["id"]
        for n in range(6):
            channel = {0: "telegram", 2: "slack", 3: "sms"}.get(n, "email")
            db_cursor.execute(
                "INSERT INTO message (tenant_id, thread_id, channel, direction, "
                "external_message_id, subject, occurred_at) VALUES (%s, %s, %s, 'inbound', %s, %s, "
                "now() - make_interval(hours => %s)) RETURNING id",
                (seed.tenant_id, thread, channel, uuid.uuid4().hex, f"m{n}", n),
            )
            db_cursor.execute(
                "INSERT INTO message_participant (tenant_id, message_id, role, person_id, handle) "
                "VALUES (%s, %s, 'from', %s, 'a@example.com')",
                (seed.tenant_id, db_cursor.fetchone()["id"], alice),
            )
        rows = get_person_messages(alice, limit=3, contact_only=True, tenant_id=seed.tenant_id)
        assert [r["subject"] for r in rows] == ["m1", "m3", "m4"]
        everything = get_person_messages(alice, limit=3, tenant_id=seed.tenant_id)
        assert [r["subject"] for r in everything] == ["m0", "m1", "m2"]


class TestEdits:
    def test_an_edit_against_an_old_copy_writes_nothing(self, seed):
        from robothor.crm.dal import get_person, update_person

        alice = seed.person("Alice", updated=5)
        seen = get_person(alice, tenant_id=seed.tenant_id)["updatedAt"]
        kw = {"tenant_id": seed.tenant_id, "expected_updated_at": datetime.fromisoformat(seen)}
        assert update_person(alice, city="Springfield", **kw) is True
        assert update_person(alice, city="Shelbyville", **kw) is False
        assert get_person(alice, tenant_id=seed.tenant_id)["city"] == "Springfield"

    def test_an_empty_value_clears_a_field(self, seed):
        from robothor.crm.dal import get_company, get_person, update_company, update_person

        a = seed.company("A", domain_name="a.example.com", employees=4)
        alice = seed.person("Alice", email="a@example.com", company_id=a)
        assert update_person(alice, tenant_id=seed.tenant_id, email="", company_id="")
        got = get_person(alice, tenant_id=seed.tenant_id)
        assert got["emails"]["primaryEmail"] == ""
        assert got["company"] is None
        assert update_company(a, tenant_id=seed.tenant_id, domain_name="", employees="")
        assert get_company(a, tenant_id=seed.tenant_id)["employees"] is None

    def test_a_saved_company_address_reads_back(self, seed):
        from robothor.crm.dal import get_company, update_company

        a = seed.company("A")
        update_company(a, tenant_id=seed.tenant_id, address="Example Building")
        assert get_company(a, tenant_id=seed.tenant_id)["address"] == "Example Building"
