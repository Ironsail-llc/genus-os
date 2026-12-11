"""Agent tools that keep the CRM as the record of an agent's work.

``create_conversation`` opens a conversation keyed by an outside system's id,
``create_message`` adds to it with an author and an outside message id, and
``resolve_person_by_identifier`` / ``resolve_company_by_identifier`` find or
create a contact by outside id alone. The DAL is mocked: these pin the tool
surface (schemas, classification, argument mapping, the tenant from the run's
context, and how refusals come back). The DAL's behavior is covered against a
real database in tests/test_dal_crm_conversation_identity.py.
"""

from __future__ import annotations

import os
from functools import partial
from unittest.mock import patch

import pytest

from robothor.engine.models import AgentConfig
from robothor.engine.tools import ToolRegistry
from robothor.engine.tools import _execute_tool as _execute_tool_impl
from robothor.identity import IdentityContext

_execute_tool = partial(_execute_tool_impl, user_role="service")

PID = "33333333-3333-4333-8333-333333333333"
OTHER_PID = "99999999-9999-4999-8999-999999999999"
CID = "55555555-5555-4555-8555-555555555555"
NEW_TOOLS = (
    "create_conversation",
    "resolve_person_by_identifier",
    "resolve_company_by_identifier",
)


def _registry() -> ToolRegistry:
    return ToolRegistry()


def _params(name: str) -> dict:
    return _registry()._schemas[name]["function"]["parameters"]


class TestSchemas:
    @pytest.mark.parametrize("name", NEW_TOOLS)
    def test_registered_with_camel_case_arguments(self, name):
        with patch("robothor.api.mcp.get_tool_definitions", return_value=[]):
            schema = ToolRegistry()._schemas[name]["function"]
        assert schema["name"] == name
        assert all("_" not in p for p in schema["parameters"]["properties"])

    def test_create_conversation_requires_subject_and_reference(self):
        params = _params("create_conversation")
        assert params["required"] == ["subject", "externalSystem", "externalId"]
        assert {"personId", "companyId", "channel"} <= set(params["properties"])

    def test_create_message_takes_author_and_outside_id(self):
        props = _params("create_message")["properties"]
        assert {"senderType", "senderName", "externalId"} <= set(props)
        assert {"conversationId", "content", "messageType", "private"} <= set(props)

    def test_resolve_tools_require_system_and_identifier(self):
        assert _params("resolve_person_by_identifier")["required"] == ["system", "identifier"]
        assert _params("resolve_company_by_identifier")["required"] == ["system", "identifier"]
        assert {"firstName", "lastName", "email", "phone"} <= set(
            _params("resolve_person_by_identifier")["properties"]
        )
        assert {"name", "domainName"} <= set(_params("resolve_company_by_identifier")["properties"])

    def test_only_agents_allowed_the_tools_get_them(self):
        r = _registry()
        allowed = r.build_for_agent(AgentConfig(id="a", name="a", tools_allowed=list(NEW_TOOLS)))
        assert set(NEW_TOOLS) <= {t["function"]["name"] for t in allowed}
        other = r.build_for_agent(AgentConfig(id="b", name="b", tools_allowed=["list_people"]))
        assert not set(NEW_TOOLS) & {t["function"]["name"] for t in other}

    def test_all_are_writes(self):
        from robothor.engine.tools.constants import READONLY_TOOLS
        from robothor.engine.tools.handlers.crm import _CRM_MUTATING_TOOLS

        assert not set(NEW_TOOLS) & READONLY_TOOLS
        assert set(NEW_TOOLS) <= _CRM_MUTATING_TOOLS


