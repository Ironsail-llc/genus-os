"""The two outside systems the suite talks to, behind small async interfaces.

* :class:`GitHubClient` — pull requests, files, commits, compare, the
  review-requested search and the organisation-wide open pull-request
  search (GraphQL). HTTP through ``github_api._client`` and the
  vault-first token, the same path every GitHub tool uses.
* :class:`GwsChat` — Google Chat through the ``gws`` CLI wrapper
  (``robothor.engine.tools.handlers.gws.run_gws``): list the spaces the
  account is a member of, list a space's messages since a time, react, reply
  in a thread. No model is involved.

Tests replace both with fakes; nothing here is called from a test.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol
from urllib.parse import quote

__all__ = ["ORG_SEARCH_MAX_PAGES", "ChatClient", "GitHubClient", "GitHubPort", "GwsChat"]

#: Pages of 100 the organisation search follows: GitHub serves a search's
#: first 1,000 results. Sorted by update time, those are the most recently
#: active pull requests.
ORG_SEARCH_MAX_PAGES = 10

#: Pages of 100 read when listing one repository's open pull requests. The
#: intake looks up every followed pull request this listing leaves out, on
#: every run, so the cap must sit well above a busy repository's open count.
REPO_OPEN_MAX_PAGES = 10
_ORG_SEARCH_QUERY = """
query($q: String!, $after: String) {
  search(type: ISSUE, query: $q, first: 100, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number state isDraft title url createdAt headRefOid
        author { login }
        repository { nameWithOwner }
      }
    }
  }
}
"""


class GitHubPort(Protocol):
    async def list_open_prs(self, repo: str) -> list[dict[str, Any]]: ...
    async def list_org_open_prs(self, org: str) -> list[dict[str, Any]]: ...
    async def review_requested(self, login: str) -> list[tuple[str, int]]: ...
    async def get_pr(self, repo: str, number: int) -> dict[str, Any] | None: ...
    async def list_files(self, repo: str, number: int) -> list[dict[str, Any]]: ...
    async def list_commits(self, repo: str, number: int) -> list[dict[str, Any]]: ...
    async def compare_status(self, repo: str, base: str, head: str) -> str: ...


class ChatClient(Protocol):
    async def list_spaces(self) -> list[dict[str, Any]]: ...
    async def list_messages(self, space: str, since: str) -> list[dict[str, Any]]: ...
    async def react(self, message: str, emoji: str) -> bool: ...
    async def unreact(self, message: str, emoji: str, self_users: tuple[str, ...] = ()) -> bool: ...
    async def reply(self, space: str, thread: str, text: str) -> str: ...


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    """Read-only GitHub calls for the intake and the review tools."""

    def __init__(self, token: str) -> None:
        """``token`` is the calling tenant's: ``github_api._get_token(tenant_id)``."""
        from robothor.engine.tools.handlers import github_api

        self._api = github_api
        self._token = token
        if not self._token:
            raise GitHubError("GITHUB_TOKEN not configured")

    @property
    def _base(self) -> str:
        return str(self._api._GITHUB_API)

    def _headers(self) -> dict[str, str]:
        return dict(self._api._headers(self._token))

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        async with self._api._client(30.0) as client:
            resp = await client.get(f"{self._base}{path}", headers=self._headers(), params=params)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()

    async def _pages(self, path: str, params: dict[str, Any], max_pages: int) -> list[Any]:
        async with self._api._client(30.0) as client:
            return list(
                await self._api._paginate(
                    client, f"{self._base}{path}", self._headers(), params, max_pages=max_pages
                )
            )

    async def list_open_prs(self, repo: str) -> list[dict[str, Any]]:
        return await self._pages(
            f"/repos/{repo}/pulls",
            {"state": "open", "per_page": 100},
            max_pages=REPO_OPEN_MAX_PAGES,
        )

    async def list_org_open_prs(self, org: str) -> list[dict[str, Any]]:
        """Every open pull request (drafts included) in the organisation's
        non-archived repositories the token can read, newest update first,
        each in the REST shape :meth:`list_open_prs` returns (only the fields
        the intake reads). Past :data:`ORG_SEARCH_MAX_PAGES` pages the most
        recently updated are returned: a caller must not read a pull request's
        absence as closure. Raises on a GraphQL error (GitHub reports a
        node it will not resolve as one) or a missing result."""
        query = f"org:{org} is:pr is:open archived:false sort:updated-desc"
        out: list[dict[str, Any]] = []
        after: str | None = None
        async with self._api._client(30.0) as client:
            for _ in range(ORG_SEARCH_MAX_PAGES):
                data = await self._api._graphql(
                    client, self._headers(), _ORG_SEARCH_QUERY, {"q": query, "after": after}
                )
                search = data.get("search")
                if not isinstance(search, dict):
                    raise GitHubError(f"org search for {org} incomplete: no search result")
                out.extend(
                    _rest_pr(node)
                    for node in search.get("nodes") or []
                    if isinstance(node, dict) and node.get("number")
                )
                page = search.get("pageInfo") or {}
                after = str(page.get("endCursor") or "") if page.get("hasNextPage") else None
                if not after:
                    break
        return out

    async def review_requested(self, login: str) -> list[tuple[str, int]]:
        # user-review-requested: requests naming this login directly.
        # review-requested: also matches every team the login is in, which
        # queued months-old pull requests nobody had asked the bot to review.
        data = await self._get(
            "/search/issues",
            {"q": f"is:pr is:open archived:false user-review-requested:{login}", "per_page": 100},
        )
        out: list[tuple[str, int]] = []
        for item in (data or {}).get("items") or []:
            repo_url = str(item.get("repository_url") or "")
            if "/repos/" in repo_url and item.get("number"):
                out.append((repo_url.split("/repos/", 1)[1], int(item["number"])))
        return out

    async def get_pr(self, repo: str, number: int) -> dict[str, Any] | None:
        data = await self._get(f"/repos/{repo}/pulls/{number}")
        return data if isinstance(data, dict) else None

    async def list_files(self, repo: str, number: int) -> list[dict[str, Any]]:
        return await self._pages(f"/repos/{repo}/pulls/{number}/files", {"per_page": 100}, 30)

    async def list_commits(self, repo: str, number: int) -> list[dict[str, Any]]:
        return await self._pages(f"/repos/{repo}/pulls/{number}/commits", {"per_page": 100}, 3)

    async def list_reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        return await self._pages(f"/repos/{repo}/pulls/{number}/reviews", {"per_page": 100}, 3)

    async def list_review_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return await self._pages(f"/repos/{repo}/pulls/{number}/comments", {"per_page": 100}, 3)

    async def list_issue_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return await self._pages(f"/repos/{repo}/issues/{number}/comments", {"per_page": 100}, 3)

    async def list_checks(self, repo: str, sha: str) -> dict[str, Any]:
        """The commit's check runs and combined commit statuses (first page of each).

        A token without the Checks permission gets 403 on check runs; the
        Actions workflow jobs for the commit stand in for them then.
        """
        import httpx

        ref = quote(sha, safe="")
        try:
            data = await self._get(f"/repos/{repo}/commits/{ref}/check-runs", {"per_page": 100})
            runs = list((data or {}).get("check_runs") or [])
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 403:
                raise
            runs = await self._workflow_jobs(repo, sha)
        statuses = await self._get(f"/repos/{repo}/commits/{ref}/status", {"per_page": 100})
        return {"check_runs": runs, "statuses": (statuses or {}).get("statuses") or []}

    async def _workflow_jobs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        """Actions jobs for ``sha``, shaped like check runs (``Workflow / job`` names)."""
        data = await self._get(f"/repos/{repo}/actions/runs", {"head_sha": sha, "per_page": 50})
        out: list[dict[str, Any]] = []
        for run in (data or {}).get("workflow_runs") or []:
            jobs = await self._get(
                f"/repos/{repo}/actions/runs/{int(run['id'])}/jobs", {"per_page": 100}
            )
            out.extend(
                {
                    "name": f"{run.get('name') or 'workflow'} / {job.get('name') or 'job'}",
                    "status": job.get("status"),
                    "conclusion": job.get("conclusion"),
                    "started_at": job.get("started_at"),
                    "completed_at": job.get("completed_at"),
                }
                for job in (jobs or {}).get("jobs") or []
            )
        return out

    async def compare_status(self, repo: str, base: str, head: str) -> str:
        data = await self._get(
            f"/repos/{repo}/compare/{quote(base, safe='')}...{quote(head, safe='')}"
        )
        if data is None:
            return "missing"
        return str(data.get("status") or "")


