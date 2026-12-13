"""Conversations and contacts keyed by an outside system's id, in the CRM DAL.

An agent keeps the CRM as the record of its work: a ticket in another system
becomes one CRM conversation, each message in it one CRM message, and the
person or company behind it one CRM row. Every one of those is keyed by the
outside system's id, so a retried call finds the row the first call made
instead of making a second, and nothing is ever matched by name. These run
against the real test database; each test rolls back unless it says otherwise.
"""

from __future__ import annotations

import json
import threading
import uuid
from typing import Any

import psycopg2
import pytest

from robothor.constants import DEFAULT_TENANT

pytestmark = pytest.mark.integration

SYSTEM = "test-helpdesk"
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


def _person(tenant_id: str = DEFAULT_TENANT) -> str:
    from robothor.crm.dal import create_person

    person_id = create_person("Alice", "Example", tenant_id=tenant_id)
    assert person_id
    return person_id


# ── open_conversation_by_reference ───────────────────────────────────────────


class TestOpenConversationByReference:
    def test_creates_once_and_returns_the_same_row_again(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import open_conversation_by_reference

        person_id = _person()
        ref = _ext("ticket")
        first = open_conversation_by_reference(
            SYSTEM, ref, subject="Refund request", person_id=person_id, channel="email"
        )
        assert first["created"] is True
        assert isinstance(first["id"], int)
        convo = first["conversation"]
        assert convo["subject"] == "Refund request"
        assert convo["inboxName"] == "email"
        assert convo["personId"] == person_id
        assert convo["externalRef"] == {"system": SYSTEM, "id": ref}

        again = open_conversation_by_reference(
            SYSTEM, ref, subject="A different subject", person_id=person_id
        )
        assert again["created"] is False
        assert again["id"] == first["id"]
        # The second call changes nothing on the existing row.
        assert again["conversation"]["subject"] == "Refund request"
        assert (
            _count(
                db_cursor,
                "SELECT count(*) FROM crm_conversations "
                "WHERE tenant_id = %s AND additional_attributes->'externalRef'->>'id' = %s",
                (DEFAULT_TENANT, ref),
            )
            == 1
        )

    def test_a_different_system_with_the_same_id_is_another_conversation(
        self, db_cursor, mock_get_connection
    ):
        from robothor.crm.dal import open_conversation_by_reference

        person_id = _person()
        ref = _ext("ticket")
        a = open_conversation_by_reference(SYSTEM, ref, subject="One", person_id=person_id)
        b = open_conversation_by_reference("other-system", ref, subject="Two", person_id=person_id)
        assert a["id"] != b["id"]
        assert b["created"] is True

    def test_opens_for_a_company_alone(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import (
            create_company,
            get_conversation,
            open_conversation_by_reference,
        )

        company_id = create_company("Acme Holdings")
        opened = open_conversation_by_reference(
            SYSTEM, _ext("ticket"), subject="Invoice question", company_id=company_id
        )
        assert opened["created"] is True
        read_back = get_conversation(opened["id"])
        assert read_back["companyId"] == company_id
        assert read_back["personId"] is None
        assert read_back["subject"] == "Invoice question"

    def test_needs_a_person_or_a_company(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import open_conversation_by_reference

        with pytest.raises(ValueError, match="person or a company"):
            open_conversation_by_reference(SYSTEM, _ext(), subject="Orphan")

    @pytest.mark.parametrize("missing", ["system", "external_id", "subject"])
    def test_refuses_a_blank_reference_or_subject(self, db_cursor, mock_get_connection, missing):
        from robothor.crm.dal import open_conversation_by_reference

        args = {"system": SYSTEM, "external_id": _ext(), "subject": "Hello"}
        args[missing] = "  "
        with pytest.raises(ValueError, match="required"):
            open_conversation_by_reference(
                args["system"], args["external_id"], subject=args["subject"], person_id=_person()
            )

    def test_refuses_a_person_from_another_tenant(
        self, db_cursor, mock_get_connection, other_tenant
    ):
        from robothor.crm.dal import open_conversation_by_reference

        foreign = _person(other_tenant)
        with pytest.raises(ValueError, match="not found"):
            open_conversation_by_reference(SYSTEM, _ext(), subject="Hi", person_id=foreign)

    def test_a_second_tenant_with_the_same_reference_gets_its_own_row(
        self, db_cursor, mock_get_connection, other_tenant
    ):
        from robothor.crm.dal import get_conversation, open_conversation_by_reference

        ref = _ext("ticket")
        mine = open_conversation_by_reference(SYSTEM, ref, subject="Mine", person_id=_person())
        theirs = open_conversation_by_reference(
            SYSTEM,
            ref,
            subject="Theirs",
            person_id=_person(other_tenant),
            tenant_id=other_tenant,
        )
        assert theirs["created"] is True
        assert theirs["id"] != mine["id"]
        assert get_conversation(theirs["id"]) is None  # not visible from the default tenant
        assert get_conversation(theirs["id"], tenant_id=other_tenant)["subject"] == "Theirs"

    def test_lists_carry_the_subject_and_reference(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import list_conversations, open_conversation_by_reference

        ref = _ext("ticket")
        opened = open_conversation_by_reference(SYSTEM, ref, subject="Listed", person_id=_person())
        rows = [c for c in list_conversations(page_size=500) if c["id"] == opened["id"]]
        assert rows and rows[0]["subject"] == "Listed"
        assert rows[0]["externalRef"] == {"system": SYSTEM, "id": ref}


# ── send_message: author and the outside message id ──────────────────────────


class TestSendMessageByReference:
    def _convo(self) -> int:
        from robothor.crm.dal import open_conversation_by_reference

        return int(
            open_conversation_by_reference(SYSTEM, _ext(), subject="Thread", person_id=_person())[
                "id"
            ]
        )

    def test_records_direction_and_author(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import list_messages, send_message

        convo = self._convo()
        msg = send_message(
            convo,
            "We have sent the replacement.",
            message_type="outgoing",
            sender_type="agent",
            sender_name="support-agent",
        )
        assert msg is not None
        assert msg["created"] is True
        stored = list_messages(convo)
        assert len(stored) == 1
        assert stored[0]["message_type"] == "outgoing"
        assert stored[0]["sender_type"] == "agent"
        assert stored[0]["sender_name"] == "support-agent"

    def test_same_external_id_is_one_message(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import get_conversation, list_messages, send_message

        convo = self._convo()
        first = send_message(
            convo,
            "Where is my order?",
            message_type="incoming",
            sender_type="contact",
            external_id="msg-1",
        )
        again = send_message(
            convo,
            "Where is my order?",
            message_type="incoming",
            sender_type="contact",
            external_id="msg-1",
        )
        assert first["created"] is True
        assert again["created"] is False
        assert again["id"] == first["id"]
        assert len(list_messages(convo)) == 1
        assert get_conversation(convo)["messagesCount"] == 1

        other = send_message(convo, "Any news?", message_type="incoming", external_id="msg-2")
        assert other["created"] is True
        assert len(list_messages(convo)) == 2

    def test_without_an_external_id_every_call_adds_a_message(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import list_messages, send_message

        convo = self._convo()
        send_message(convo, "one")
        send_message(convo, "one")
        assert len(list_messages(convo)) == 2

    def test_refuses_a_conversation_in_another_tenant(
        self, db_cursor, mock_get_connection, other_tenant
    ):
        from robothor.crm.dal import list_messages, open_conversation_by_reference, send_message

        theirs = open_conversation_by_reference(
            SYSTEM,
            _ext(),
            subject="Theirs",
            person_id=_person(other_tenant),
            tenant_id=other_tenant,
        )["id"]
        assert send_message(theirs, "injected", tenant_id=DEFAULT_TENANT) is None
        assert list_messages(theirs, tenant_id=other_tenant) == []


# ── identifier-only resolution ───────────────────────────────────────────────


class TestResolvePersonByIdentifier:
    def test_same_identifier_twice_is_one_person(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import resolve_person_by_identifier

        ident = _ext("user")
        first = resolve_person_by_identifier(SYSTEM, ident, first_name="Alice", last_name="Smith")
        again = resolve_person_by_identifier(SYSTEM, ident, first_name="Alicia")
        assert first["created"] is True
        assert again["created"] is False
        assert again["id"] == first["id"]
        # An existing person is returned as it is, never renamed by a resolve.
        assert again["person"]["name"]["firstName"] == "Alice"

    def test_never_matches_by_name(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import create_person, resolve_person_by_identifier

        existing = create_person("Bob", "Jones")
        resolved = resolve_person_by_identifier(
            SYSTEM, _ext("user"), first_name="Bob", last_name="Jones"
        )
        assert resolved["created"] is True
        assert resolved["id"] != existing

    def test_same_name_different_identifiers_stay_two_people(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import resolve_person_by_identifier

        a = resolve_person_by_identifier(SYSTEM, _ext("user"), first_name="Bob", last_name="Lee")
        b = resolve_person_by_identifier(SYSTEM, _ext("user"), first_name="Bob", last_name="Lee")
        assert a["id"] != b["id"]
        assert a["created"] and b["created"]

    def test_without_a_name_the_identifier_is_the_display_name(
        self, db_cursor, mock_get_connection
    ):
        from robothor.crm.dal import resolve_person_by_identifier

        ident = _ext("user")
        resolved = resolve_person_by_identifier(SYSTEM, ident)
        assert resolved["created"] is True
        assert resolved["person"]["name"]["firstName"] == ident

    def test_a_deleted_person_is_not_resurrected(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import delete_person, resolve_person_by_identifier

        ident = _ext("user")
        first = resolve_person_by_identifier(SYSTEM, ident, first_name="Alice")
        assert delete_person(first["id"])
        again = resolve_person_by_identifier(SYSTEM, ident, first_name="Alice")
        assert again["id"] == first["id"]
        assert again["deleted"] is True
        assert again["created"] is False

    @pytest.mark.parametrize(
        "retry",
        [{"first_name": "A"}, {"email": "not-an-address"}, {}],
        ids=["one-letter-name", "malformed-email", "no-name"],
    )
    def test_a_retry_finds_the_mapped_person_whatever_its_display_fields(
        self, db_cursor, mock_get_connection, retry
    ):
        from robothor.crm.dal import resolve_person_by_identifier, upsert_person_by_identifier

        ident = "7"  # one character: no good as a stand-in first name
        system = _ext("sys")
        made = upsert_person_by_identifier(system, ident, first_name="Alice")
        again = resolve_person_by_identifier(system, ident, **retry)
        assert again["id"] == made["id"]
        assert again["created"] is False
        assert again["person"]["name"]["firstName"] == "Alice"

    def test_a_new_person_still_needs_valid_display_fields(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import resolve_person_by_identifier

        with pytest.raises(ValueError):
            resolve_person_by_identifier(_ext("sys"), _ext("user"), first_name="A")

    def test_tenants_resolve_separately(self, db_cursor, mock_get_connection, other_tenant):
        from robothor.crm.dal import resolve_person_by_identifier

        ident = _ext("user")
        mine = resolve_person_by_identifier(SYSTEM, ident, first_name="Alice")
        theirs = resolve_person_by_identifier(
            SYSTEM, ident, first_name="Alice", tenant_id=other_tenant
        )
        assert theirs["created"] is True
        assert theirs["id"] != mine["id"]


class TestResolveCompanyByIdentifier:
    def test_find_or_create_is_one_company(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import get_company_by_identifier, resolve_company_by_identifier

        ident = _ext("org")
        first = resolve_company_by_identifier(
            SYSTEM, ident, name="Acme Holdings", domain_name="example.com"
        )
        again = resolve_company_by_identifier(SYSTEM, ident, name="Renamed Elsewhere")
        assert first["created"] is True
        assert again["created"] is False
        assert again["id"] == first["id"]
        assert again["company"]["name"] == "Acme Holdings"
        assert get_company_by_identifier(SYSTEM, ident)["id"] == first["id"]

    def test_same_name_different_identifiers_stay_two_companies(
        self, db_cursor, mock_get_connection
    ):
        from robothor.crm.dal import resolve_company_by_identifier

        a = resolve_company_by_identifier(SYSTEM, _ext("org"), name="Acme Holdings")
        b = resolve_company_by_identifier(SYSTEM, _ext("org"), name="Acme Holdings")
        assert a["id"] != b["id"]

    def test_tenants_resolve_separately(self, db_cursor, mock_get_connection, other_tenant):
        from robothor.crm.dal import resolve_company_by_identifier

        ident = _ext("org")
        mine = resolve_company_by_identifier(SYSTEM, ident, name="Acme")
        theirs = resolve_company_by_identifier(SYSTEM, ident, name="Acme", tenant_id=other_tenant)
        assert theirs["created"] is True
        assert theirs["id"] != mine["id"]


# ── lookups the effect read-back uses ────────────────────────────────────────


class TestReadBackLookups:
    def test_message_and_conversation_by_reference(
        self, db_cursor, mock_get_connection, other_tenant
    ):
        from robothor.crm.dal import (
            get_conversation_by_reference,
            get_message_by_external_id,
            open_conversation_by_reference,
            send_message,
        )

        ref = _ext("ticket")
        convo = open_conversation_by_reference(SYSTEM, ref, subject="Hi", person_id=_person())
        sent = send_message(convo["id"], "hello", external_id="m-1")
        assert get_conversation_by_reference(SYSTEM, ref)["id"] == convo["id"]
        assert get_message_by_external_id(convo["id"], "m-1")["id"] == sent["id"]
        assert get_message_by_external_id(convo["id"], "m-2") is None
        assert get_conversation_by_reference(SYSTEM, "nope") is None
        # Another tenant sees neither.
        assert get_conversation_by_reference(SYSTEM, ref, tenant_id=other_tenant) is None
        assert get_message_by_external_id(convo["id"], "m-1", tenant_id=other_tenant) is None


# ── tool results through the handler: JSON-safe ─────────────────────────────


class TestToolResultsAreJsonSafe:
    """The engine stores a write's result in its effect ledger as JSON. A row
    that still carries a datetime fails that, after the write, and the tool
    answers "outcome unknown" for a message that exists."""

    async def _tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        from robothor.engine.tools.dispatch import _execute_tool

        result = await _execute_tool(name, args, tenant_id=DEFAULT_TENANT, user_role="service")
        assert "error" not in result, result
        json.dumps(result)  # strict: no default=
        return result

    @pytest.mark.asyncio
    async def test_all_four_tools(self, db_cursor, mock_get_connection):
        person = await self._tool(
            "resolve_person_by_identifier",
            {"system": SYSTEM, "identifier": _ext("user"), "firstName": "Alice"},
        )
        again = await self._tool(
            "resolve_person_by_identifier", {"system": SYSTEM, "identifier": "x-none"}
        )
        assert again["created"] is True
        await self._tool(
            "resolve_company_by_identifier",
            {"system": SYSTEM, "identifier": _ext("org"), "name": "Acme"},
        )
        convo = await self._tool(
            "create_conversation",
            {
                "subject": "Refund",
                "externalSystem": SYSTEM,
                "externalId": _ext("ticket"),
                "personId": person["id"],
            },
        )
        msg = {"conversationId": convo["id"], "content": "hello", "externalId": "m-1"}
        first = await self._tool("create_message", msg)
        repeat = await self._tool("create_message", msg)
        assert first["created"] is True and repeat["created"] is False
        assert repeat["id"] == first["id"]


# ── identity data scoping (a restricted session) ─────────────────────────────


def _restricted(person_id: str):
    from robothor.identity.scope import DataScope

    return DataScope(tenant_id=DEFAULT_TENANT, person_id=person_id, restricted=True)


class TestRestrictedScope:
    """Under enforce mode a restricted session sees its own person's rows and
    org-general ones. A conversation that names a company is not org-general,
    and an outside reference must not reach another person's conversation."""

    def test_a_reference_owned_by_someone_else_is_refused(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import open_conversation_by_reference

        alice, bob = _person(), _person()
        ref = _ext("ticket")
        open_conversation_by_reference(SYSTEM, ref, subject="Alice's ticket", person_id=alice)
        with pytest.raises(ValueError) as refused:
            open_conversation_by_reference(
                SYSTEM, ref, subject="x", person_id=bob, scope=_restricted(bob)
            )
        assert "Alice" not in str(refused.value)
        assert (
            _count(
                db_cursor,
                "SELECT count(*) FROM crm_conversations "
                "WHERE tenant_id = %s AND additional_attributes->'externalRef'->>'id' = %s",
                (DEFAULT_TENANT, ref),
            )
            == 1
        )

    def test_own_reference_is_returned(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import open_conversation_by_reference

        alice = _person()
        ref = _ext("ticket")
        first = open_conversation_by_reference(SYSTEM, ref, subject="Mine", person_id=alice)
        again = open_conversation_by_reference(
            SYSTEM, ref, subject="Mine", person_id=alice, scope=_restricted(alice)
        )
        assert again["id"] == first["id"]
        assert again["created"] is False
        assert again["conversation"]["subject"] == "Mine"

    def test_send_message_refuses_someone_elses_conversation(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import list_messages, open_conversation_by_reference, send_message

        alice, bob = _person(), _person()
        convo = open_conversation_by_reference(SYSTEM, _ext(), subject="Alice's", person_id=alice)[
            "id"
        ]
        send_message(convo, "private detail", external_id="m-1")
        # Neither a new message nor the stored one (by its outside id).
        assert send_message(convo, "x", external_id="m-1", scope=_restricted(bob)) is None
        assert send_message(convo, "y", scope=_restricted(bob)) is None
        assert len(list_messages(convo)) == 1
        assert send_message(convo, "z", scope=_restricted(alice))["created"] is True

    def test_a_company_conversation_is_not_org_general(self, db_cursor, mock_get_connection):
        from robothor.crm.dal import (
            create_company,
            get_conversation,
            list_conversations,
            list_messages,
            open_conversation_by_reference,
            send_message,
        )

        bob = _person()
        company_id = create_company("Acme Holdings")
        convo = open_conversation_by_reference(
            SYSTEM, _ext(), subject="Invoice dispute", company_id=company_id
        )["id"]
        send_message(convo, "invoice detail")
        scope = _restricted(bob)
        assert get_conversation(convo, scope=scope) is None
        assert convo not in [c["id"] for c in list_conversations(page_size=500, scope=scope)]
        assert "error" in list_messages(convo, scope=scope)
        assert send_message(convo, "x", scope=scope) is None
        # Unrestricted callers still see it.
        assert get_conversation(convo)["companyId"] == company_id

    def test_a_conversation_with_no_person_and_no_company_stays_org_general(
        self, db_cursor, mock_get_connection
    ):
        from robothor.crm.dal import get_conversation

        db_cursor.execute(
            "INSERT INTO crm_conversations (status, inbox_name, tenant_id) "
            "VALUES ('open', 'general', %s) RETURNING id",
            (DEFAULT_TENANT,),
        )
        convo = db_cursor.fetchone()["id"]
        assert get_conversation(convo, scope=_restricted(_person()))["id"] == convo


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
        cur.execute(
            "DELETE FROM crm_messages WHERE conversation_id IN "
            "(SELECT id FROM crm_conversations WHERE tenant_id = %s)",
            (tenant,),
        )
        cur.execute("DELETE FROM timeline_activity WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_conversations WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM memory_entities WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM contact_identifiers WHERE tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM crm_people WHERE tenant_id = %s", (tenant,))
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


def test_concurrent_opens_and_sends_make_one_row_each(committed_tenant, db_dsn):
    from robothor.crm.dal import (
        open_conversation_by_reference,
        resolve_person_by_identifier,
        send_message,
    )

    people = _race(
        lambda: resolve_person_by_identifier(
            SYSTEM, "race-user", first_name="Alice", tenant_id=committed_tenant
        )
    )
    assert len({p["id"] for p in people}) == 1
    assert sum(p["created"] for p in people) == 1

    convos = _race(
        lambda: open_conversation_by_reference(
            SYSTEM,
            "race-ticket",
            subject="Race",
            person_id=people[0]["id"],
            tenant_id=committed_tenant,
        )
    )
    assert len({c["id"] for c in convos}) == 1
    assert sum(c["created"] for c in convos) == 1

    msgs = _race(
        lambda: send_message(
            convos[0]["id"], "hello", external_id="race-msg", tenant_id=committed_tenant
        )
    )
    assert len({m["id"] for m in msgs}) == 1
    assert sum(m["created"] for m in msgs) == 1

    conn = psycopg2.connect(db_dsn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM crm_conversations WHERE tenant_id = %s", (committed_tenant,)
        )
        assert cur.fetchone() == (1,)
        cur.execute("SELECT count(*) FROM crm_messages WHERE tenant_id = %s", (committed_tenant,))
        assert cur.fetchone() == (1,)
    conn.close()