class TestCreateConversation:
    @pytest.mark.asyncio
    async def test_maps_arguments_and_uses_the_run_tenant(self):
        out = {"id": 7, "created": True, "conversation": {"id": 7}}
        with patch("robothor.crm.dal.open_conversation_by_reference", return_value=out) as mock:
            result = await _execute_tool(
                "create_conversation",
                {
                    "subject": "Refund request",
                    "externalSystem": "helpdesk",
                    "externalId": "T-1",
                    "personId": PID,
                    "companyId": CID,
                    "channel": "email",
                },
                tenant_id="tenant-a",
            )
        assert result == out
        mock.assert_called_once_with(
            "helpdesk",
            "T-1",
            subject="Refund request",
            person_id=PID,
            company_id=CID,
            channel="email",
            scope=None,
            tenant_id="tenant-a",
        )

    @pytest.mark.asyncio
    async def test_a_refusal_comes_back_as_an_error(self):
        with patch(
            "robothor.crm.dal.open_conversation_by_reference",
            side_effect=ValueError("a conversation needs a person or a company"),
        ):
            result = await _execute_tool(
                "create_conversation",
                {"subject": "x", "externalSystem": "s", "externalId": "1"},
                tenant_id="t",
            )
        assert result == {"error": "a conversation needs a person or a company"}

    @pytest.mark.asyncio
    async def test_a_made_up_person_id_is_refused_before_the_dal(self):
        with patch("robothor.crm.dal.open_conversation_by_reference") as mock:
            result = await _execute_tool(
                "create_conversation",
                {
                    "subject": "x",
                    "externalSystem": "s",
                    "externalId": "1",
                    "personId": "alice@example.com",
                },
                tenant_id="t",
            )
        assert "not a valid id" in result["error"]
        mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_benchmark_run_cannot_write(self):
        with patch("robothor.crm.dal.open_conversation_by_reference") as mock:
            result = await _execute_tool(
                "create_conversation",
                {"subject": "x", "externalSystem": "s", "externalId": "1", "personId": PID},
                tenant_id="t",
                is_benchmark=True,
            )
        assert "error" in result
        mock.assert_not_called()


class TestCreateConversationScoping:
    """A restricted session may open a conversation only for its own person:
    a conversation with no person is readable by every session in the tenant."""

    USER = IdentityContext(
        tenant_id="tenant-a",
        channel="webchat",
        identifier="user-1",
        verified=True,
        role="user",
        person_id=PID,
    )

    async def _call(self, args):
        return await _execute_tool_impl(
            "create_conversation",
            args,
            tenant_id="tenant-a",
            user_id="user-1",
            user_role="user",
            identity=self.USER,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "who", [{"personId": OTHER_PID}, {"companyId": CID}], ids=["other", "company-only"]
    )
    async def test_refused_in_enforce(self, who):
        args = {"subject": "x", "externalSystem": "s", "externalId": "1", **who}
        with (
            patch.dict(os.environ, {"ROBOTHOR_DATA_SCOPING": "enforce"}),
            patch("robothor.crm.dal.open_conversation_by_reference") as mock,
        ):
            result = await self._call(args)
        assert "error" in result
        mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_own_person_is_allowed_in_enforce(self):
        args = {"subject": "x", "externalSystem": "s", "externalId": "1", "personId": PID}
        with (
            patch.dict(os.environ, {"ROBOTHOR_DATA_SCOPING": "enforce"}),
            patch(
                "robothor.crm.dal.open_conversation_by_reference",
                return_value={"id": 1, "created": True, "conversation": {}},
            ) as mock,
        ):
            result = await self._call(args)
        assert result["id"] == 1
        # The DAL gets the session's scope, so an existing reference that
        # belongs to someone else is refused there, not returned.
        scope = mock.call_args.kwargs["scope"]
        assert scope.restricted and scope.person_id == PID

    @pytest.mark.asyncio
    async def test_create_message_passes_the_scope_in_enforce(self):
        with (
            patch.dict(os.environ, {"ROBOTHOR_DATA_SCOPING": "enforce"}),
            patch("robothor.crm.dal.send_message", return_value=None) as mock,
        ):
            result = await _execute_tool_impl(
                "create_message",
                {"conversationId": 7, "content": "x"},
                tenant_id="tenant-a",
                user_id="user-1",
                user_role="user",
                identity=self.USER,
            )
        assert "error" in result
        scope = mock.call_args.kwargs["scope"]
        assert scope.restricted and scope.person_id == PID


