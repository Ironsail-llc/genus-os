"""Tests that the data-scoping tool handlers actually wire mode + identity
into a DataScope and pass it to the DAL layer (Task 5, Unified Identity
Context).

Exercised through ``dispatch._execute_tool`` end-to-end (permission check +
ToolContext construction + handler dispatch) rather than calling handler
functions directly, so the whole ``identity=`` plumbing added in this task is
covered along with the handler wiring itself. The underlying DataScope
math (``scope_for``/``scope_for_query``/``observe_scope``/``rows_dropped_by_*``)
is unit-tested in ``robothor/identity/tests/test_scope.py``; these tests only
pin that each handler reads ``ROBOTHOR_DATA_SCOPING`` and ``ctx.identity`` and
forwards the right thing to its DAL call.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from robothor.engine.tools.dispatch import _execute_tool
from robothor.identity import IdentityContext

# The CRM handlers validate id shape at the tool boundary, and a placeholder
# id is refused before any DAL call, so fixture ids here are real UUIDs.
OWN_PERSON_ID = "11111111-1111-4111-8111-111111111111"
OTHER_PERSON_ID = "99999999-9999-4999-8999-999999999999"
NOTE_ID = "22222222-2222-4222-8222-222222222222"

RESTRICTED_IDENTITY = IdentityContext(
    tenant_id="tenant-a",
    channel="webchat",
    identifier="user-1",
    verified=True,
    role="member",
    person_id=OWN_PERSON_ID,
)


def _mode_env(mode: str):
    return patch.dict(os.environ, {"ROBOTHOR_DATA_SCOPING": mode}, clear=False)


async def _call(name, args, *, identity=None, user_role="owner", user_id="user-1"):
    return await _execute_tool(
        name,
        args,
        tenant_id="tenant-a",
        user_id=user_id,
        user_role=user_role,
        identity=identity,
    )


class TestSearchMemoryScoping:
    @pytest.mark.asyncio
    async def test_off_mode_scope_none(self):
        with _mode_env("off"), patch("robothor.memory.facts.search_facts") as mock_search:
            mock_search.return_value = []
            await _call(
                "search_memory", {"query": "x"}, identity=RESTRICTED_IDENTITY, user_role="member"
            )
        assert mock_search.call_args.kwargs.get("scope") is None

    @pytest.mark.asyncio
    async def test_enforce_mode_restricted_identity_passes_scope(self):
        with _mode_env("enforce"), patch("robothor.memory.facts.search_facts") as mock_search:
            mock_search.return_value = []
            await _call(
                "search_memory", {"query": "x"}, identity=RESTRICTED_IDENTITY, user_role="member"
            )
        scope = mock_search.call_args.kwargs.get("scope")
        assert scope is not None
        assert scope.restricted is True
        assert scope.person_id == OWN_PERSON_ID

    @pytest.mark.asyncio
    async def test_enforce_mode_no_identity_passes_none(self):
        """System/cron callers (identity=None) stay unrestricted under enforce."""
        with _mode_env("enforce"), patch("robothor.memory.facts.search_facts") as mock_search:
            mock_search.return_value = []
            await _call("search_memory", {"query": "x"}, identity=None, user_role="service")
        assert mock_search.call_args.kwargs.get("scope") is None

    @pytest.mark.asyncio
    async def test_observe_mode_query_unrestricted_but_logs_drop(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.memory.facts.search_facts") as mock_search,
        ):
            mock_search.return_value = [
                {"id": 1, "person_id": OWN_PERSON_ID, "fact_text": "own"},
                {"id": 2, "person_id": OTHER_PERSON_ID, "fact_text": "not mine"},
            ]
            await _call(
                "search_memory", {"query": "x"}, identity=RESTRICTED_IDENTITY, user_role="member"
            )

        # Observe must not touch the query.
        assert mock_search.call_args.kwargs.get("scope") is None
        # ...but must log what it would have dropped.
        msgs = [r.getMessage() for r in caplog.records]
        assert any("data_scoping" in m and "would_drop=1" in m for m in msgs)


class TestListNotesScoping:
    @pytest.mark.asyncio
    async def test_off_mode_scope_none(self):
        with _mode_env("off"), patch("robothor.crm.dal.list_notes") as mock_list:
            mock_list.return_value = []
            await _call("list_notes", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is None

    @pytest.mark.asyncio
    async def test_enforce_mode_restricted_identity_passes_scope(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_notes") as mock_list:
            mock_list.return_value = []
            await _call("list_notes", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        scope = mock_list.call_args.kwargs.get("scope")
        assert scope is not None
        assert scope.restricted is True

    @pytest.mark.asyncio
    async def test_enforce_mode_owner_identity_passes_none(self):
        owner_identity = IdentityContext(
            tenant_id="tenant-a",
            channel="webchat",
            identifier="owner-1",
            verified=True,
            role="owner",
            person_id="owner-person",
        )
        with _mode_env("enforce"), patch("robothor.crm.dal.list_notes") as mock_list:
            mock_list.return_value = []
            await _call("list_notes", {}, identity=owner_identity, user_role="owner")
        assert mock_list.call_args.kwargs.get("scope") is None

    @pytest.mark.asyncio
    async def test_observe_mode_logs_drop_without_filtering(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with _mode_env("observe"), patch("robothor.crm.dal.list_notes") as mock_list:
            mock_list.return_value = [
                {"id": "n1", "person_id": OWN_PERSON_ID},
                {"id": "n2", "person_id": OTHER_PERSON_ID},
            ]
            await _call("list_notes", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any("would_drop=1" in m and "table=crm_notes" in m for m in msgs)


class TestOtherCrmHandlersWireScope:
    """Enforce-mode wiring smoke test for the remaining tool family — the
    scope math itself is covered by robothor/crm/tests/test_dal_data_scoping.py
    and robothor/identity/tests/test_scope.py."""

    @pytest.mark.asyncio
    async def test_get_person(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.get_person") as mock_get:
            mock_get.return_value = {"id": OWN_PERSON_ID}
            await _call(
                "get_person",
                {"id": OWN_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_get.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_people(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_people") as mock_list:
            mock_list.return_value = []
            await _call("list_people", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_get_note(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.get_note") as mock_get:
            mock_get.return_value = {"id": NOTE_ID}
            await _call(
                "get_note", {"id": NOTE_ID}, identity=RESTRICTED_IDENTITY, user_role="member"
            )
        assert mock_get.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_get_task(self):
        # get_task now validates the id shape at the tool boundary, so the
        # fixture id must be a real UUID for the call to reach the DAL.
        task_id = "123e4567-e89b-12d3-a456-426614174000"
        with _mode_env("enforce"), patch("robothor.crm.dal.get_task") as mock_get:
            mock_get.return_value = {"id": task_id}
            await _call(
                "get_task", {"id": task_id}, identity=RESTRICTED_IDENTITY, user_role="member"
            )
        assert mock_get.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_tasks(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_tasks") as mock_list:
            mock_list.return_value = []
            await _call("list_tasks", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_conversations(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_conversations") as mock_list:
            mock_list.return_value = []
            await _call("list_conversations", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_get_conversation(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.get_conversation") as mock_get:
            mock_get.return_value = {"id": 1}
            await _call(
                "get_conversation",
                {"conversationId": 1},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_get.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_get_contact_360(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.get_contact_360") as mock_get:
            mock_get.return_value = {"person": {"id": OWN_PERSON_ID}}
            await _call(
                "get_contact_360",
                {"id": OWN_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_get.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_search_records(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.search_records") as mock_search:
            mock_search.return_value = []
            await _call(
                "search_records",
                {"query": "alice"},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_search.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_messages(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_messages") as mock_list:
            mock_list.return_value = []
            await _call(
                "list_messages",
                {"conversationId": 1},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_agent_tasks(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_agent_tasks") as mock_list:
            mock_list.return_value = []
            await _call("list_agent_tasks", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_my_tasks(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_agent_tasks") as mock_list:
            mock_list.return_value = []
            await _call("list_my_tasks", {}, identity=RESTRICTED_IDENTITY, user_role="member")
        assert mock_list.call_args.kwargs.get("scope") is not None

    @pytest.mark.asyncio
    async def test_list_contact_messages(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_person_messages") as mock_get,
        ):
            mock_get.return_value = []
            await _call(
                "list_contact_messages",
                {"id": OWN_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_get.call_args.kwargs.get("scope") is not None


class TestListMessagesRefusal:
    """Finding 2 (Task 5 review): list_messages IDOR — a restricted caller
    with a bare conversationId could read any tenant conversation's
    messages. Enforce mode refuses; observe mode logs without refusing."""

    @pytest.mark.asyncio
    async def test_enforce_mode_denies_other_persons_conversation(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.list_messages") as mock_list:
            mock_list.return_value = {
                "error": "Access denied — conversation not linked to your record"
            }
            result = await _call(
                "list_messages",
                {"conversationId": 1},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert "error" in result

    @pytest.mark.asyncio
    async def test_observe_mode_logs_would_refuse_without_denying(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.list_messages") as mock_list,
            patch("robothor.crm.dal.get_conversation") as mock_get_convo,
        ):
            mock_list.return_value = [{"id": "m1"}, {"id": "m2"}]
            mock_get_convo.return_value = {"id": 1, "person_id": OTHER_PERSON_ID}
            result = await _call(
                "list_messages",
                {"conversationId": 1},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        # Observe must not filter/deny — the real (unrestricted) messages
        # still come back.
        assert result == {"payload": [{"id": "m1"}, {"id": "m2"}]}
        assert mock_list.call_args.kwargs.get("scope") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "data_scoping" in m and "would_drop=2" in m and "table=crm_messages" in m for m in msgs
        )

    @pytest.mark.asyncio
    async def test_observe_mode_own_conversation_no_log(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.list_messages") as mock_list,
            patch("robothor.crm.dal.get_conversation") as mock_get_convo,
        ):
            mock_list.return_value = [{"id": "m1"}]
            mock_get_convo.return_value = {"id": 1, "person_id": OWN_PERSON_ID}
            await _call(
                "list_messages",
                {"conversationId": 1},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        msgs = [r.getMessage() for r in caplog.records]
        assert not any("data_scoping" in m for m in msgs)


class TestListContactMessagesRefusal:
    """list_contact_messages -> get_person_messages IDOR: a restricted
    caller with a bare person_id could read anyone's full message bodies.
    Unlike list_messages/conversations, a person's messages have no
    NULL/org-general case — own-row-only, same rule as get_contact_360.
    Enforce mode refuses; observe mode logs without refusing."""

    @pytest.mark.asyncio
    async def test_enforce_mode_denies_other_persons_messages(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_person_messages") as mock_get,
        ):
            mock_get.return_value = {"error": "Access denied — restricted to your own record"}
            result = await _call(
                "list_contact_messages",
                {"id": OTHER_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert "error" in result

    @pytest.mark.asyncio
    async def test_observe_mode_logs_would_refuse_without_denying(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.get_person_messages") as mock_get,
        ):
            mock_get.return_value = [{"id": "m1"}, {"id": "m2"}]
            result = await _call(
                "list_contact_messages",
                {"id": OTHER_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        # Observe must not filter/deny — the real (unrestricted) messages
        # still come back.
        assert result == {"messages": [{"id": "m1"}, {"id": "m2"}]}
        assert mock_get.call_args.kwargs.get("scope") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "data_scoping" in m and "would_drop=1" in m and "table=message" in m for m in msgs
        )

    @pytest.mark.asyncio
    async def test_observe_mode_own_record_no_log(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.get_person_messages") as mock_get,
        ):
            mock_get.return_value = [{"id": "m1"}]
            await _call(
                "list_contact_messages",
                {"id": OWN_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        msgs = [r.getMessage() for r in caplog.records]
        assert not any("data_scoping" in m for m in msgs)


class TestSearchRecordsPerTableObserve:
    @pytest.mark.asyncio
    async def test_observe_mode_logs_per_table(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with _mode_env("observe"), patch("robothor.crm.dal.search_records") as mock_search:
            mock_search.return_value = [
                {"id": "p1", "_table": "crm_people"},  # not own row -> dropped
                {"id": "n1", "person_id": OTHER_PERSON_ID, "_table": "crm_notes"},  # dropped
                {"id": "c1", "_table": "crm_companies"},  # unscoped, never dropped
            ]
            await _call(
                "search_records", {"query": "x"}, identity=RESTRICTED_IDENTITY, user_role="member"
            )
        assert mock_search.call_args.kwargs.get("scope") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any("would_drop=1" in m and "table=crm_people" in m for m in msgs)
        assert any("would_drop=1" in m and "table=crm_notes" in m for m in msgs)
        assert not any("table=crm_companies" in m for m in msgs)


class TestAffiliationReadsScoping:
    """The affiliation reads carry people (ids and names). A restricted caller
    in enforce mode sees only its own person, as with get_person and
    get_contact_360; observe mode logs what it would drop and filters
    nothing. Companies themselves are unscoped by design."""

    COMPANY_ID = "33333333-3333-4333-8333-333333333333"

    def _page(self):
        rows = self._rows()
        return {
            "affiliations": rows,
            "total": len(rows),
            "offset": 0,
            "limit": 200,
            "hasMore": False,
        }

    def _rows(self):
        return [
            {"id": "a1", "personId": OWN_PERSON_ID, "role": "owner"},
            {"id": "a2", "personId": OTHER_PERSON_ID, "role": "provider"},
        ]

    @pytest.mark.asyncio
    async def test_find_person_hides_someone_else_in_enforce(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_person_by_identifier") as mock_get,
        ):
            mock_get.return_value = {"id": OTHER_PERSON_ID}
            result = await _call(
                "find_person_by_identifier",
                {"system": "email", "identifier": "bob@example.com"},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result == {"found": False, "person": None}

    @pytest.mark.asyncio
    async def test_find_person_returns_own_record_in_enforce(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_person_by_identifier") as mock_get,
        ):
            mock_get.return_value = {"id": OWN_PERSON_ID}
            result = await _call(
                "find_person_by_identifier",
                {"system": "email", "identifier": "alice@example.com"},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result == {"found": True, "person": {"id": OWN_PERSON_ID}}

    @pytest.mark.asyncio
    async def test_find_person_observe_logs_without_hiding(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.get_person_by_identifier") as mock_get,
        ):
            mock_get.return_value = {"id": OTHER_PERSON_ID}
            result = await _call(
                "find_person_by_identifier",
                {"system": "email", "identifier": "bob@example.com"},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result == {"found": True, "person": {"id": OTHER_PERSON_ID}}
        msgs = [r.getMessage() for r in caplog.records]
        assert any("data_scoping" in m and "find_person_by_identifier" in m for m in msgs)

    @pytest.mark.asyncio
    async def test_find_person_unrestricted_caller_unaffected(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_person_by_identifier") as mock_get,
        ):
            mock_get.return_value = {"id": OTHER_PERSON_ID}
            result = await _call(
                "find_person_by_identifier",
                {"system": "email", "identifier": "bob@example.com"},
            )
        assert result["found"] is True

    @pytest.mark.asyncio
    async def test_list_affiliations_keeps_only_own_rows_in_enforce(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            mock_list.return_value = self._page()
            result = await _call(
                "list_affiliations",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert [a["id"] for a in result["affiliations"]] == ["a1"]
        assert result["count"] == 1
        # The query itself is narrowed to the caller's person, so the total counts only those.
        assert mock_list.call_args.kwargs["person_id"] == OWN_PERSON_ID

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "spelling", ["{" + OWN_PERSON_ID + "}", OWN_PERSON_ID.replace("-", "")]
    )
    async def test_list_affiliations_own_id_in_another_spelling_in_enforce(self, spelling):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            mock_list.return_value = self._page()
            result = await _call(
                "list_affiliations",
                {"personId": spelling},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_list.call_args.kwargs["person_id"] == OWN_PERSON_ID
        assert [a["id"] for a in result["affiliations"]] == ["a1"]

    @pytest.mark.asyncio
    async def test_list_affiliations_observe_logs_without_filtering(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            mock_list.return_value = self._page()
            result = await _call(
                "list_affiliations",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result["count"] == 2
        msgs = [r.getMessage() for r in caplog.records]
        assert any("data_scoping" in m and "would_drop=1" in m for m in msgs)

    @pytest.mark.asyncio
    async def test_list_affiliations_owner_sees_all(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            mock_list.return_value = self._page()
            result = await _call("list_affiliations", {"companyId": self.COMPANY_ID})
        assert result["count"] == 2

    @pytest.mark.asyncio
    async def test_company_view_keeps_only_own_affiliations_in_enforce(self):
        view = {"company": {"id": self.COMPANY_ID}, "children": [], "affiliations": self._rows()}
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = view
            result = await _call(
                "get_contact_360",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result["company"] == {"id": self.COMPANY_ID}
        assert [a["id"] for a in result["affiliations"]] == ["a1"]

    @pytest.mark.asyncio
    async def test_company_view_observe_logs_without_filtering(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        view = {"company": {"id": self.COMPANY_ID}, "children": [], "affiliations": self._rows()}
        with (
            _mode_env("observe"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = view
            result = await _call(
                "get_contact_360",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert len(result["affiliations"]) == 2
        msgs = [r.getMessage() for r in caplog.records]
        assert any("data_scoping" in m and "would_drop=1" in m for m in msgs)

    @pytest.mark.asyncio
    async def test_list_affiliations_for_someone_else_is_empty_in_enforce(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            result = await _call(
                "list_affiliations",
                {"personId": OTHER_PERSON_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result["affiliations"] == [] and result["total"] == 0
        mock_list.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_restricted_caller_with_no_person_gets_no_total(self):
        identity = IdentityContext(
            tenant_id="tenant-a",
            channel="webchat",
            identifier="user-2",
            verified=True,
            role="member",
            person_id=None,
        )
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.list_affiliations_page") as mock_list,
        ):
            result = await _call(
                "list_affiliations",
                {"companyId": self.COMPANY_ID},
                identity=identity,
                user_role="member",
            )
        assert result["affiliations"] == [] and result["total"] == 0
        mock_list.assert_not_called()

    @pytest.mark.asyncio
    async def test_company_view_total_counts_only_what_a_restricted_caller_sees(self):
        view = {
            "company": {"id": self.COMPANY_ID},
            "children": [],
            "affiliations": self._rows(),
            "affiliationsTotal": 600,
        }
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = view
            result = await _call(
                "get_contact_360",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert result["affiliationsTotal"] == 1

    @pytest.mark.asyncio
    async def test_company_view_asks_for_the_callers_own_rows_in_enforce(self):
        """At a company with more than one page of people, the caller's own row
        can sort past the first page. The view is asked for that person's rows,
        so the caller is never told it has none when it has one."""
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = {
                "company": {"id": self.COMPANY_ID},
                "children": [],
                "affiliations": [self._rows()[0]],
                "affiliationsTotal": 1,
            }
            result = await _call(
                "get_contact_360",
                {"companyId": self.COMPANY_ID},
                identity=RESTRICTED_IDENTITY,
                user_role="member",
            )
        assert mock_view.call_args.kwargs.get("person_id") == OWN_PERSON_ID
        assert [a["id"] for a in result["affiliations"]] == ["a1"]
        assert result["affiliationsTotal"] == 1

    @pytest.mark.asyncio
    async def test_company_view_for_a_restricted_caller_with_no_person_has_no_people(self):
        identity = IdentityContext(
            tenant_id="tenant-a",
            channel="webchat",
            identifier="user-2",
            verified=True,
            role="member",
            person_id=None,
        )
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = {
                "company": {"id": self.COMPANY_ID},
                "children": [],
                "affiliations": self._rows(),
                "affiliationsTotal": 600,
            }
            result = await _call(
                "get_contact_360",
                {"companyId": self.COMPANY_ID},
                identity=identity,
                user_role="member",
            )
        assert result["company"] == {"id": self.COMPANY_ID}
        assert result["affiliations"] == [] and result["affiliationsTotal"] == 0

    @pytest.mark.asyncio
    async def test_company_view_owner_is_not_narrowed(self):
        with (
            _mode_env("enforce"),
            patch("robothor.crm.dal.get_company_view") as mock_view,
        ):
            mock_view.return_value = {
                "company": {"id": self.COMPANY_ID},
                "children": [],
                "affiliations": self._rows(),
                "affiliationsTotal": 2,
            }
            result = await _call("get_contact_360", {"companyId": self.COMPANY_ID})
        assert mock_view.call_args.kwargs.get("person_id") is None
        assert result["affiliationsTotal"] == 2


class TestSetAffiliationScoping:
    """``set_affiliation`` writes and returns a person's row, so a restricted
    caller in enforce mode may set only its own person's affiliations, the
    same rule the affiliation reads follow."""

    COMPANY_ID = "33333333-3333-4333-8333-333333333333"
    USER = IdentityContext(
        tenant_id="tenant-a",
        channel="webchat",
        identifier="user-1",
        verified=True,
        role="user",
        person_id=OWN_PERSON_ID,
    )

    def _args(self, person_id):
        return {"personId": person_id, "companyId": self.COMPANY_ID, "role": "owner"}

    @pytest.mark.asyncio
    async def test_someone_else_is_refused_in_enforce(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            result = await _call(
                "set_affiliation",
                self._args(OTHER_PERSON_ID),
                identity=self.USER,
                user_role="user",
            )
        assert "error" in result
        mock_set.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_caller_with_no_person_is_refused_in_enforce(self):
        identity = IdentityContext(
            tenant_id="tenant-a",
            channel="webchat",
            identifier="user-2",
            verified=True,
            role="user",
            person_id=None,
        )
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            result = await _call(
                "set_affiliation", self._args(OWN_PERSON_ID), identity=identity, user_role="user"
            )
        assert "error" in result
        mock_set.assert_not_called()

    @pytest.mark.asyncio
    async def test_own_person_is_allowed_in_enforce(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            mock_set.return_value = {"id": "a1", "personId": OWN_PERSON_ID}
            result = await _call(
                "set_affiliation",
                self._args(OWN_PERSON_ID),
                identity=self.USER,
                user_role="user",
            )
        assert result["id"] == "a1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "spelling",
        ["{" + OWN_PERSON_ID + "}", OWN_PERSON_ID.replace("-", "")],
    )
    async def test_own_person_in_another_spelling_is_allowed_in_enforce(self, spelling):
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            mock_set.return_value = {"id": "a1", "personId": OWN_PERSON_ID}
            result = await _call(
                "set_affiliation", self._args(spelling), identity=self.USER, user_role="user"
            )
        assert result["id"] == "a1"
        assert mock_set.call_args.args[0] == OWN_PERSON_ID

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "spelling",
        ["{" + OTHER_PERSON_ID + "}", OTHER_PERSON_ID.replace("-", "")],
    )
    async def test_someone_else_in_any_spelling_is_refused_in_enforce(self, spelling):
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            result = await _call(
                "set_affiliation", self._args(spelling), identity=self.USER, user_role="user"
            )
        assert "error" in result
        mock_set.assert_not_called()

    @pytest.mark.asyncio
    async def test_observe_logs_and_writes(self, caplog):
        import logging

        caplog.set_level(logging.INFO, logger="robothor.identity.scope")
        with _mode_env("observe"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            mock_set.return_value = {"id": "a2", "personId": OTHER_PERSON_ID}
            result = await _call(
                "set_affiliation",
                self._args(OTHER_PERSON_ID),
                identity=self.USER,
                user_role="user",
            )
        assert result["id"] == "a2"
        msgs = [r.getMessage() for r in caplog.records]
        assert any("data_scoping" in m and "set_affiliation" in m for m in msgs)

    @pytest.mark.asyncio
    async def test_an_unrestricted_caller_is_unaffected(self):
        with _mode_env("enforce"), patch("robothor.crm.dal.set_affiliation") as mock_set:
            mock_set.return_value = {"id": "a3", "personId": OTHER_PERSON_ID}
            result = await _call("set_affiliation", self._args(OTHER_PERSON_ID))
        assert result["id"] == "a3"
