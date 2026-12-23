"""Tests for A2A v1.0 ProtoJSON Pydantic models and state machine invariants."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from robothor.a2a.models import (
    INTERRUPTED_STATES,
    TERMINAL_STATES,
    VALID_TRANSITIONS,
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    Artifact,
    CancelTaskRequest,
    Message,
    MessageRole,
    Part,
    ReplyTaskRequest,
    SecurityScheme,
    SendMessageConfiguration,
    SendMessageRequest,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)


def test_task_state_enum_values_match_a2a_v1() -> None:
    expected = {
        "TASK_STATE_UNSPECIFIED",
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_WORKING",
        "TASK_STATE_INPUT_REQUIRED",
        "TASK_STATE_AUTH_REQUIRED",
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_REJECTED",
    }
    assert {s.value for s in TaskState} == expected
    assert (
        frozenset(
            {
                TaskState.TASK_STATE_COMPLETED,
                TaskState.TASK_STATE_FAILED,
                TaskState.TASK_STATE_CANCELED,
                TaskState.TASK_STATE_REJECTED,
            }
        )
        == TERMINAL_STATES
    )
    assert (
        frozenset(
            {
                TaskState.TASK_STATE_INPUT_REQUIRED,
                TaskState.TASK_STATE_AUTH_REQUIRED,
            }
        )
        == INTERRUPTED_STATES
    )
    for terminal in TERMINAL_STATES:
        assert VALID_TRANSITIONS[terminal] == frozenset()


def test_message_role_values() -> None:
    assert MessageRole.ROLE_USER == "ROLE_USER"
    assert MessageRole.ROLE_AGENT == "ROLE_AGENT"


def test_part_implicit_member_validation_and_no_kind_discriminator() -> None:
    p_text = Part(text="hello")
    assert p_text.model_dump(by_alias=True, exclude_none=True) == {"text": "hello"}

    p_data = Part(data={"key": "value"}, media_type="application/json")
    assert p_data.model_dump(by_alias=True, exclude_none=True) == {
        "data": {"key": "value"},
        "mediaType": "application/json",
    }

    p_url = Part(url="https://example.com/report.pdf", filename="report.pdf")
    assert p_url.model_dump(by_alias=True, exclude_none=True) == {
        "url": "https://example.com/report.pdf",
        "filename": "report.pdf",
    }

    p_raw = Part(raw="aGVsbG8=", media_type="text/plain")
    assert p_raw.raw == "aGVsbG8="

    # Empty part must fail validation
    with pytest.raises(ValidationError):
        Part()

    # Legacy A2A v0.x `kind` discriminator must be rejected
    with pytest.raises(ValidationError):
        Part.model_validate({"kind": "text", "text": "legacy"})


def test_message_artifact_and_task_camel_case_wire_format() -> None:
    msg = Message(
        message_id="msg-1",
        role=MessageRole.ROLE_USER,
        parts=[Part(text="Analyze the metrics")],
        context_id="ctx-1",
        task_id="task-1",
        reference_task_ids=["task-0"],
        metadata={"source": "agent-alpha"},
    )
    dumped = msg.model_dump(by_alias=True, exclude_none=True)
    assert dumped["messageId"] == "msg-1"
    assert dumped["role"] == "ROLE_USER"
    assert dumped["contextId"] == "ctx-1"
    assert dumped["taskId"] == "task-1"
    assert dumped["referenceTaskIds"] == ["task-0"]

    # Round-trip from camelCase wire payload
    parsed_msg = Message.model_validate(dumped)
    assert parsed_msg.message_id == "msg-1"
    assert parsed_msg.reference_task_ids == ["task-0"]

    artifact = Artifact(
        artifact_id="art-1",
        name="summary",
        description="Metric summary",
        parts=[Part(text="All green"), Part(data={"ok": True})],
    )
    art_wire = artifact.model_dump(by_alias=True, exclude_none=True)
    assert art_wire["artifactId"] == "art-1"
    assert "lastChunk" not in art_wire

    task = Task(
        id="task-1",
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED, message=msg),
        artifacts=[artifact],
        history=[msg],
        metadata={"calleeAgentId": "agent-beta", "callerAgentId": "agent-alpha"},
    )
    task_wire = task.to_wire_dict()
    assert task_wire["id"] == "task-1"
    assert task_wire["contextId"] == "ctx-1"
    assert task_wire["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "timestamp" in task_wire["status"]
    assert task_wire["artifacts"][0]["artifactId"] == "art-1"
    assert task_wire["metadata"]["calleeAgentId"] == "agent-beta"


def test_agent_card_and_skill_validation() -> None:
    with pytest.raises(ValidationError):
        AgentSkill(id="s1", name="Empty tags", description="Invalid", tags=[])

    from robothor.a2a.models import HTTPAuthSecurityScheme, SecurityRequirement, StringList

    card = AgentCard(
        name="Agent Beta",
        description="Handles structured analysis",
        version="1.0.0",
        provider=AgentProvider(organization="Example Org", url="https://example.com"),
        supported_interfaces=[
            AgentInterface(
                url="https://example.com/a2a/v1/agents/agent-beta",
                protocol_binding="HTTP+JSON",
                protocol_version="1.0",
                tenant="tenant-a",
            )
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        security_schemes={
            "bearerAuth": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="bearer", bearer_format="JWT"
                )
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearerAuth": StringList(list=[])})],
        skills=[
            AgentSkill(
                id="analyze",
                name="Analyze",
                description="Analyze input payload",
                tags=["analysis"],
                examples=["Analyze weekly latency"],
            )
        ],
    )
    wire = card.model_dump(by_alias=True, exclude_none=True)
    assert wire["supportedInterfaces"][0]["protocolBinding"] == "HTTP+JSON"
    assert wire["supportedInterfaces"][0]["protocolVersion"] == "1.0"
    assert "stateTransitionHistory" not in wire["capabilities"]
    assert wire["defaultInputModes"] == ["text/plain", "application/json"]
    assert wire["securitySchemes"]["bearerAuth"]["httpAuthSecurityScheme"]["bearerFormat"] == "JWT"
    assert wire["securityRequirements"][0]["schemes"]["bearerAuth"]["list"] == []
    assert wire["skills"][0]["tags"] == ["analysis"]


def test_request_and_streaming_event_models() -> None:
    req = SendMessageRequest.model_validate(
        {
            "tenant": "tenant-a",
            "message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "configuration": {"returnImmediately": True},
            "metadata": {"targetAgent": "agent-beta", "idempotencyKey": "idem-1"},
        }
    )
    assert req.tenant == "tenant-a"
    assert req.configuration.return_immediately is True
    assert req.metadata is not None
    assert req.metadata["targetAgent"] == "agent-beta"

    reply = ReplyTaskRequest.model_validate(
        {
            "message": {"role": "ROLE_USER", "parts": [{"text": "here is the detail"}]},
            "state": "TASK_STATE_WORKING",
        }
    )
    assert reply.state == TaskState.TASK_STATE_WORKING

    cancel = CancelTaskRequest(tenant="tenant-a", id="t-1", metadata={"reason": "caller aborted"})
    assert cancel.id == "t-1"

    status_ev = TaskStatusUpdateEvent(
        task_id="t-1",
        context_id="c-1",
        status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
    )
    status_wire = status_ev.model_dump(by_alias=True, exclude_none=True)
    assert status_wire["taskId"] == "t-1"
    assert "final" not in status_wire

    art_ev = TaskArtifactUpdateEvent(
        task_id="t-1",
        context_id="c-1",
        artifact=Artifact(artifact_id="a-1", parts=[Part(text="chunk")]),
        append=True,
        last_chunk=False,
    )
    ev_wire = art_ev.model_dump(by_alias=True, exclude_none=True)
    assert ev_wire["lastChunk"] is False
    assert ev_wire["append"] is True
    assert SendMessageConfiguration().return_immediately is False
