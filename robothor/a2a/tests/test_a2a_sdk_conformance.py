"""Strict A2A v1.0 wire conformance tests validated against official a2a-sdk>=1.0.0."""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from robothor.a2a.card import compile_agent_card
from robothor.a2a.models import (
    Artifact,
    CancelTaskRequest,
    Message,
    MessageRole,
    Part,
    SendMessageConfiguration,
    SendMessageRequest,
    SendMessageResponse,
    StreamResponse,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from robothor.engine.models import A2AConfig, A2ASkillConfig, AgentConfig

HAS_A2A_SDK = importlib.util.find_spec("a2a") is not None
REPO_ROOT = Path(__file__).resolve().parents[3]


def test_uv_lock_pins_a2a_sdk() -> None:
    lock_text = (REPO_ROOT / "uv.lock").read_text()
    assert 'name = "a2a-sdk"' in lock_text, (
        "a2a-sdk must be locked in uv.lock for frozen CI exports"
    )


def _parse_proto(wire: dict, proto_cls: type) -> None:
    """Validate *wire* strictly against an official a2a-sdk protobuf type."""
    from google.protobuf import json_format

    msg = proto_cls()
    json_format.ParseDict(wire, msg, ignore_unknown_fields=False)


def test_wire_payloads_omit_all_v03_legacy_and_nonspec_fields() -> None:
    cfg = AgentConfig(
        id="agent-beta",
        name="Agent Beta",
        description="Structured worker",
        department="operations",
        a2a=A2AConfig(
            exposed=True,
            skills=(
                A2ASkillConfig(
                    id="verify",
                    name="Verify",
                    description="Verify records",
                    tags=("ops",),
                ),
            ),
        ),
    )
    card_wire = compile_agent_card(cfg, "https://engine.example.com", "tenant-a").to_wire_dict()
    assert "stateTransitionHistory" not in card_wire.get("capabilities", {})
    assert "security" not in card_wire
    assert "securityRequirements" in card_wire
    assert (
        card_wire["supportedInterfaces"][0]["url"]
        == "https://engine.example.com/a2a/v1/agents/agent-beta"
    )

    req = SendMessageRequest(
        tenant="tenant-a",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="hello")]),
        configuration=SendMessageConfiguration(return_immediately=True),
        metadata={"targetAgent": "agent-beta"},
    )
    req_wire = req.to_wire_dict()
    assert "target" not in req_wire
    assert "blocking" not in req_wire["configuration"]
    assert "waitSeconds" not in req_wire["configuration"]
    assert req_wire["configuration"]["returnImmediately"] is True

    task = Task(
        id=str(uuid.uuid4()),
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED, timestamp=datetime.now(UTC)),
        artifacts=[Artifact(artifact_id="art-1", name="out", parts=[Part(text="ok")])],
        history=[Message(message_id="m-1", role=MessageRole.ROLE_USER, parts=[Part(text="hello")])],
    )
    send_resp_wire = SendMessageResponse(task=task).to_wire_dict()
    assert set(send_resp_wire.keys()) == {"task"}
    assert "append" not in send_resp_wire["task"]["artifacts"][0]
    assert "lastChunk" not in send_resp_wire["task"]["artifacts"][0]

    status_ev = TaskStatusUpdateEvent(
        task_id=task.id,
        context_id=task.context_id,
        status=task.status,
    )
    status_stream_wire = StreamResponse(status_update=status_ev).to_wire_dict()
    assert set(status_stream_wire.keys()) == {"statusUpdate"}
    assert "final" not in status_stream_wire["statusUpdate"]

    art_ev = TaskArtifactUpdateEvent(
        task_id=task.id,
        context_id=task.context_id,
        artifact=task.artifacts[0],
        append=False,
        last_chunk=True,
    )
    art_stream_wire = StreamResponse(artifact_update=art_ev).to_wire_dict()
    assert set(art_stream_wire.keys()) == {"artifactUpdate"}
    assert art_stream_wire["artifactUpdate"]["lastChunk"] is True


def test_wire_payloads_parse_strictly_with_official_a2a_sdk() -> None:
    if not HAS_A2A_SDK:
        if os.environ.get("CI"):
            pytest.fail("a2a-sdk is missing in CI — ensure uv.lock includes a2a-sdk in dev extra")
        pytest.skip("a2a-sdk not installed locally")
    import a2a.types as sdk

    cfg = AgentConfig(
        id="agent-beta",
        name="Agent Beta",
        description="Structured worker",
        department="operations",
        a2a=A2AConfig(
            exposed=True,
            skills=(
                A2ASkillConfig(
                    id="verify",
                    name="Verify",
                    description="Verify records",
                    tags=("ops",),
                    examples=("Verify batch 42",),
                ),
            ),
        ),
    )
    card = compile_agent_card(cfg, "https://engine.example.com", "tenant-a")
    _parse_proto(card.to_wire_dict(), sdk.AgentCard)

    msg = Message(
        message_id="msg-1",
        role=MessageRole.ROLE_USER,
        parts=[
            Part(text="Analyze metrics"),
            Part(data={"count": 3}, media_type="application/json"),
            Part(url="https://example.com/data.json", filename="data.json"),
        ],
        context_id="ctx-1",
        reference_task_ids=["task-0"],
    )
    _parse_proto(msg.to_wire_dict(), sdk.Message)

    req = SendMessageRequest(
        tenant="tenant-a",
        message=msg,
        configuration=SendMessageConfiguration(
            accepted_output_modes=["text/plain", "application/json"],
            return_immediately=False,
            history_length=10,
        ),
        metadata={"targetAgent": "agent-beta", "skillId": "verify"},
    )
    _parse_proto(req.to_wire_dict(), sdk.SendMessageRequest)

    artifact = Artifact(
        artifact_id="art-1",
        name="report",
        description="Verification summary",
        parts=[Part(text="All checks passed"), Part(data={"passed": True})],
    )
    _parse_proto(artifact.to_wire_dict(), sdk.Artifact)

    task = Task(
        id=str(uuid.uuid4()),
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED, timestamp=datetime.now(UTC)),
        artifacts=[artifact],
        history=[msg],
        metadata={"callerAgentId": "agent-alpha", "calleeAgentId": "agent-beta"},
    )
    _parse_proto(task.to_wire_dict(), sdk.Task)
    _parse_proto(SendMessageResponse(task=task).to_wire_dict(), sdk.SendMessageResponse)

    status_stream = StreamResponse(
        status_update=TaskStatusUpdateEvent(
            task_id=task.id,
            context_id=task.context_id,
            status=task.status,
        )
    )
    _parse_proto(status_stream.to_wire_dict(), sdk.StreamResponse)

    art_stream = StreamResponse(
        artifact_update=TaskArtifactUpdateEvent(
            task_id=task.id,
            context_id=task.context_id,
            artifact=artifact,
            append=False,
            last_chunk=True,
        )
    )
    _parse_proto(art_stream.to_wire_dict(), sdk.StreamResponse)

    cancel_req = CancelTaskRequest(tenant="tenant-a", id=task.id, metadata={"reason": "stop"})
    _parse_proto(cancel_req.to_wire_dict(), sdk.CancelTaskRequest)
