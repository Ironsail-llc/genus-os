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


# ── The organisation search ─────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeHttp:
    """Stands in for ``github_api._client``: answers each GraphQL POST with the
    next page and records the request bodies."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, timeout: float = 30.0) -> _FakeHttp:
        return self

    async def __aenter__(self) -> _FakeHttp:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResponse:
        assert url.endswith("/graphql")
        self.bodies.append(json)
        return _FakeResponse(self.pages[len(self.bodies) - 1])


def _node(number: int, repo: str, head: str, *, draft: bool = False) -> dict[str, Any]:
    return {
        "number": number,
        "state": "OPEN",
        "isDraft": draft,
        "title": f"Change {number}",
        "url": f"https://github.com/{repo}/pull/{number}",
        "createdAt": "2026-10-01T09:00:00Z",
        "headRefOid": head,
        "author": {"login": "alice"},
        "repository": {"nameWithOwner": repo},
    }


def _page(nodes: list[Any], end: str | None) -> dict[str, Any]:
    return {
        "data": {
            "search": {
                "issueCount": 3,
                "pageInfo": {"hasNextPage": end is not None, "endCursor": end},
                "nodes": nodes,
            }
        }
    }


async def test_org_search_lists_open_prs_across_pages_in_the_rest_shape(monkeypatch):
    client = GitHubClient(token="test-token")
    http = _FakeHttp(
        [
            _page([_node(7, "acme/widgets", "1" * 40), _node(3, "acme/gadgets", "2" * 40)], "c1"),
            _page([_node(9, "acme/widgets", "3" * 40, draft=True)], None),
        ]
    )
    monkeypatch.setattr(client._api, "_client", http)
    prs = await client.list_org_open_prs("acme")
    assert len(http.bodies) == 2
    terms = http.bodies[0]["variables"]["q"].split()
    assert {"org:acme", "is:pr", "is:open", "archived:false"} <= set(terms)
    assert "search(" in http.bodies[0]["query"] and "ISSUE" in http.bodies[0]["query"]
    assert http.bodies[0]["variables"].get("after") is None
    assert http.bodies[1]["variables"]["after"] == "c1"
    assert [(p["base"]["repo"]["full_name"], p["number"]) for p in prs] == [
        ("acme/widgets", 7),
        ("acme/gadgets", 3),
        ("acme/widgets", 9),
    ]
    first, _, draft = prs
    assert first["head"]["sha"] == "1" * 40
    assert first["state"] == "open" and first["draft"] is False
    assert first["user"]["login"] == "alice"
    assert first["html_url"] == "https://github.com/acme/widgets/pull/7"
    assert first["created_at"] == "2026-10-01T09:00:00Z"
    assert first["title"] == "Change 7"
    assert draft["draft"] is True


async def test_org_search_raises_on_graphql_errors(monkeypatch):
    import pytest

    client = GitHubClient(token="test-token")
    http = _FakeHttp([{"errors": [{"message": "rate limited"}], "data": None}])
    monkeypatch.setattr(client._api, "_client", http)
    with pytest.raises(Exception, match="rate limited"):
        await client.list_org_open_prs("acme")


async def test_org_search_past_its_page_cap_returns_the_newest(monkeypatch):
    """The search is capped (GitHub serves 1,000 results). Sorted by update
    time, the capped pages are the most recently active pull requests, and
    the intake never reads absence as closure, so they are returned rather
    than the organisation going unwatched."""
    client = GitHubClient(token="test-token")
    many = _FakeHttp([_page([_node(n, "acme/widgets", "1" * 40)], f"c{n}") for n in range(1, 21)])
    monkeypatch.setattr(client._api, "_client", many)
    prs = await client.list_org_open_prs("acme")
    assert len(many.bodies) == 10
    assert [pr["number"] for pr in prs] == list(range(1, 11))


async def test_org_search_skips_an_empty_node(monkeypatch):
    """A bare ``null`` node is skipped. (A node GitHub refuses to resolve comes
    with an ``errors`` entry, and that fails the search like any other error.)"""
    client = GitHubClient(token="test-token")
    holed = _FakeHttp([_page([_node(1, "acme/widgets", "1" * 40), None], None)])
    monkeypatch.setattr(client._api, "_client", holed)
    prs = await client.list_org_open_prs("acme")
    assert [pr["number"] for pr in prs] == [1]


async def test_open_listing_covers_a_repository_with_hundreds_of_open_prs(monkeypatch):
    """The intake reads a followed pull request's absence from this listing as
    "look it up": one extra call per missing row on every run. A listing that
    stops at 300 leaves every older open pull request of a busy repository
    missing forever, and those lookups exhaust the hourly quota."""
    client = GitHubClient(token="test-token")
    open_prs = [{"number": n} for n in range(1, 454)]

    async def fake_paginate(http, url, headers, params, max_pages=5):
        assert params["state"] == "open"
        return open_prs[: max_pages * int(params["per_page"])]

    monkeypatch.setattr(client._api, "_paginate", fake_paginate)
    listed = await client.list_open_prs("acme/widgets")
    assert len(listed) == 453