class TestCreateMessage:
    @pytest.mark.asyncio
    async def test_passes_author_and_outside_id(self):
        out = {"id": 3, "created": False}
        with patch("robothor.crm.dal.send_message", return_value=out) as mock:
            result = await _execute_tool(
                "create_message",
                {
                    "conversationId": 7,
                    "content": "Where is my order?",
                    "messageType": "incoming",
                    "senderType": "contact",
                    "senderName": "Alice",
                    "externalId": "m-1",
                },
                tenant_id="tenant-a",
            )
        assert result == out
        mock.assert_called_once_with(
            conversation_id=7,
            content="Where is my order?",
            message_type="incoming",
            private=False,
            sender_type="contact",
            sender_name="Alice",
            external_id="m-1",
            scope=None,
            tenant_id="tenant-a",
        )

    @pytest.mark.asyncio
    async def test_old_arguments_still_work(self):
        with patch("robothor.crm.dal.send_message", return_value={"id": 1}) as mock:
            await _execute_tool(
                "create_message", {"conversationId": 7, "content": "hi"}, tenant_id="t"
            )
        kwargs = mock.call_args.kwargs
        assert kwargs["message_type"] == "outgoing"
        assert kwargs["sender_type"] is None and kwargs["external_id"] is None


class TestResolveByIdentifier:
    @pytest.mark.asyncio
    async def test_person_maps_arguments(self):
        out = {"id": PID, "created": True, "deleted": False, "person": {"id": PID}}
        with patch("robothor.crm.dal.resolve_person_by_identifier", return_value=out) as mock:
            result = await _execute_tool(
                "resolve_person_by_identifier",
                {
                    "system": "helpdesk",
                    "identifier": "u-1",
                    "firstName": "Alice",
                    "lastName": "Smith",
                    "email": "alice@example.com",
                    "phone": "+15550100",
                },
                tenant_id="tenant-a",
            )
        assert result == out
        mock.assert_called_once_with(
            "helpdesk",
            "u-1",
            first_name="Alice",
            last_name="Smith",
            email="alice@example.com",
            phone="+15550100",
            tenant_id="tenant-a",
        )

    @pytest.mark.asyncio
    async def test_company_maps_arguments(self):
        out = {"id": CID, "created": False, "deleted": False, "company": {"id": CID}}
        with patch("robothor.crm.dal.resolve_company_by_identifier", return_value=out) as mock:
            result = await _execute_tool(
                "resolve_company_by_identifier",
                {
                    "system": "billing",
                    "identifier": "org-1",
                    "name": "Acme",
                    "domainName": "example.com",
                },
                tenant_id="tenant-a",
            )
        assert result == out
        mock.assert_called_once_with(
            "billing", "org-1", name="Acme", domain_name="example.com", tenant_id="tenant-a"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool", ["resolve_person_by_identifier", "resolve_company_by_identifier"]
    )
    async def test_blank_system_or_identifier_is_refused_before_the_dal(self, tool):
        target = tool  # the DAL function shares the tool's name
        with patch(f"robothor.crm.dal.{target}") as mock:
            result = await _execute_tool(tool, {"system": " ", "identifier": "x"}, tenant_id="t")
        assert result == {"error": "system and identifier are required"}
        mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_refusal_comes_back_as_an_error(self):
        with patch(
            "robothor.crm.dal.resolve_person_by_identifier",
            side_effect=ValueError("rejected: first_name must be at least 2 characters"),
        ):
            result = await _execute_tool(
                "resolve_person_by_identifier",
                {"system": "s", "identifier": "x", "firstName": "A"},
                tenant_id="t",
            )
        assert result == {"error": "rejected: first_name must be at least 2 characters"}

    @pytest.mark.asyncio
    async def test_a_restricted_session_is_refused_in_enforce(self):
        user = IdentityContext(
            tenant_id="tenant-a",
            channel="webchat",
            identifier="user-1",
            verified=True,
            role="user",
            person_id=PID,
        )
        # A restricted session neither creates people nor learns who an outside
        # id maps to: refused before the DAL is reached.
        with (
            patch.dict(os.environ, {"ROBOTHOR_DATA_SCOPING": "enforce"}),
            patch("robothor.crm.dal.resolve_person_by_identifier") as mock,
        ):
            result = await _execute_tool_impl(
                "resolve_person_by_identifier",
                {"system": "s", "identifier": "x"},
                tenant_id="tenant-a",
                user_id="user-1",
                user_role="user",
                identity=user,
            )
        assert "error" in result
        mock.assert_not_called()
