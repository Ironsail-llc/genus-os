"""In-process fakes for GitHub, Google Chat and the CRM task sink."""

from __future__ import annotations

from typing import Any

from robothor.pr_review.tasks import ReviewTaskSpec, task_body

REPO = "acme/widgets"


def make_pr(
    number: int = 7,
    head: str = "a" * 40,
    *,
    repo: str = REPO,
    draft: bool = False,
    state: str = "open",
    author: str = "alice",
    labels: tuple[str, ...] = (),
    created_at: str = "2026-01-01T00:00:00Z",
) -> dict[str, Any]:
    return {
        "number": number,
        "state": state,
        "draft": draft,
        "title": f"Change {number}",
        "body": "",
        "user": {"login": author},
        "labels": [{"name": label} for label in labels],
        "head": {"sha": head, "ref": "feature"},
        "base": {"sha": "0" * 40, "ref": "main", "repo": {"full_name": repo}},
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "created_at": created_at,
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.prs: dict[tuple[str, int], dict[str, Any]] = {}
        self.files: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.commits: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.requested: list[tuple[str, int]] = []
        self.compare: dict[tuple[str, str], str] = {}
        self.fail_list: set[str] = set()
        self.thread_comments: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.reviews: dict[tuple[str, int], list[dict[str, Any]]] = {}
        #: Every repository ``list_open_prs`` was asked for, in call order.
        self.listed: list[str] = []
        #: Every organisation ``list_org_open_prs`` was asked for, in call order.
        self.org_calls: list[str] = []
        #: Organisations whose search raises.
        self.fail_orgs: set[str] = set()

    def add(self, pr: dict[str, Any], repo: str = REPO, files: list | None = None) -> None:
        self.prs[(repo, pr["number"])] = pr
        self.files[(repo, pr["number"])] = files or [
            {"filename": "src/a.py", "additions": 80, "deletions": 5, "patch": "@@ -1 +1 @@\n+x"}
        ]

    async def list_open_prs(self, repo: str) -> list[dict[str, Any]]:
        self.listed.append(repo)
        if repo in self.fail_list:
            raise RuntimeError("boom")
        return [p for (r, _), p in self.prs.items() if r == repo and p["state"] == "open"]

    async def list_org_open_prs(self, org: str) -> list[dict[str, Any]]:
        """Every open pull request (drafts too) in the organisation's repositories."""
        self.org_calls.append(org)
        if org in self.fail_orgs:
            raise RuntimeError("org search failed: boom")
        return [
            p
            for (r, _), p in self.prs.items()
            if r.split("/", 1)[0].lower() == org.lower() and p["state"] == "open"
        ]

    async def review_requested(self, login: str) -> list[tuple[str, int]]:
        return list(self.requested)

    async def get_pr(self, repo: str, number: int) -> dict[str, Any] | None:
        # GitHub resolves owner/repo case-insensitively.
        for (r, n), pr in self.prs.items():
            if n == number and r.lower() == repo.lower():
                return pr
        return None

    async def list_files(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.files.get((repo, number), [])

    async def list_commits(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.commits.get((repo, number), [])

    async def compare_status(self, repo: str, base: str, head: str) -> str:
        return self.compare.get((base, head), "ahead")

    async def list_review_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.thread_comments.get((repo, number), [])

    async def list_reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.reviews.get((repo, number), [])


class FakeChat:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.reactions: list[tuple[str, str]] = []
        self.unreactions: list[tuple[str, str]] = []
        self.replies: list[tuple[str, str, str]] = []
        self.list_calls: list[str] = []
        #: ``(space, since)`` for every message list, in call order.
        self.polled: list[tuple[str, str]] = []
        #: The spaces the signed-in account is a member of, as Chat lists them.
        self.spaces: list[dict[str, Any]] = []
        self.list_spaces_calls = 0
        self.fail_list_spaces = False
        #: Spaces whose message list raises.
        self.fail_spaces: set[str] = set()
        self._n = 0

    def post(
        self,
        text: str,
        *,
        sender: str = "users/alice",
        thread: str = "",
        reply: bool = False,
        time: str = "2026-10-05T10:00:00.000000Z",
        space: str = "spaces/AAAA",
        **extra: Any,
    ) -> dict[str, Any]:
        self._n += 1
        thread = thread or f"{space}/threads/t1"
        msg = {
            "name": f"{space}/messages/m{self._n}",
            "text": text,
            "sender": {"name": sender, "type": "HUMAN"},
            "thread": {"name": thread},
            "threadReply": reply,
            "createTime": time,
            **extra,
        }
        self.messages.append(msg)
        return msg

    def join(self, name: str, display_name: str = "", space_type: str = "SPACE") -> None:
        """Make the signed-in account a member of ``name``."""
        self.spaces.append(
            {"name": name, "displayName": display_name or name, "spaceType": space_type}
        )

    async def list_spaces(self) -> list[dict[str, Any]]:
        self.list_spaces_calls += 1
        if self.fail_list_spaces:
            raise RuntimeError("gws chat spaces list failed: boom")
        return [dict(s) for s in self.spaces]

    async def list_messages(self, space: str, since: str) -> list[dict[str, Any]]:
        self.list_calls.append(since)
        self.polled.append((space, since))
        if space in self.fail_spaces:
            raise RuntimeError("gws chat list failed: boom")
        return [
            m
            for m in self.messages
            if m["createTime"] > since and m["name"].startswith(f"{space}/")
        ]

    async def react(self, message: str, emoji: str) -> bool:
        self.reactions.append((message, emoji))
        return True

    async def unreact(self, message: str, emoji: str, self_users: tuple[str, ...] = ()) -> bool:
        self.unreactions.append((message, emoji))
        return True

    async def reply(self, space: str, thread: str, text: str) -> str:
        self.replies.append((space, thread, text))
        return f"{space}/messages/reply{len(self.replies)}"


class FakeTasks:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.by_key: dict[str, str] = {}
        self.reopened: list[str] = []
        self.closed: list[str] = []

    async def close(self, task_id: str, resolution: str) -> None:
        self.closed.append(task_id)

    async def reopen(self, task_id: str) -> None:
        self.reopened.append(task_id)

    async def create(self, spec: ReviewTaskSpec) -> str:
        if spec.dedup_value in self.by_key:
            return self.by_key[spec.dedup_value]
        task_id = f"task-{len(self.created) + 1}"
        self.by_key[spec.dedup_value] = task_id
        self.created.append(
            {"id": task_id, "title": spec.title, "body": task_body(spec), "spec": spec}
        )
        return task_id


def review_task(
    task_id: str, number: int, repo: str = REPO, status: str = "TODO"
) -> dict[str, Any]:
    """A CRM review task as the DAL returns it (only the fields the worker reads)."""
    return {
        "id": task_id,
        "status": status,
        "body": f"Review pull request {repo}#{number}.\n\nrepo: {repo}\nnumber: {number}\n",
    }


class FakeQueue:
    """The open pr-review tasks, oldest first, and what the worker did to them."""

    def __init__(self, tasks: list[dict[str, Any]] | None = None) -> None:
        self.tasks: list[dict[str, Any]] = list(tasks or [])
        self.started: list[str] = []
        self.resolved: dict[str, str] = {}

    async def list_open(self) -> list[dict[str, Any]]:
        return [t for t in self.tasks if t["id"] not in self.resolved]

    async def start(self, task_id: str) -> None:
        self.started.append(task_id)
        for t in self.tasks:
            if t["id"] == task_id:
                t["status"] = "IN_PROGRESS"

    async def resolve(self, task_id: str, resolution: str) -> None:
        self.resolved[task_id] = resolution
