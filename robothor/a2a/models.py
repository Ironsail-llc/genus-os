"""A2A v1.0 ProtoJSON Pydantic v2 models and task state machine definitions.

Every wire model matches the official A2A v1.0 ProtoJSON specification
(validated against ``a2a-sdk>=1.0.0`` protobuf descriptors with
``ignore_unknown_fields=False``).
"""

from __future__ import annotations

import builtins
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel


class _A2AModel(BaseModel):
    """Base model using A2A v1.0 ProtoJSON camelCase wire aliases."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    def to_wire_dict(self) -> dict[str, Any]:
        """Serialize to A2A v1.0 ProtoJSON dict (camelCase keys, omit None)."""
        return self.model_dump(by_alias=True, exclude_none=True, mode="json")


class TaskState(StrEnum):
    """A2A v1.0 TaskState values (ProtoJSON SCREAMING_SNAKE_CASE)."""

    TASK_STATE_UNSPECIFIED = "TASK_STATE_UNSPECIFIED"
    TASK_STATE_SUBMITTED = "TASK_STATE_SUBMITTED"
    TASK_STATE_WORKING = "TASK_STATE_WORKING"
    TASK_STATE_INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
    TASK_STATE_AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"
    TASK_STATE_COMPLETED = "TASK_STATE_COMPLETED"
    TASK_STATE_FAILED = "TASK_STATE_FAILED"
    TASK_STATE_CANCELED = "TASK_STATE_CANCELED"
    TASK_STATE_REJECTED = "TASK_STATE_REJECTED"


TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {
        TaskState.TASK_STATE_COMPLETED,
        TaskState.TASK_STATE_FAILED,
        TaskState.TASK_STATE_CANCELED,
        TaskState.TASK_STATE_REJECTED,
    }
)

INTERRUPTED_STATES: frozenset[TaskState] = frozenset(
    {
        TaskState.TASK_STATE_INPUT_REQUIRED,
        TaskState.TASK_STATE_AUTH_REQUIRED,
    }
)

VALID_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.TASK_STATE_UNSPECIFIED: frozenset(
        {
            TaskState.TASK_STATE_SUBMITTED,
            TaskState.TASK_STATE_WORKING,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
            TaskState.TASK_STATE_REJECTED,
        }
    ),
    TaskState.TASK_STATE_SUBMITTED: frozenset(
        {
            TaskState.TASK_STATE_WORKING,
            TaskState.TASK_STATE_INPUT_REQUIRED,
            TaskState.TASK_STATE_AUTH_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
            TaskState.TASK_STATE_REJECTED,
        }
    ),
    TaskState.TASK_STATE_WORKING: frozenset(
        {
            TaskState.TASK_STATE_WORKING,
            TaskState.TASK_STATE_INPUT_REQUIRED,
            TaskState.TASK_STATE_AUTH_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
        }
    ),
    TaskState.TASK_STATE_INPUT_REQUIRED: frozenset(
        {
            TaskState.TASK_STATE_WORKING,
            TaskState.TASK_STATE_INPUT_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
            TaskState.TASK_STATE_REJECTED,
        }
    ),
    TaskState.TASK_STATE_AUTH_REQUIRED: frozenset(
        {
            TaskState.TASK_STATE_WORKING,
            TaskState.TASK_STATE_AUTH_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
            TaskState.TASK_STATE_REJECTED,
        }
    ),
    TaskState.TASK_STATE_COMPLETED: frozenset(),
    TaskState.TASK_STATE_FAILED: frozenset(),
    TaskState.TASK_STATE_CANCELED: frozenset(),
    TaskState.TASK_STATE_REJECTED: frozenset(),
}


class MessageRole(StrEnum):
    """A2A v1.0 message author role."""

    ROLE_USER = "ROLE_USER"
    ROLE_AGENT = "ROLE_AGENT"


class Part(_A2AModel):
    """A2A v1.0 implicit-member content part (no legacy ``kind`` discriminator)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    text: str | None = None
    data: Any | None = None
    url: str | None = None
    raw: str | None = None
    media_type: str | None = None
    filename: str | None = None
    metadata: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _require_content_member(self) -> Part:
        if self.text is None and self.data is None and self.url is None and self.raw is None:
            raise ValueError("Part requires at least one of: text, data, url, raw")
        return self


class Message(_A2AModel):
    """One turn in an A2A v1.0 task conversation."""

    message_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    role: MessageRole
    parts: list[Part] = Field(min_length=1)
    context_id: str | None = None
    task_id: str | None = None
    reference_task_ids: list[str] = Field(default_factory=list)
    extensions: list[str] | None = None
    metadata: dict[str, Any] | None = None


class Artifact(_A2AModel):
    """A structured deliverable produced by an A2A v1.0 task."""

    artifact_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str | None = None
    description: str | None = None
    parts: list[Part] = Field(min_length=1)
    extensions: list[str] | None = None
    metadata: dict[str, Any] | None = None


class TaskStatus(_A2AModel):
    """Current lifecycle state of an A2A v1.0 task."""

    state: TaskState
    message: Message | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Task(_A2AModel):
    """A2A v1.0 Task wire object.

    Platform routing attributes (caller/callee agent ids, correlation id, run id,
    direction, skill id, tenant id, hop count, call chain, CRM task link) are
    carried inside ``metadata`` so the wire payload remains strictly A2A v1.0
    compliant.
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    context_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    status: TaskStatus
    artifacts: list[Artifact] = Field(default_factory=list)
    history: list[Message] = Field(default_factory=list)
    metadata: dict[str, Any] | None = None


class AgentInterface(_A2AModel):
    """Network endpoint binding advertised on an AgentCard."""

    url: str
    protocol_binding: str = "HTTP+JSON"
    protocol_version: str = "1.0"
    tenant: str | None = None


class AgentCapabilities(_A2AModel):
    """A2A v1.0 AgentCapabilities (no v0.3 ``stateTransitionHistory``)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    streaming: bool = True
    push_notifications: bool = False
    extended_agent_card: bool | None = None
    extensions: list[dict[str, Any]] | None = None


