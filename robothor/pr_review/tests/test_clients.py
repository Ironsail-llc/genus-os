"""The GitHub client's review-request search asks for DIRECT requests only."""

from __future__ import annotations

from typing import Any

from robothor.pr_review.clients import GitHubClient


async def test_review_requested_matches_direct_requests_not_team_requests(monkeypatch):
    """Observed 2026-10-05: ``review-requested:<login>`` also matches a review
    requested from any team the login belongs to. The bot sits in an org team
    requested on many old pull requests, so the intake queued months-old
    reviews nobody had asked it for. ``user-review-requested:`` is the
    direct-request qualifier."""
    client = GitHubClient(token="test-token")
    seen: list[dict[str, Any]] = []

    async def fake_get(path: str, params: dict[str, Any] | None = None) -> Any:
        seen.append({"path": path, **(params or {})})
        return {
            "items": [{"repository_url": "https://api.github.com/repos/acme/widgets", "number": 7}]
        }

    monkeypatch.setattr(client, "_get", fake_get)
    assert await client.review_requested("review-bot") == [("acme/widgets", 7)]
    [call] = seen
    assert call["path"] == "/search/issues"
    terms = call["q"].split()
    assert "user-review-requested:review-bot" in terms
    assert not [t for t in terms if t.startswith("review-requested:")]
    assert {"is:pr", "is:open", "archived:false"} <= set(terms)


async def test_a_chat_reply_never_starts_a_new_top_level_thread(monkeypatch):
    """2026-10-08: replies aimed at a thread whose message was deleted were
    posted as new top-level messages (FALLBACK_TO_NEW_THREAD), cluttering the
    space. A reply goes in its thread or fails."""
    import json

    from robothor.pr_review.clients import GwsChat

    calls: list[list[str]] = []

    async def fake_run(self, args):
        calls.append(args)
        return {"name": "spaces/S/messages/x"}

    monkeypatch.setattr(GwsChat, "_run", fake_run)
    await GwsChat().reply("spaces/S", "spaces/S/threads/t1", "hi")
    params = json.loads(calls[0][calls[0].index("--params") + 1])
    assert params["messageReplyOption"] == "REPLY_MESSAGE_OR_FAIL"
    body = json.loads(calls[0][calls[0].index("--json") + 1])
    assert body["thread"] == {"name": "spaces/S/threads/t1"}


async def test_list_spaces_asks_for_named_spaces_and_follows_every_page(monkeypatch):
    """Only real spaces (``SPACE``): direct messages and group chats are never
    watched, even if the API returns one despite the filter."""
    import json

    from robothor.pr_review.clients import GwsChat

    calls: list[list[str]] = []
    pages = [
        {
            "spaces": [
                {"name": "spaces/AAAAexample1", "displayName": "One", "spaceType": "SPACE"},
                {"name": "spaces/AAAAdirect", "spaceType": "DIRECT_MESSAGE"},
            ],
            "nextPageToken": "page-2",
        },
        {
            "spaces": [
                {
                    "name": "spaces/AAAAexample2",
                    "displayName": "Two",
                    "spaceType": "SPACE",
                    "externalUserAllowed": True,
                },
                {"name": "spaces/AAAAgroup", "spaceType": "GROUP_CHAT"},
            ]
        },
    ]

    async def fake_run(self, args):
        calls.append(args)
        return pages[len(calls) - 1]

    monkeypatch.setattr(GwsChat, "_run", fake_run)
    spaces = await GwsChat().list_spaces()
    assert [(s["name"], s["displayName"]) for s in spaces] == [
        ("spaces/AAAAexample1", "One"),
        ("spaces/AAAAexample2", "Two"),
    ]
    assert len(calls) == 2
    assert calls[0][:3] == ["chat", "spaces", "list"]
    first = json.loads(calls[0][calls[0].index("--params") + 1])
    assert first["filter"] == 'spaceType = "SPACE"'
    assert "pageToken" not in first
    second = json.loads(calls[1][calls[1].index("--params") + 1])
    assert second["pageToken"] == "page-2"
    assert second["filter"] == 'spaceType = "SPACE"'


async def test_list_spaces_raises_on_an_error_payload(monkeypatch):
    import pytest

    from robothor.pr_review.clients import GwsChat

    async def fake_run(self, args):
        return {"error": "permission denied"}

    monkeypatch.setattr(GwsChat, "_run", fake_run)
    with pytest.raises(RuntimeError, match="permission denied"):
        await GwsChat().list_spaces()
