"""A room plan retains the request writer through approval and interruption."""

import asyncio
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine import chat_rooms
from robothor.engine.chat import ChatSession, _evicted, _sessions
from robothor.engine.chat_delivery import deliver_plan_interruption
from robothor.engine.chat_restore import apply_restored_sessions
from robothor.engine.models import AgentRun, PlanState, RunStatus
from robothor.engine.runtime.current import active_context
from robothor.engine.tests.test_chat_rooms import (
    BOB,
    CAROL,
    TENANT,
    _as,
    _auth,
    _service,
    client,  # noqa: F401
    fake,  # noqa: F401
    mock_runner,  # noqa: F401
)


async def test_room_plan_keeps_writer_after_reload_and_other_person_approves(
    client,  # noqa: F811
    fake,  # noqa: F811
    mock_runner,  # noqa: F811
):
    room = fake.add()
    fake.share(room, BOB)
    fake.share(room, CAROL)
    mock_runner.execute = AsyncMock(
        side_effect=[
            AgentRun(status=RunStatus.COMPLETED, output_text="Check the list [PLAN_READY]"),
            AgentRun(status=RunStatus.COMPLETED, output_text="Done"),
        ]
    )
    with (
        patch("robothor.engine.chat.save_plan_state_async", new_callable=AsyncMock) as persist,
        patch("robothor.engine.chat_plan_claim.claim_plan", return_value=True),
        patch("robothor.engine.chat_plan_claim.clear_claim"),
    ):
        with _as(_auth(BOB)):
            started = await client.post(
                "/chat/plan/start", json={"room_id": room.id, "message": "Review the list"}
            )
        assert started.status_code == 200
        assert "event: plan" in started.text
        await asyncio.sleep(0)
        first = fake.store[(TENANT, room.session_key)][0]
        assert (first["author_user_id"], first["author_display_name"]) == (BOB, "Bob")
        saved = persist.await_args.args[1]
        assert saved["request_room_author"] == {"author_user_id": BOB, "author_display_name": "Bob"}
        assert BOB not in started.text
        _sessions.clear()
        apply_restored_sessions({room.session_key: {"plan_state": saved}})
        assert _sessions[room.session_key].active_plan is not None
        with _as(_auth(CAROL)):
            approved = await client.post(
                "/chat/plan/approve",
                json={"room_id": room.id, "plan_id": saved["plan_id"]},
            )
        assert approved.status_code == 200
        await asyncio.sleep(0)
        last = fake.store[(TENANT, room.session_key)][-2]
        assert last["content"] == "Review the list"
        assert (last["author_user_id"], last["author_display_name"]) == (BOB, "Bob")
        assert CAROL not in approved.text


async def test_interrupted_room_plan_uses_saved_writer_not_approver(fake):  # noqa: F811
    room = fake.add()
    fake.share(room, BOB)
    fake.share(room, CAROL)
    plan = PlanState(
        "plan",
        "Read the list",
        "Review the list",
        request_room_author={"author_user_id": BOB, "author_display_name": "Bob"},
    )
    restored = PlanState(**asdict(plan))
    session = ChatSession()
    context = SimpleNamespace(tenant_id=TENANT, principal_id=CAROL, request_id="request")
    token = active_context.set(context)
    try:

        async def saved(_target, saving):
            await saving

        with (
            patch(
                "robothor.engine.chat_delivery._saved_request",
                return_value={"run_id": "run", "text": "Stopped"},
            ),
            patch("robothor.engine.chat_plan_claim.finish_plan", new_callable=AsyncMock),
            patch("robothor.engine.chat_store.save_exchange_async", new_callable=AsyncMock) as save,
            patch.object(chat_rooms, "saved", side_effect=saved),
        ):
            await deliver_plan_interruption(
                asyncio.Queue(),
                session,
                _auth(CAROL),
                room.session_key,
                restored,
                asyncio.CancelledError(),
            )
            assert save.call_args.kwargs["user_extras"] == plan.request_room_author
            target = chat_rooms.ChatTarget(room.session_key, room)
            assert target.for_model(list(session.history))[0]["content"] == "[Bob] Review the list"
    finally:
        active_context.reset(token)


async def test_recovered_plan_json_omits_private_writer_marker():
    from datetime import UTC, datetime

    from robothor.engine.chat_plan_recovery import attach_plan

    room = SimpleNamespace(session_key="room-key")
    saved = asdict(
        PlanState(
            "plan",
            "Read the list",
            "Review the list",
            created_at=datetime.now(UTC).isoformat(),
            exploration_run_id="run",
            request_room_author={
                "author_user_id": BOB,
                "author_display_name": "Bob",
            },
        )
    )
    outcome = {"terminal": True, "state": "completed", "plan_exploration": True, "run_id": "run"}
    with patch("robothor.engine.chat_store.load_plan_state", return_value=saved):
        await attach_plan(outcome, None, "request", _auth(CAROL), room.session_key)
    assert outcome["plan"]["plan_id"] == "plan"
    assert "request_room_author" not in outcome["plan"]


@pytest.mark.parametrize("endpoint", ["/chat/plan/start", "/chat/send"])
async def test_room_keeps_service_sender_private_after_reload(
    client,  # noqa: F811
    fake,  # noqa: F811
    mock_runner,  # noqa: F811
    endpoint,
):
    room = fake.add()
    fake.share(room, BOB)
    writer = _service()
    mock_runner.execute = AsyncMock(
        return_value=AgentRun(status=RunStatus.COMPLETED, output_text="Check [PLAN_READY]")
    )
    with (
        _as(writer),
        patch("robothor.engine.chat.save_plan_state_async", new_callable=AsyncMock),
    ):
        response = await client.post(
            endpoint, json={"room_id": room.id, "message": "Review the list"}
        )
        assert response.status_code == 200
        await asyncio.sleep(0)

    stored = fake.store[(TENANT, room.session_key)][0]
    assert stored["sender_is_service"] is True
    assert stored["sender_user_id"] == writer.user_id
    params = {"room_id": room.id, "format": "json"}
    with _as(_auth(BOB)):
        immediate = await client.get("/chat/export", params=params)
        _sessions.clear()
        _evicted.add(room.session_key)
        try:
            with patch("robothor.engine.chat.load_session", side_effect=fake.load_session):
                reloaded = await client.get("/chat/export", params=params)
                history = await client.get("/chat/history", params={"room_id": room.id})
        finally:
            _evicted.discard(room.session_key)
    for result in (immediate, reloaded, history):
        assert result.status_code == 200
        assert "Review the list" in result.text
        assert writer.user_id not in result.text
        assert "sender_is_service" not in result.text
    assert "author_user_id" not in stored