class StringList(_A2AModel):
    """A2A v1.0 ProtoJSON StringList wrapper used inside SecurityRequirement."""

    list: builtins.list[str] = Field(default_factory=builtins.list)


class SecurityRequirement(_A2AModel):
    """A2A v1.0 SecurityRequirement referencing named security schemes."""

    schemes: dict[str, StringList] = Field(default_factory=dict)


class HTTPAuthSecurityScheme(_A2AModel):
    """HTTP authentication scheme (e.g. Bearer JWT) inside SecurityScheme."""

    scheme: str = "bearer"
    bearer_format: str | None = None
    description: str | None = None


class APIKeySecurityScheme(_A2AModel):
    """API key authentication scheme inside SecurityScheme."""

    name: str
    location: str = "header"
    description: str | None = None


class SecurityScheme(_A2AModel):
    """A2A v1.0 SecurityScheme oneof container."""

    http_auth_security_scheme: HTTPAuthSecurityScheme | None = None
    api_key_security_scheme: APIKeySecurityScheme | None = None


class AgentSkill(_A2AModel):
    """One discoverable capability advertised on an AgentCard."""

    id: str
    name: str
    description: str
    tags: list[str] = Field(min_length=1)
    input_modes: list[str] = Field(default_factory=lambda: ["text/plain", "application/json"])
    output_modes: list[str] = Field(default_factory=lambda: ["text/plain", "application/json"])
    examples: list[str] = Field(default_factory=list)
    security_requirements: list[SecurityRequirement] | None = None

    @field_validator("tags")
    @classmethod
    def _non_empty_tags(cls, value: list[str]) -> list[str]:
        cleaned = [t.strip() for t in value if isinstance(t, str) and t.strip()]
        if not cleaned:
            raise ValueError("AgentSkill.tags must contain at least one non-empty tag")
        return cleaned


class AgentProvider(_A2AModel):
    """Organization publishing an AgentCard."""

    organization: str
    url: str | None = None


class AgentCard(_A2AModel):
    """A2A v1.0 AgentCard discovery document."""

    name: str
    description: str
    version: str = "1.0.0"
    provider: AgentProvider | None = None
    documentation_url: str | None = None
    icon_url: str | None = None
    supported_interfaces: list[AgentInterface]
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    default_input_modes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json"]
    )
    default_output_modes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json"]
    )
    security_schemes: dict[str, SecurityScheme] = Field(default_factory=dict)
    security_requirements: list[SecurityRequirement] = Field(default_factory=list)
    skills: list[AgentSkill]
    signatures: list[dict[str, Any]] = Field(default_factory=list)


class SendMessageConfiguration(_A2AModel):
    """A2A v1.0 SendMessageConfiguration.

    ``return_immediately=False`` (the A2A v1.0 default) waits up to the server's
    bounded wait budget for completion or ``INPUT_REQUIRED``; ``True`` returns
    immediately after persisting the ``SUBMITTED`` task.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    accepted_output_modes: list[str] = Field(default_factory=list)
    task_push_notification_config: dict[str, Any] | None = None
    history_length: int | None = None
    return_immediately: bool = False


class SendMessageRequest(_A2AModel):
    """A2A v1.0 SendMessageRequest (strict spec fields only)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    tenant: str | None = None
    message: Message
    configuration: SendMessageConfiguration = Field(default_factory=SendMessageConfiguration)
    metadata: dict[str, Any] | None = None


class SendMessageResponse(_A2AModel):
    """A2A v1.0 SendMessageResponse oneof wrapper (``{"task": ...}`` or ``{"message": ...}``)."""

    task: Task | None = None
    message: Message | None = None


class ReplyTaskRequest(_A2AModel):
    """Request payload for ``POST /a2a/v1/tasks/{task_id}:reply``."""

    message: Message
    state: TaskState | None = None
    configuration: SendMessageConfiguration = Field(default_factory=SendMessageConfiguration)
    metadata: dict[str, Any] | None = None


class CancelTaskRequest(_A2AModel):
    """A2A v1.0 CancelTaskRequest."""

    tenant: str | None = None
    id: str | None = None
    metadata: dict[str, Any] | None = None


class TaskStatusUpdateEvent(_A2AModel):
    """A2A v1.0 TaskStatusUpdateEvent (no v0.3 ``final`` field)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    task_id: str
    context_id: str
    status: TaskStatus
    metadata: dict[str, Any] | None = None


class TaskArtifactUpdateEvent(_A2AModel):
    """A2A v1.0 TaskArtifactUpdateEvent."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    task_id: str
    context_id: str
    artifact: Artifact
    append: bool = False
    last_chunk: bool = True
    metadata: dict[str, Any] | None = None


class StreamResponse(_A2AModel):
    """A2A v1.0 SSE frame wrapper (``statusUpdate`` / ``artifactUpdate`` / ``task`` / ``message``)."""

    task: Task | None = None
    message: Message | None = None
    status_update: TaskStatusUpdateEvent | None = None
    artifact_update: TaskArtifactUpdateEvent | None = None