def _rest_pr(node: dict[str, Any]) -> dict[str, Any]:
    """A GraphQL ``PullRequest`` node in the REST pull-request shape."""
    repo = str((node.get("repository") or {}).get("nameWithOwner") or "")
    return {
        "number": int(node["number"]),
        "state": str(node.get("state") or "").lower(),
        "draft": bool(node.get("isDraft")),
        "title": str(node.get("title") or ""),
        "user": {"login": str((node.get("author") or {}).get("login") or "")},
        "head": {"sha": str(node.get("headRefOid") or "")},
        "html_url": str(node.get("url") or ""),
        "created_at": str(node.get("createdAt") or ""),
        "base": {"repo": {"full_name": repo}},
    }


class GwsChat:
    """Google Chat through the gws CLI. Every call is a blocking subprocess, so threaded."""

    async def _run(self, args: list[str]) -> dict[str, Any]:
        from robothor.engine.tools.handlers.gws import run_gws

        result = await asyncio.to_thread(run_gws, args)
        return result if isinstance(result, dict) else {"output": result}

    async def list_spaces(self) -> list[dict[str, Any]]:
        """The named spaces (``spaceType`` ``SPACE``) the signed-in account is a
        member of; never a direct message or a group chat."""
        spaces: list[dict[str, Any]] = []
        token = ""
        for _ in range(20):
            params: dict[str, Any] = {"pageSize": 1000, "filter": 'spaceType = "SPACE"'}
            if token:
                params["pageToken"] = token
            data = await self._run(["chat", "spaces", "list", "--params", json.dumps(params)])
            if data.get("error"):
                raise RuntimeError(f"gws chat spaces list failed: {data['error']}")
            spaces.extend(
                s
                for s in data.get("spaces") or []
                if isinstance(s, dict) and s.get("name") and s.get("spaceType") == "SPACE"
            )
            token = str(data.get("nextPageToken") or "")
            if not token:
                break
        return spaces

    async def list_messages(self, space: str, since: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        token = ""
        for _ in range(10):
            params: dict[str, Any] = {
                "parent": space,
                "pageSize": 100,
                "filter": f'createTime > "{since}"',
                "orderBy": "createTime asc",
            }
            if token:
                params["pageToken"] = token
            data = await self._run(
                ["chat", "spaces", "messages", "list", "--params", json.dumps(params)]
            )
            if data.get("error"):
                raise RuntimeError(f"gws chat list failed: {data['error']}")
            messages.extend(m for m in data.get("messages") or [] if isinstance(m, dict))
            token = str(data.get("nextPageToken") or "")
            if not token:
                break
        return messages

    async def react(self, message: str, emoji: str) -> bool:
        if not emoji or not message:
            return False
        data = await self._run(
            [
                "chat",
                "spaces",
                "messages",
                "reactions",
                "create",
                "--params",
                json.dumps({"parent": message}),
                "--json",
                json.dumps({"emoji": {"unicode": emoji}}),
            ]
        )
        return not data.get("error")

    async def unreact(self, message: str, emoji: str, self_users: tuple[str, ...] = ()) -> bool:
        """Remove our ``emoji`` reaction from ``message``; True when one was removed.

        Lists the message's reactions with that emoji and deletes the ones by
        ``self_users`` (any, when none are configured: Chat lets a user delete
        only their own, so another person's is refused and left alone).
        """
        if not emoji or not message:
            return False
        safe = emoji.replace("\\", "").replace('"', "")
        data = await self._run(
            [
                "chat",
                "spaces",
                "messages",
                "reactions",
                "list",
                "--params",
                json.dumps({"parent": message, "filter": f'emoji.unicode = "{safe}"'}),
            ]
        )
        if data.get("error"):
            return False
        removed = False
        for reaction in data.get("reactions") or []:
            if not isinstance(reaction, dict) or not reaction.get("name"):
                continue
            user = str((reaction.get("user") or {}).get("name") or "")
            if self_users and user not in self_users:
                continue
            deleted = await self._run(
                [
                    "chat",
                    "spaces",
                    "messages",
                    "reactions",
                    "delete",
                    "--params",
                    json.dumps({"name": str(reaction["name"])}),
                ]
            )
            removed = removed or not deleted.get("error")
        return removed

    async def reply(self, space: str, thread: str, text: str) -> str:
        data = await self._run(
            [
                "chat",
                "spaces",
                "messages",
                "create",
                "--params",
                json.dumps({"parent": space, "messageReplyOption": "REPLY_MESSAGE_OR_FAIL"}),
                "--json",
                json.dumps({"text": text, "thread": {"name": thread}}),
            ]
        )
        if data.get("error"):
            raise RuntimeError(f"gws chat reply failed: {data['error']}")
        return str(data.get("name") or "")
