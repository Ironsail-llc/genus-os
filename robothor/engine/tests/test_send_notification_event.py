"""Tests for send_notification tool handler event bus parity."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers.crm import _send_notification


@pytest.mark.asyncio
async def test_send_notification_publishes_agent_stream_event(monkeypatch):
    monkeypatch.setattr(
        "robothor.crm.dal.send_notification",
        lambda **kw: "notif-123",
    )
    published: list[tuple] = []

    def fake_publish(stream, event_type, payload, **kwargs):
        published.append((stream, event_type, payload, kwargs))
        return "1-0"

    monkeypatch.setattr("robothor.events.bus.publish", fake_publish)

    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
    res = await _send_notification(
        {
            "toAgent": "agent-beta",
            "notificationType": "alert",
            "subject": "Task ready",
            "body": "Please review",
        },
        ctx,
    )

    assert res == {"id": "notif-123", "subject": "Task ready"}
    assert len(published) == 1
    stream, event_type, payload, kwargs = published[0]
    assert stream == "agent"
    assert event_type == "notification.sent"
    assert payload == {
        "notification_id": "notif-123",
        "from_agent": "agent-alpha",
        "to_agent": "agent-beta",
        "type": "alert",
        "tenant_id": "tenant-a",
    }
    assert kwargs["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_send_notification_skips_publish_when_dal_fails(monkeypatch):
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: None)
    publish_mock = MagicMock()
    monkeypatch.setattr("robothor.events.bus.publish", publish_mock)

    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
    res = await _send_notification(
        {"toAgent": "agent-beta", "notificationType": "info", "subject": "Hi"},
        ctx,
    )

    assert "error" in res
    publish_mock.assert_not_called()


@pytest.mark.asyncio
async def test_send_notification_succeeds_when_event_publish_fails(monkeypatch):
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-456")

    def broken_publish(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr("robothor.events.bus.publish", broken_publish)

    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
    res = await _send_notification(
        {"toAgent": "agent-beta", "notificationType": "info", "subject": "Hi"},
        ctx,
    )

    assert res == {"id": "notif-456", "subject": "Hi"}
