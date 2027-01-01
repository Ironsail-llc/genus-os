"""One list of people or companies over several organizations (tenants).

Real Postgres, forced row-level security and the non-superuser role: each
organization is read inside its own ``tenant_scope``, so nothing here could pass
through a query that reaches across tenants. Rolled back after each test.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.integration

WHEN = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)


class Tree:
    """parent > (a > a1, b), with a helper that files rows under any of them."""

    def __init__(self, conn):
        self.conn = conn
        tail = uuid.uuid4().hex[:8]
        self.ids = {k: f"acme-{k}-{tail}" for k in ("parent", "a", "b", "a1")}
        above = {"parent": None, "a": "parent", "b": "parent", "a1": "a"}
        for key, up in above.items():
            self.insert(
                "crm_tenants",
                id=self.ids[key],
                display_name=f"Acme {key.upper()}",
                parent_tenant_id=self.ids[up] if up else None,
            )

    def __getitem__(self, key):
        return self.ids[key]

    def all(self):
        return [self.ids[k] for k in ("parent", "a", "b", "a1")]

    def insert(self, table, **row):
        names, marks = ", ".join(row), ", ".join(["%s"] * len(row))
        with self.conn.cursor() as cur:
            cur.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(row.values()))

    def person(self, key, first, last="", **cols):
        pid = str(uuid.uuid4())
        self.insert(
            "crm_people",
            **{
                "id": pid,
                "first_name": first,
                "last_name": last,
                "tenant_id": self.ids[key],
                "updated_at": WHEN,
                **cols,
            },
        )
        return pid

    def company(self, key, name, **cols):
        cid = str(uuid.uuid4())
        self.insert("crm_companies", id=cid, name=name, tenant_id=self.ids[key], **cols)
        return cid

    def link(self, key, person, company, role="member"):
        self.insert(
            "crm_affiliations",
            tenant_id=self.ids[key],
            person_id=person,
            company_id=company,
            role=role,
            is_active=True,
        )

    def seen(self, key, person, when):
        self.insert(
            "timeline_activity",
            tenant_id=self.ids[key],
            person_id=person,
            occurred_at=when,
            activity_type="email",
            source_table="message",
            source_id=uuid.uuid4().hex,
            title="t",
        )


@pytest.fixture
def tree(db_conn, app_role):  # noqa: F811
    return Tree(db_conn)


def _first(page):
    return [p["name"]["firstName"] for p in page["people"]]


def _walk(read, step):
    """Every row of a list, a page at a time."""
    out, offset = [], 0
    while True:
        page = read(limit=step, offset=offset)
        out += [r["id"] for r in page.get("people", page.get("companies"))]
        if not page["hasMore"]:
            return out, page["total"]
        offset += step


class TestPeople:
    def test_every_organization_is_in_the_list_and_every_row_names_its_own(self, tree):
        from robothor.tenancy.records import people_page

        for key in ("a", "b", "a1"):
            tree.person(key, key)
        page = people_page(tree.all())
        assert page["total"] == 3
        assert {p["name"]["firstName"]: p["organization"] for p in page["people"]} == {
            key: {"id": tree[key], "name": f"Acme {key.upper()}", "kind": "local"}
            for key in ("a", "b", "a1")
        }
        assert [o["id"] for o in page["organizations"]] == tree.all()
        assert page["unreadable"] == []

    def test_only_the_organizations_asked_for_are_read(self, tree):
        from robothor.tenancy.records import people_page

        for key in ("parent", "a", "b", "a1"):
            tree.person(key, key)
        assert sorted(_first(people_page([tree["a"], tree["a1"]]))) == ["a", "a1"]

    def test_one_of_them_can_be_picked_and_the_choices_stay(self, tree):
        from robothor.tenancy.records import people_page

        for key in ("a", "b"):
            tree.person(key, key)
        page = people_page(tree.all(), only=tree["b"])
        assert (_first(page), page["total"]) == (["b"], 1)
        assert len(page["organizations"]) == 4
        assert page["people"][0]["organization"]["id"] == tree["b"]

    @pytest.mark.parametrize("sort", ["name", "company", "lastActivity", "updated", "created"])
    @pytest.mark.parametrize("direction", ["asc", "desc"])
    def test_the_order_is_the_one_a_single_tenant_would_give(self, tree, sort, direction):
        """The same rows twice: spread over the organizations, and all in one."""
        from robothor.crm.records import list_people_page
        from robothor.db.connection import tenant_scope
        from robothor.tenancy.records import people_page

        # Case, accents, punctuation, blanks, exact ties and missing values:
        # what a program and a database collation order differently.
        names = [
            "bob",
            "Bob",
            "Álvaro",
            "alvaro",
            "Zoë",
            "o'Neil",
            "ONeil",
            "de la Cruz",
            "",
            "Eve",
        ]
        twins = {}
        spread = ["a", "b", "a1", "parent"]
        for i, name in enumerate(names):
            at = {
                "updated_at": WHEN + timedelta(microseconds=i // 3),
                "created_at": WHEN - timedelta(microseconds=i // 2),
            }
            both = [(spread[i % 4], twins), ("one", twins)]
            for key, _ in both:
                if key == "one" and "one" not in tree.ids:
                    tree.ids["one"] = f"acme-one-{uuid.uuid4().hex[:8]}"
                    tree.insert("crm_tenants", id=tree["one"], display_name="One")
                pid = tree.person(key, name, "Example", **at)
                if i % 3:
                    tree.link(key, pid, tree.company(key, names[-i]))
                if i % 4:
                    tree.seen(key, pid, WHEN + timedelta(microseconds=i // 2))
                twins.setdefault(i, []).append(pid)
        # Ties fall to the id, which the twins do not share: compare by sort value.
        number = {pid: i for i, pair in twins.items() for pid in pair}

        def value(row):
            company = min((a["companyName"].lower() for a in row["affiliations"]), default=None)
            return {
                "name": f"{row['name']['firstName']} Example".strip().lower(),
                "company": company,
                "lastActivity": row["lastActivityAt"],
                "updated": row["updatedAt"],
                "created": row["createdAt"],
            }[sort]

        across = people_page(tree.all(), sort=sort, direction=direction, limit=50)
        with tenant_scope(tree["one"]):
            single = list_people_page(
                sort=sort, direction=direction, limit=50, tenant_id=tree["one"]
            )
        assert {number[p["id"]] for p in across["people"]} == set(range(len(names)))
        assert [value(p) for p in across["people"]] == [value(p) for p in single["people"]]
        for left, right in zip(across["people"], across["people"][1:], strict=False):
            if value(left) == value(right):
                assert left["id"] < right["id"]

    @pytest.mark.parametrize("step", [1, 2, 3, 7])
    def test_pages_never_repeat_or_lose_a_row(self, tree, step):
        from robothor.tenancy.records import people_page

        made = {tree.person(k, "Same") for k in ("a", "b", "a1", "parent") for _ in range(4)}
        rows, total = _walk(lambda **p: people_page(tree.all(), sort="updated", **p), step)
        assert total == len(rows) == 16
        assert set(rows) == made
        assert rows == sorted(rows)

    def test_search_and_filters_apply_to_all_of_them(self, tree):
        from robothor.tenancy.records import people_page

        for key in ("a", "b"):
            pid = tree.person(key, "Alice", key)
            tree.person(key, "Bob", key)
            cid = tree.company(key, f"Clinic {key}")
            tree.link(key, pid, cid, "owner")
        assert people_page(tree.all(), "alice")["total"] == 2
        assert people_page(tree.all(), role="owner")["total"] == 2
        assert people_page(tree.all(), unaffiliated=True)["total"] == 2
        assert people_page(tree.all(), company_id=cid)["total"] == 1

    def test_one_that_cannot_be_read_is_named_and_the_rest_are_shown(self, tree, monkeypatch):
        from robothor.tenancy import records

        for key in ("a", "b"):
            tree.person(key, key)
        read = records._read_keys

        def broken(listing, limit):
            if listing.tenant_id == tree["b"]:
                raise RuntimeError("no")
            return read(listing, limit)

        monkeypatch.setattr(records, "_read_keys", broken)
        page = records.people_page(tree.all())
        assert (_first(page), page["total"]) == (["a"], 1)
        assert page["unreadable"] == [{"id": tree["b"], "name": "Acme B", "kind": "local"}]

    def test_when_none_can_be_read_it_fails_instead_of_looking_empty(self, tree, monkeypatch):
        from robothor.tenancy import records

        def broken(listing, limit):
            raise RuntimeError("no")

        monkeypatch.setattr(records, "_read_keys", broken)
        with pytest.raises(RuntimeError):
            records.people_page(tree.all())

    def test_paging_stops_at_a_fixed_depth_and_says_so(self, tree, monkeypatch):
        from robothor.tenancy import records

        monkeypatch.setattr(records, "MAX_DEPTH", 4)
        for key in ("a", "b", "a1"):
            for _ in range(2):
                tree.person(key, key)
        assert records.people_page(tree.all(), limit=2)["hasMore"] is True
        last = records.people_page(tree.all(), limit=2, offset=2)
        assert (last["hasMore"], last["total"], last["depthLimit"]) == (False, 6, 4)
        with pytest.raises(ValueError, match="too far"):
            records.people_page(tree.all(), limit=2, offset=4)
        # One organization is read as it always was, to its end.
        assert "depthLimit" not in records.people_page(tree.all(), only=tree["a"], limit=2)


class TestCompaniesAndRoles:
    def test_companies_merge_by_people_and_name(self, tree):
        from robothor.tenancy.records import companies_page

        for key, count in (("a", 2), ("b", 3), ("a1", 0)):
            cid = tree.company(key, f"Clinic {key}")
            for _ in range(count):
                tree.link(key, tree.person(key, "P"), cid)
        most = companies_page(tree.all(), sort="people")
        assert [(c["name"], c["peopleCount"]) for c in most["companies"]] == [
            ("Clinic b", 3),
            ("Clinic a", 2),
            ("Clinic a1", 0),
        ]
        assert most["companies"][0]["organization"]["name"] == "Acme B"
        assert companies_page(tree.all(), without_people=True)["total"] == 1
        assert companies_page(tree.all(), "clinic a")["total"] == 2

    def test_roles_are_counted_over_all_of_them(self, tree):
        from robothor.tenancy.records import affiliation_roles

        for key, role in (("a", "owner"), ("b", "owner"), ("b", "member")):
            tree.link(key, tree.person(key, "P"), tree.company(key, "C"), role)
        assert affiliation_roles(tree.all())["roles"] == [
            {"role": "owner", "count": 2},
            {"role": "member", "count": 1},
        ]


def test_the_database_is_what_keeps_the_organizations_apart(tree, app_role):  # noqa: F811
    """A read of one organization with no WHERE at all sees that one's rows."""
    from robothor.db.connection import tenant_scope

    for key in ("a", "b"):
        tree.person(key, key)
    with tenant_scope(tree["a"]), app_role() as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT tenant_id FROM crm_people")
        assert cur.fetchall() == [(tree["a"],)]


def test_the_label_has_room_for_an_organization_on_another_server():
    from robothor.tenancy.records import organization

    assert organization("peer-1", "Example Partner", "federated") == {
        "id": "peer-1",
        "name": "Example Partner",
        "kind": "federated",
    }
    assert organization("acme", None) == {"id": "acme", "name": "acme", "kind": "local"}
