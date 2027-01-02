"""Deterministic review intake: find pull requests that need a review, file one task each.

Run by the ``pr_review_intake`` tool from a cron workflow. No model is called
anywhere in here; every decision is a rule.

**Sources.**

1. GitHub — every open, non-draft pull request in the configured repositories
   (``watch_repos``), plus every pull request requesting the bot login's
   review, in any repository the token can read: someone asking for the
   review is the invitation, and the configured list only names what is
   watched proactively. With ``watch_repos`` off, a pull request someone asked
   for once (a review request, a Chat link, the operator) is still followed:
   its later pushes are re-reviewed without asking again, and one nobody
   asked about is never reviewed. A requested pull request the token cannot read is
   logged and listed under ``unreadable`` in the summary, never dropped
   silently. A
   pull request whose head differs from the head we last reviewed (and from the
   head a task was already filed for) gets a trigger.

   With ``watch_orgs``, every non-archived repository the token can read in
   those organisations is watched through one search per organisation
   (``exclude_repos`` dropped; a listed repository of a watched organisation
   is covered by the search, not listed again, unless the search failed; and
   with ``watch_repos`` it is reviewed as before, never baselined). The pull requests already
   open when an organisation is first searched successfully are **baselined**
   — saved with ``source="baseline"`` and ``queued_sha`` = their head, so they
   are inert until a push, a review request or a Chat link — and the
   organisation's cursor (``github:org:<org>``) records ``since``, ten minutes
   before that search. Afterwards a pull request with no row is reviewed when
   it was created at or after ``since`` and baselined otherwise (a repository
   transferred in or newly readable). A draft with no row from before
   ``since`` gets a row without ``queued_sha``, so it is reviewed once it is
   ready. A pull request requesting the bot's review is never baselined, and
   a request on a baselined one reviews it. A failed search baselines
   nothing and writes no cursor.
2. Google Chat — messages in the configured space since the stored cursor. A
   top-level message linking a pull request claims it (reaction) and triggers
   an initial review when the link is to a configured repository, to another
   repository of a configured repository's owner, or to a pull request already
   tracked (requested on GitHub or by the operator). A link to anyone else's
   project — an upstream fix mentioned in passing — is not a request. A thread
   reply from the person who posted the link is classified by
   :func:`classify_rereview`: a clear request (or the bare links again)
   triggers a re-review; an ambiguous one is answered in its thread — 'Want a
   re-review? Reply "re-review".' — and files nothing; a reviewer's status line
   ("#12: Approved") does nothing. In
   a thread that posted several pull requests, a reply naming some of them
   ("12 is ready for re-review") re-reviews only those. Every message is
   handled once; one that raises is recorded with its error and skipped —
   never retried forever.

   The spaces are the listed ones (``chat_space``), and with
   ``chat_all_spaces`` every named space the account is a member of (not
   direct messages or group chats, and not ``chat_exclude_spaces``). The
   account's spaces are listed at most every :data:`CHAT_DISCOVERY_TTL` and
   cached in the ``chat-spaces`` cursor; a failed listing uses the cache. A
   space that appears in a fresh listing starts at the lookback. Listed
   spaces are always polled first and keep their cursors; discovered spaces
   are polled until :data:`CHAT_PHASE_BUDGET_S` is spent (always at least
   one) and the rest start the next tick. A discovered space never takes over a pull request already
   answered in another space's thread.

**Dispatch.** Each pending trigger becomes at most ONE CRM task for the pull
request's current head, deduplicated by repo+number+sha, up to
``max_concurrent`` open review tasks. :func:`decide_review` decides full,
incremental or skip by SHA; :class:`DepthPolicy` skips lockfile-only and bot
changes. A trigger that arrives while a review is running is kept and
dispatched after that review is finalized. A Chat-posted pull request that is
closed, a draft or skipped gets a thread reply saying so.

**One writer.** A run holds the store's per-tenant intake lock; a concurrent
run returns ``{"skipped": "locked"}`` and changes nothing. Only the intake
dispatches: the pr-review-run workflow calls it with ``count_only`` to decide
whether to wake the agent.

**Retries.** A failed review (job failure, stale, posting error) is retried
on the same head after ``retry_cooldown_minutes``, at most
:data:`MAX_ATTEMPTS` times per head; a new head starts over.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from robothor.pr_review.classify import (
    MatchedPr,
    classify_rereview,
    extract_pr_refs,
    mentioned_numbers,
    message_search_text,
)
from robothor.pr_review.context import pending_replies
from robothor.pr_review.depth import Depth, DepthPolicy
from robothor.pr_review.posting import decide_review
from robothor.pr_review.store import ACTIVE_STATUSES, ASKED_SOURCES, PrReviewRow
from robothor.pr_review.tasks import ReviewTaskSpec

if TYPE_CHECKING:
    from robothor.pr_review.clients import ChatClient, GitHubPort
    from robothor.pr_review.config import ReviewerConfig
    from robothor.pr_review.store import PrReviewStore
    from robothor.pr_review.tasks import TaskSink

logger = logging.getLogger(__name__)

__all__ = [
    "CHAT_DISCOVERY_TTL",
    "CHAT_PHASE_BUDGET_S",
    "BASELINE_SOURCE",
    "CHAT_RESUME_SOURCE",
    "CHAT_SPACES_SOURCE",
    "MAX_ATTEMPTS",
    "ORG_SINCE_MARGIN",
    "Intake",
    "chat_targets",
    "is_baselined",
    "listed_chat_sources",
    "org_cursor_source",
    "parse_chat_time",
    "parse_org_cursor",
    "parse_pr_ref",
    "parse_space_cache",
]

#: Strongest first. A weaker trigger never replaces a stronger pending one.
_TRIGGER_RANK = {"initial": 4, "rereview": 3, "new_head": 2, "retry": 2, "": 0}
#: Failed review attempts on one head before the intake stops retrying it.
MAX_ATTEMPTS = 3
#: A review that was written but failed to post (GitHub 5xx) is re-posted, not
#: re-reviewed, so it costs nothing to retry soon. GitHub's 500s cleared within
#: minutes (2026-10-06/07); the hour a fresh review waits left PRs unreviewed.
POST_RETRY_COOLDOWN = timedelta(minutes=5)
#: How a prepare that failed before binding a job starts its row's ``error``.
#: Both are transient — two fetches of one clone racing, a busy worktree — so
#: they are retried on the short cooldown too.
CHECKOUT_FAILED = "checkout failed:"
START_FAILED = "claude_code_start failed:"
#: The ``error`` a draft PR's row carries while the author has not marked it
#: ready. Public because report.py classifies on it: a held draft waits on
#: its author, not on a worker, and must not count as queue latency.
DRAFT_HOLD_NOTE = "draft: waiting until it is ready for review"
#: Re-read this much before the cursor: Chat's createTime filter is strict and
#: clocks are not; per-message dedupe makes the overlap free.
_CURSOR_OVERLAP = timedelta(seconds=60)
_CHAT_SOURCE = "chat"
#: The cursor row holding the discovered spaces, as JSON:
#: ``{"at": <iso8601>, "spaces": [{"name", "displayName"}]}``.
CHAT_SPACES_SOURCE = "chat-spaces"
#: The cursor row naming the discovered space the next tick starts from, when
#: the last one ran out of time before polling them all.
CHAT_RESUME_SOURCE = "chat-spaces-next"
#: How long the discovered space list is used before it is listed again.
CHAT_DISCOVERY_TTL = timedelta(minutes=10)
#: Seconds the Chat half of one intake may spend. Listed spaces are always
#: polled; discovered spaces past the budget wait for the next tick.
CHAT_PHASE_BUDGET_S = 90.0
#: ``PrReviewRow.source`` of a pull request recorded, not reviewed, because
#: it was already open when its organisation was first watched.
BASELINE_SOURCE = "baseline"
#: An organisation's ``since`` sits this far before its first completed
#: search, so a pull request opened while that search ran is still reviewed.
ORG_SINCE_MARGIN = timedelta(minutes=10)
_ERROR_MAX = 500
#: Thread replies, in the wording of the review bot teams already know.
NO_CHANGES_REPLY = "No changes?"
IN_PROGRESS_REPLY = (
    "A review is already running for this PR. I'll check for newer commits once it's posted."
)
#: The answer to a reply the keyword check cannot read as a request ("not
#: fixed yet", a question). No model decides it, and it is never dropped silently.
ASK_REPLY = 'Want a re-review? Reply "re-review".'
#: ``error`` of a row the operator closed with ``action="skip"``: a closed row
#: is otherwise reopened when a poll finds its pull request open again.
OPERATOR_SKIP_NOTE = "stopped by the operator (pr_review_intake action=skip)"
#: Coding-job statuses after which nothing more happens unless a run finalizes.
_TERMINAL_JOB_STATUSES = frozenset({"done", "failed", "cancelled"})
#: How long a finished job may wait for the run that started it before the
#: review counts as orphaned. That run finalizes within a step of its
#: ``claude_code_wait`` returning, so this only ever catches a run that died.
ORPHAN_GRACE = timedelta(minutes=10)
#: ``job_id -> (status, finished_at)``, or None for a job that is not found.
JobStateLookup = Callable[[str], Awaitable[tuple[str, datetime | None] | None]]
_SHORTHAND_RE = re.compile(r"^\s*([\w.-]+/[\w.-]+)\s*#\s*(\d+)\s*$")


def parse_pr_ref(text: str) -> tuple[str, int] | None:
    """``owner/repo#N`` or a github.com pull-request URL, as ``(repo, number)``."""
    m = _SHORTHAND_RE.match(text or "")
    if m:
        return m.group(1), int(m.group(2))
    refs = extract_pr_refs(text or "")
    if len(refs) == 1:
        return f"{refs[0].owner}/{refs[0].repo}", refs[0].number
    return None


def parse_chat_time(value: str) -> datetime | None:
    """RFC 3339 from Google Chat (``...Z``, up to nanoseconds) as an aware datetime."""
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, _, rest = text.partition(".")
        digits = "".join(ch for ch in rest if ch.isdigit())
        tz = rest[len(digits) :]
        text = f"{head}.{digits[:6]}{tz}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _format_chat_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def listed_chat_sources(cfg: ReviewerConfig) -> list[tuple[str, str]]:
    """The listed spaces in order, each with its cursor source. The first
    keeps the cursor it always had (``chat``), so adding a space never
    replays the existing one."""
    return [
        (space, _CHAT_SOURCE if n == 0 else f"chat:{space}")
        for n, space in enumerate(cfg.chat_spaces)
    ]


def chat_targets(cfg: ReviewerConfig, discovered: list[str]) -> list[tuple[str, str, bool]]:
    """``(space, cursor source, listed)`` for every watched space: the listed
    spaces first, in order, then (with ``chat_all_spaces``) the ``discovered``
    ones that are neither listed nor excluded, each on its own cursor."""
    targets = [(space, source, True) for space, source in listed_chat_sources(cfg)]
    if not cfg.chat_all_spaces:
        return targets
    skip = {space for space, _, _ in targets} | set(cfg.chat_exclude_spaces)
    targets += [(space, f"chat:{space}", False) for space in discovered if space not in skip]
    return targets


def parse_space_cache(text: str) -> dict[str, Any] | None:
    """The discovered-space cache as ``{"at": datetime | None, "spaces": [...]}``,
    or None when there is none (or it cannot be read)."""
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    spaces = [
        {"name": str(s["name"]), "displayName": str(s.get("displayName") or "")}
        for s in data.get("spaces") or []
        if isinstance(s, dict) and s.get("name")
    ]
    try:
        at: datetime | None = datetime.fromisoformat(str(data.get("at") or ""))
    except ValueError:
        at = None
    if at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return {"at": at, "spaces": spaces}


def org_cursor_source(org: str) -> str:
    """The cursor row of a watched organisation."""
    return f"github:org:{org.lower()}"


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_org_cursor(text: str) -> dict[str, Any] | None:
    """An organisation cursor as ``{"since", "polled_at"}`` (datetimes or
    None), ``"repos"`` and ``"open_prs"``; None when there is none."""
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return {
        "since": _parse_time(data.get("since")),
        "polled_at": _parse_time(data.get("polled_at")),
        "repos": [str(r) for r in data.get("repos") or []],
        "open_prs": int(data.get("open_prs") or 0),
    }


def _full_name(pr: dict[str, Any], fallback: str) -> str:
    """The pull request's repository in GitHub's own casing, else ``fallback``."""
    name = str(((pr.get("base") or {}).get("repo") or {}).get("full_name") or "")
    return name if "/" in name else fallback


def is_baselined(row: PrReviewRow) -> bool:
    """A baselined row still waiting: never reviewed, nothing queued."""
    return (
        row.source == BASELINE_SOURCE
        and not row.last_reviewed_sha
        and not row.pending_trigger
        and row.status not in ACTIVE_STATUSES
    )


def _thread_space(row: PrReviewRow) -> str:
    """The space a row's Chat thread is in."""
    return row.chat_space or row.chat_thread.split("/threads/", 1)[0]


def trigger_is_retry(row: PrReviewRow) -> bool:
    return row.pending_trigger == "retry"


async def replies_pending(
    github: Any, row: PrReviewRow, *, peer_logins: tuple[str, ...] = ()
) -> bool:
    """Whether someone answered one of the row's findings on GitHub and we
    have not replied yet. False when it cannot tell (no port, an error)."""
    ids = [i.get("comment_id") for i in row.last_review.get("issues") or []]
    method = getattr(github, "list_review_comments", None)
    if method is None or not any(isinstance(i, int) for i in ids):
        return False
    try:
        comments = await method(row.repo, row.number)
    except Exception as exc:  # noqa: BLE001 - a missed reply waits for the next look
        logger.info("pr_review: review comments for %s failed: %s", row.key, exc)
        return False
    return bool(pending_replies(comments or [], ids, exclude_logins=peer_logins))


def post_only(row: PrReviewRow) -> bool:
    """Whether a failed row holds a written review that only failed to post."""
    pending = row.last_review.get("pending") or {}
    return bool(row.job_id) and pending.get("job_id") == row.job_id


def quick_retry(row: PrReviewRow) -> bool:
    """Whether a failed row is retried on the short cooldown: a written review
    that only failed to post, or a prepare that failed for a passing reason."""
    return post_only(row) or row.error.startswith((CHECKOUT_FAILED, START_FAILED))


def _raise_trigger(row: PrReviewRow, trigger: str, now: datetime | None = None) -> bool:
    if _TRIGGER_RANK[trigger] <= _TRIGGER_RANK.get(row.pending_trigger, 0):
        return False
    if not row.pending_trigger and not (trigger == "retry" and row.requested_at):
        # The request's place in the queue: a stronger trigger on a row that
        # is already waiting, or any later touch, keeps it. A retry is the
        # same unanswered request, so it keeps its time too.
        row.requested_at = now or datetime.now(UTC)
    row.pending_trigger = trigger
    row.trigger_text = ""
    if row.status in ACTIVE_STATUSES:
        row.followup = True
    return True


class Intake:
    def __init__(
        self,
        cfg: ReviewerConfig,
        store: PrReviewStore,
        tenant_id: str,
        *,
        tasks: TaskSink,
        github: GitHubPort | None = None,
        chat: ChatClient | None = None,
        now: datetime | None = None,
        depth_policy: DepthPolicy | None = None,
        job_state: JobStateLookup | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.job_state = job_state
        #: Seconds, for the Chat time budget only (``time.monotonic``).
        self.clock = clock or time.monotonic
        self.cfg = cfg
        self.store = store
        self.tenant_id = tenant_id
        self.tasks = tasks
        self.github = github
        self.chat = chat
        self.now = now or datetime.now(UTC)
        self.depth_policy = depth_policy or DepthPolicy(skip_labels=cfg.skip_labels)
        self.summary: dict[str, Any] = {
            "discovered": 0,
            "chat_messages": 0,
            "chat_errors": 0,
            "chat_spaces_deferred": 0,
            "triggers": 0,
            "tasks_created": 0,
            "deferred": 0,
            "skipped": 0,
            "closed": 0,
            "no_new_commits": 0,
            "stale": 0,
            "retries": 0,
            "baselined": 0,
            "errors": [],
            "unreadable": [],
        }

    def _error(self, where: str, exc: BaseException | str) -> None:
        msg = f"{where}: {exc}"[:_ERROR_MAX]
        logger.warning("pr_review intake %s", msg)
        self.summary["errors"].append(msg)

    def _unreadable(self, repo: str, number: int) -> None:
        """A requested pull request GitHub would not show: say so, once per intake."""
        ref = f"{repo}#{number}"
        if ref in self.summary["unreadable"]:
            return
        logger.warning(
            "pr_review intake: %s was requested but GitHub returned nothing "
            "(not found, or the token cannot read it); not reviewing it",
            ref,
        )
        self.summary["unreadable"].append(ref)

    async def _lookup(self, repo: str, number: int) -> tuple[str, dict[str, Any] | None]:
        """``(repo, pull request)``: the repo in its configured casing when
        listed, else in GitHub's own casing (``base.repo.full_name``), so the
        row and the clone directory never follow how someone typed it."""
        assert self.github is not None
        found = await self.github.get_pr(repo, number)
        configured = self.cfg.configured_repo(repo)
        if configured is not None:
            return configured, found
        base_repo = ((found or {}).get("base") or {}).get("repo") or {}
        full_name = str(base_repo.get("full_name") or "")
        return (full_name if "/" in full_name else repo), found

    def _new_row(self, repo: str, number: int, source: str) -> PrReviewRow:
        return PrReviewRow(
            tenant_id=self.tenant_id,
            repo=repo,
            number=number,
            url=f"https://github.com/{repo}/pull/{number}",
            source=source,
        )

    async def run(self, *, poll: bool = True, count_only: bool = False) -> dict[str, Any]:
        if count_only:
            return await self._counts()
        async with self.store.intake_lock(self.tenant_id) as held:
            if not held:
                return {"skipped": "locked"}
            if poll:
                if self.github is None and (
                    self.cfg.repos or self.cfg.bot_login or self.cfg.watch_orgs
                ):
                    self._error("github", "GITHUB_TOKEN not configured")
                elif self.github is not None:
                    await self._poll_github()
                if self.chat is not None:
                    await self._poll_chat_spaces()
                if self.github is not None and self.now.minute % 10 < 2:
                    await self._poll_replies()
            await self._expire_stale()
            await self._reopen_resumable()
            await self._retry_failed()
            if self.github is not None:
                await self._dispatch()
            return await self._counts()

    async def request(self, pr: str) -> dict[str, Any]:
        """Queue one pull request on demand (``pr_review_intake(pr=...)``).

        For the operator asking an agent for a review: no Chat thread, so the
        result goes to the caller and the Telegram digest. A pull request
        already reviewed at its current head is reported, not reviewed again;
        asking again later reports the finished review.
        """
        parsed = parse_pr_ref(pr)
        if parsed is None:
            return {"error": f"not a pull request: {pr!r} (use a URL or owner/repo#N)"}
        repo, number = parsed
        if self.github is None:
            return {"error": "GITHUB_TOKEN not configured"}
        async with self.store.intake_lock(self.tenant_id) as held:
            if not held:
                return {"skipped": "locked", "note": "an intake run is in progress; ask again"}
            # Any repository the token can read: the operator asking is the request.
            configured, found = await self._lookup(repo, number)
            if found is None:
                self._unreadable(repo, number)
                return {
                    "error": f"{repo}#{number} not found on GitHub, or the token cannot read it"
                }
            row = await self.store.get(self.tenant_id, configured, number)
            if row is None:
                row = self._new_row(configured, number, "operator")
                self.summary["discovered"] += 1
            head = str((found.get("head") or {}).get("sha") or "")
            note = ""
            if row.status in ACTIVE_STATUSES:
                note = "a review of this pull request is already queued or running"
            elif head and head == row.last_reviewed_sha:
                note = "no new commits since the last review; reporting it"
            else:
                if row.status == "closed":
                    row.status = "pending"
                    if row.error == OPERATOR_SKIP_NOTE:
                        row.error = ""  # an explicit request lifts the operator's skip
                if not row.chat_thread:
                    row.source = "operator"  # no thread to answer in: the digest reports it
                _raise_trigger(row, "rereview" if row.last_reviewed_sha else "initial", self.now)
                await self.store.save(row)
                await self._dispatch()
            row = await self.store.get(self.tenant_id, configured, number) or row
            await self._counts()
            self.summary["requested"] = {
                "pr": row.key,
                "status": row.status,
                "head_sha": head,
                "task_id": row.task_id,
                "review_url": str(row.last_review.get("url") or ""),
                "verdict": str(row.last_review.get("verdict") or ""),
                "error": row.error,
                "note": note
                or (
                    "queued: the pr-reviewer agent reviews it shortly; call again with "
                    "the same pr for the review_url"
                    if row.status == "queued"
                    else ""
                ),
            }
            return self.summary

    async def _counts(self) -> dict[str, Any]:
        active = await self.store.list_active(self.tenant_id)
        pending = await self.store.list_pending(self.tenant_id)
        resumable = await self._resumable(active)
        self.summary["open_tasks"] = len(active)
        # Every task the review worker has to take — the run workflow's wake
        # condition. A review in flight counts too: its task is IN_PROGRESS,
        # and when the run attending it ended (its deadline, a restart) the
        # next tick's worker resumes it at once instead of after the job ends
        # plus ORPHAN_GRACE. A run still attending it makes the new one return
        # skipped: running, so nothing is reviewed twice.
        in_flight = sum(1 for r in active if r.status in ("reviewing", "posting"))
        self.summary["in_flight_tasks"] = in_flight
        self.summary["queued_tasks"] = sum(1 for r in active if r.status == "queued") + in_flight
        self.summary["resumable_tasks"] = len(resumable)
        self.summary["pending"] = len(pending)
        return self.summary

    async def _resumable(self, active: list[PrReviewRow]) -> list[PrReviewRow]:
        """Reviews whose run died after prepare: the row is ``reviewing``, its
        bound job ended more than :data:`ORPHAN_GRACE` ago, and nothing has
        finalized it. ``pr_review_prepare`` hands such a review its bound job
        again, so the next run finalizes it instead of starting another."""
        if self.job_state is None:
            return []
        found: list[PrReviewRow] = []
        for row in active:
            if row.status != "reviewing" or not row.job_id:
                continue
            try:
                state = await self.job_state(row.job_id)
            except Exception as exc:  # noqa: BLE001 - one lookup never stops the intake
                self._error(f"job {row.job_id}", exc)
                continue
            if state is None:
                continue
            status, finished_at = state
            if status in _TERMINAL_JOB_STATUSES and (
                finished_at is None or finished_at <= self.now - ORPHAN_GRACE
            ):
                found.append(row)
        return found

    async def _reopen_resumable(self) -> None:
        """Put an orphaned review's task back to TODO, so any run — whatever
        status its instructions list — picks it up again."""
        reopen = getattr(self.tasks, "reopen", None)
        if reopen is None:
            return
        for row in await self._resumable(await self.store.list_active(self.tenant_id)):
            if not row.task_id:
                continue
            try:
                await reopen(row.task_id)
            except Exception as exc:  # noqa: BLE001 - the count still wakes the agent
                self._error(f"reopen {row.key}", exc)

    # ── GitHub ──────────────────────────────────────────────────────

    async def _poll_github(self) -> None:
        assert self.github is not None
        candidates: dict[tuple[str, int], tuple[str, str, dict[str, Any] | None]] = {}
        # Pull requests found through an organisation: key -> the org's
        # ``since`` (None on its first completed search).
        org_since: dict[tuple[str, int], datetime | None] = {}
        searched: dict[str, tuple[dict[str, Any] | None, list[str], int]] = {}
        # Owners whose search completed. A listed repository of any other
        # watched organisation falls back to its own listing below.
        searched_owners: set[str] = set()
        for org in self.cfg.watch_orgs:
            try:
                prs = await self.github.list_org_open_prs(org)
            except Exception as exc:  # noqa: BLE001 - one org must not stop the others
                self._error(f"github org {org}", exc)
                continue
            cursor = parse_org_cursor(
                await self.store.get_cursor(self.tenant_id, org_cursor_source(org))
            )
            since = cursor["since"] if cursor else None
            repos: list[str] = []
            kept = 0
            for listed in prs:
                name = str(((listed.get("base") or {}).get("repo") or {}).get("full_name") or "")
                if "/" not in name or not listed.get("number") or self.cfg.excludes_repo(name):
                    continue
                repo = self.cfg.configured_repo(name) or name
                if repo not in repos:
                    repos.append(repo)
                kept += 1
                key = (repo.lower(), int(listed["number"]))
                candidates[key] = (repo, "github", listed)
                # A listed repository that is watched in its own right was
                # watched before its organisation was: never baselined.
                if not (self.cfg.watch_repos and self.cfg.allows_repo(repo)):
                    org_since[key] = since
            searched[org] = (cursor, repos, kept)
            searched_owners.add(org.lower())
        if self.cfg.watch_repos:
            for repo in self.cfg.repos:
                if repo.split("/", 1)[0].lower() in searched_owners and not self.cfg.excludes_repo(
                    repo
                ):
                    continue  # its organisation's search covered it
                try:
                    prs = await self.github.list_open_prs(repo)
                except Exception as exc:  # noqa: BLE001 - one repo must not stop the others
                    self._error(f"github list {repo}", exc)
                    continue
                for listed in prs:
                    if listed.get("number"):
                        key = (repo.lower(), int(listed["number"]))
                        candidates[key] = (repo, "github", listed)
        # Listed first: a request for a pull request of a repository this
        # lists anyway is answered from the listing, not looked up.
        listed_open = {} if self.cfg.watch_repos else await self._add_followed(candidates)
        requested_keys: set[tuple[str, int]] = set()
        if self.cfg.bot_login:
            try:
                requested = await self.github.review_requested(self.cfg.bot_login)
            except Exception as exc:  # noqa: BLE001
                self._error("github review-requested search", exc)
                requested = []
            # Asking the bot for its review is the invitation, in any
            # repository: the configured list is only what is watched.
            for repo, number in requested:
                requested_keys.add((repo.lower(), number))
                if (repo.lower(), number) in candidates:
                    continue
                in_listing = listed_open.get(repo.lower(), {}).get(number)
                if in_listing is not None:
                    candidates[(repo.lower(), number)] = (
                        self.cfg.configured_repo(repo) or _full_name(in_listing, repo),
                        "review_request",
                        in_listing,
                    )
                    continue
                try:
                    canonical, found = await self._lookup(repo, number)
                except Exception as exc:  # noqa: BLE001
                    self._error(f"github get {repo}#{number}", exc)
                    continue
                if found is None:
                    self._unreadable(repo, number)
                    continue
                requested_keys.add((canonical.lower(), number))
                candidates[(canonical.lower(), number)] = (canonical, "review_request", found)
        for key, (repo, source, pr) in candidates.items():
            number = key[1]
            if not pr or str(pr.get("state") or "open") != "open":
                continue
            head = str((pr.get("head") or {}).get("sha") or "")
            if pr.get("draft"):
                if key in org_since and head:
                    await self._note_org_draft(repo, number, pr, org_since[key])
                continue
            if not head:
                continue
            asked = key in requested_keys
            row = await self.store.get(self.tenant_id, repo, number)
            if row is None:
                if key in org_since:
                    if not asked and self._predates(pr, org_since[key]):
                        await self._baseline(repo, number, pr)
                        continue
                    if asked:
                        source = "review_request"
                row = self._new_row(repo, number, source)
                self.summary["discovered"] += 1
            # Asking for the bot's review lifts a baseline.
            lift = asked and is_baselined(row)
            if lift:
                row.source = "review_request"
            if row.status == "closed":
                if row.error == OPERATOR_SKIP_NOTE:
                    continue  # the operator stopped reviews of this pull request
                row.status = "pending"
            if asked and row.source not in ASKED_SOURCES:
                row.source = "review_request"  # found by the watch, now asked for
            row.head_sha = head
            row.title = str(pr.get("title") or row.title)
            row.author = str((pr.get("user") or {}).get("login") or row.author)
            row.url = str(pr.get("html_url") or row.url)
            if lift or (head != row.last_reviewed_sha and head != row.queued_sha):
                trigger = "new_head" if row.last_reviewed_sha else "initial"
                if _raise_trigger(row, trigger, self.now):
                    self.summary["triggers"] += 1
            await self.store.save(row)
        # After the rows, so a run that dies in between only baselines again.
        for org, (cursor, repos, kept) in searched.items():
            since = (cursor or {}).get("since") or self.now - ORG_SINCE_MARGIN
            await self.store.set_cursor(
                self.tenant_id,
                org_cursor_source(org),
                json.dumps(
                    {
                        "since": since.isoformat(),
                        "polled_at": self.now.isoformat(),
                        "repos": repos,
                        "open_prs": kept,
                    }
                ),
            )

    @staticmethod
    def _predates(pr: dict[str, Any], since: datetime | None) -> bool:
        """Whether an organisation's pull request was open before its watch
        started: always on the first search (``since`` None), and when its
        creation time cannot be read."""
        created = _parse_time(pr.get("created_at"))
        return since is None or created is None or created < since

    async def _baseline(
        self, repo: str, number: int, pr: dict[str, Any], *, queued: bool = True
    ) -> None:
        """Record an already-open pull request without reviewing it. Its head
        counts as queued, so only a push (or a request) triggers a review;
        a draft's does not (``queued=False``), so it is reviewed once ready."""
        row = self._new_row(repo, number, BASELINE_SOURCE)
        row.head_sha = str((pr.get("head") or {}).get("sha") or "")
        row.queued_sha = row.head_sha if queued else ""
        row.title = str(pr.get("title") or "")
        row.author = str((pr.get("user") or {}).get("login") or "")
        row.url = str(pr.get("html_url") or row.url)
        await self.store.save(row)
        self.summary["baselined"] += 1

    async def _note_org_draft(
        self, repo: str, number: int, pr: dict[str, Any], since: datetime | None
    ) -> None:
        """A draft from before the watch started gets a row with no queued
        head, so it is reviewed once it is ready (a later one needs none: it
        is reviewed by its creation time)."""
        if self._predates(pr, since) and await self.store.get(self.tenant_id, repo, number) is None:
            await self._baseline(repo, number, pr, queued=False)

    async def _add_followed(
        self, candidates: dict[tuple[str, int], tuple[str, str, dict[str, Any] | None]]
    ) -> dict[str, dict[int, dict[str, Any]]]:
        """With watching off, keep up with the pull requests someone asked for.

        GitHub drops a review request once the review is posted, and a Chat
        link is read once, so neither brings the next push back. Each asked
        row's repository is listed once; a pull request no longer open is
        simply not in the list. Returns what each listing held, by lower-cased
        repository, for callers that would otherwise look a pull request up.
        """
        assert self.github is not None
        listed_open: dict[str, dict[int, dict[str, Any]]] = {}
        by_repo: dict[str, list[PrReviewRow]] = {}
        for row in await self.store.list_followed(self.tenant_id):
            by_repo.setdefault(row.repo, []).append(row)
        for repo, rows in by_repo.items():
            try:
                listed = await self.github.list_open_prs(repo)
            except Exception as exc:  # noqa: BLE001 - one repo must not stop the others
                self._error(f"github list {repo}", exc)
                continue
            open_prs = {int(pr["number"]): pr for pr in listed if pr.get("number")}
            listed_open[repo.lower()] = open_prs
            for row in rows:
                found = open_prs.get(row.number)
                if found is not None:
                    candidates.setdefault((repo.lower(), row.number), (repo, row.source, found))
                elif not row.pending_trigger and row.status not in ACTIVE_STATUSES:
                    await self._retire_if_closed(row)
        return listed_open

    async def _retire_if_closed(self, row: PrReviewRow) -> None:
        """Close a followed row whose pull request is merged or closed, so its
        repository stops being listed on every run. The listing is capped, so
        a pull request it left out is looked up before it is believed gone. A
        row with a trigger or a review in flight is left to the dispatch,
        which says so in its Chat thread."""
        assert self.github is not None
        try:
            pr = await self.github.get_pr(row.repo, row.number)
        except Exception as exc:  # noqa: BLE001 - the next run looks again
            self._error(f"github get {row.key}", exc)
            return
        if pr is not None and str(pr.get("state") or "open") == "open":
            return
        row.status = "closed"
        await self.store.save(row)
        self.summary["closed"] += 1

    async def _poll_replies(self) -> None:
        """Re-review a pull request whose author answered one of our findings
        on GitHub ("out of scope", "not needed") and got no reply yet — no
        Chat message needed. Runs every ~10 minutes: one GitHub call per PR
        with findings open."""
        for row in await self.store.list_with_findings(self.tenant_id):
            if row.pending_trigger or not await replies_pending(
                self.github, row, peer_logins=self.cfg.peer_logins
            ):
                continue
            if _raise_trigger(row, "rereview", self.now):
                await self.store.save(row)
                self.summary["triggers"] += 1
                self.summary["replies"] = self.summary.get("replies", 0) + 1

    # ── Google Chat ─────────────────────────────────────────────────

    async def _chat_targets(self) -> list[tuple[str, str, bool]]:
        """Every space to poll: see :func:`chat_targets`."""
        discovered = await self._discovered_spaces() if self.cfg.chat_all_spaces else []
        return chat_targets(self.cfg, discovered)

    async def _discovered_spaces(self) -> list[str]:
        """The spaces the account is a member of: the cached list, listed
        again when older than :data:`CHAT_DISCOVERY_TTL`. A failed listing is
        recorded and the cache (or nothing) is used."""
        assert self.chat is not None
        cache = parse_space_cache(await self.store.get_cursor(self.tenant_id, CHAT_SPACES_SOURCE))
        at = cache["at"] if cache else None
        if cache is None or at is None or self.now - at >= CHAT_DISCOVERY_TTL:
            try:
                found = await self.chat.list_spaces()
            except Exception as exc:  # noqa: BLE001 - the cache and the listed spaces still run
                self._error("chat spaces list", exc)
            else:
                cache = await self._save_spaces(cache, found)
        return [s["name"] for s in (cache or {}).get("spaces") or []]

    async def _save_spaces(
        self, previous: dict[str, Any] | None, found: list[dict[str, Any]]
    ) -> dict[str, Any]:
        spaces: list[dict[str, str]] = []
        seen: set[str] = set()
        listed = set(self.cfg.chat_spaces)
        # An excluded space is left out of the cache, so one taken off the
        # exclude list later counts as newly joined and starts at the lookback.
        excluded = set(self.cfg.chat_exclude_spaces) - listed
        for item in found:
            name = str(item.get("name") or "")
            if not name or name in seen or item.get("spaceType", "SPACE") != "SPACE":
                continue  # a direct message or a group chat is never watched
            if name in excluded:
                continue
            seen.add(name)
            spaces.append({"name": name, "displayName": str(item.get("displayName") or "")})
        if previous is not None:
            # Newly joined, or rejoined after leaving: start at the lookback,
            # not at a cursor from before the account left.
            known = {s["name"] for s in previous["spaces"]}
            for space in spaces:
                if space["name"] not in known and space["name"] not in listed:
                    await self.store.set_cursor(self.tenant_id, f"chat:{space['name']}", "")
        await self.store.set_cursor(
            self.tenant_id,
            CHAT_SPACES_SOURCE,
            json.dumps({"at": self.now.isoformat(), "spaces": spaces}),
        )
        return {"at": self.now, "spaces": spaces}

    async def _poll_chat_spaces(self) -> None:
        """Poll every target: listed spaces always, discovered ones until
        :data:`CHAT_PHASE_BUDGET_S` is spent. The rest are counted in
        ``chat_spaces_deferred`` and the next tick starts with them."""
        started = self.clock()
        try:
            targets = await self._chat_targets()
        except Exception as exc:  # noqa: BLE001 - the listed spaces and dispatch still run
            self._error("chat spaces", exc)
            targets = chat_targets(self.cfg, [])
        for space, source, listed in targets:
            if listed:
                await self._poll_chat(space, source)
        if not self.cfg.chat_all_spaces:
            return
        discovered = [(space, source) for space, source, listed in targets if not listed]
        resume = await self.store.get_cursor(self.tenant_id, CHAT_RESUME_SOURCE)
        names = [space for space, _ in discovered]
        if resume in names:
            at = names.index(resume)
            discovered = discovered[at:] + discovered[:at]
        deferred: list[tuple[str, str]] = []
        for n, (space, source) in enumerate(discovered):
            # Always one, so the rotation moves even when the listed spaces
            # alone spend the budget.
            if n and self.clock() - started >= CHAT_PHASE_BUDGET_S:
                deferred = discovered[n:]
                break
            await self._poll_chat(space, source)
        self.summary["chat_spaces_deferred"] = len(deferred)
        following = deferred[0][0] if deferred else ""
        if following != resume:
            await self.store.set_cursor(self.tenant_id, CHAT_RESUME_SOURCE, following)

    async def _poll_chat(self, space: str, source: str) -> None:
        assert self.chat is not None
        cursor = await self.store.get_cursor(self.tenant_id, source)
        start = parse_chat_time(cursor)
        since = (
            start - _CURSOR_OVERLAP
            if start
            else self.now - timedelta(minutes=self.cfg.chat_lookback_minutes)
        )
        try:
            messages = await self.chat.list_messages(space, _format_chat_time(since))
        except Exception as exc:  # noqa: BLE001 - the GitHub half still runs
            self._error(f"chat list {space}", exc)
            return
        newest = start
        for message in sorted(messages, key=lambda m: str(m.get("createTime") or "")):
            name = str(message.get("name") or "")
            created = parse_chat_time(str(message.get("createTime") or ""))
            if created and (newest is None or created > newest):
                newest = created
            if not name or await self.store.message_seen(self.tenant_id, name):
                continue
            self.summary["chat_messages"] += 1
            try:
                kind, outcome = await self._handle_message(message, space)
            except Exception as exc:  # noqa: BLE001 - record it and move on, never wedge
                self.summary["chat_errors"] += 1
                self._error(f"chat message {name}", exc)
                await self.store.record_message(
                    self.tenant_id, name, "error", "", f"{type(exc).__name__}: {exc}"
                )
                continue
            await self.store.record_message(self.tenant_id, name, kind, outcome)
        if newest is not None and (start is None or newest > start):
            await self.store.set_cursor(self.tenant_id, source, _format_chat_time(newest))

    async def _handle_message(self, message: dict[str, Any], space: str) -> tuple[str, str]:
        sender = message.get("sender") or {}
        sender_name = str(sender.get("name") or "")
        if (
            message.get("deleteTime")
            or sender.get("type") == "BOT"
            or sender_name in self.cfg.chat_self_users
        ):
            return "self", ""
        thread = str((message.get("thread") or {}).get("name") or "")
        if message.get("threadReply"):
            return await self._handle_reply(message, thread, sender_name)
        return await self._handle_top_level(message, thread, sender_name, space)

    async def _handle_top_level(
        self, message: dict[str, Any], thread: str, sender: str, space: str
    ) -> tuple[str, str]:
        found = await self._chat_prs(message_search_text(message))
        if not found:
            return "ignored", "no allowed pull-request link"
        claimed = elsewhere = 0
        unclear: list[PrReviewRow] = []
        discovered_space = space not in self.cfg.chat_spaces
        for pr in found:
            row = await self.store.get(self.tenant_id, pr.repo_full, pr.number)
            if row is None:
                row = self._new_row(pr.repo_full, pr.number, "chat")
                self.summary["discovered"] += 1
            elif row.status == "closed" and row.error == OPERATOR_SKIP_NOTE:
                continue  # the operator stopped reviews of this pull request
            elif discovered_space and row.chat_thread and _thread_space(row) != space:
                # Only a listed space takes a conversation over: a space the
                # account merely belongs to never moves it out of another.
                elsewhere += 1
                continue
            # A new message about a tracked pull request is a request, not a
            # duplicate: it moves the conversation to this thread, where the
            # person is now looking (2026-10-07: "re-review <links>" posted
            # fresh was dropped without a word).
            repost = bool(row.chat_thread or row.last_reviewed_sha)
            row.chat_space = space
            row.chat_thread = thread
            row.chat_message = str(message.get("name") or "")
            row.chat_poster = sender
            if repost:
                if classify_rereview(message_search_text(message)) == "ambiguous":
                    unclear.append(row)
                elif _raise_trigger(row, "rereview", self._when(message)):
                    self.summary["triggers"] += 1
                    if row.status in ACTIVE_STATUSES:
                        await self.store.save(row)
                        await self._say(row, IN_PROGRESS_REPLY)
            elif not row.last_reviewed_sha and _raise_trigger(row, "initial", self._when(message)):
                self.summary["triggers"] += 1
            await self.store.save(row)
            claimed += 1
        await self._ask(unclear)
        if claimed and self.chat is not None and self.cfg.claim_reaction:
            await self.chat.react(str(message.get("name") or ""), self.cfg.claim_reaction)
        if claimed:
            return "pr", f"claimed {claimed}"
        if elsewhere:
            return "ignored", "answered in another space"
        return "ignored", "already tracked"

    async def _chat_prs(self, text: str) -> list[MatchedPr]:
        """The pull-request links in a review-space message that ask for a review.

        A configured repository, another repository of a configured owner, or
        a pull request already tracked. A link to anyone else's project is a
        mention, not a request: posting a review there is never wanted.
        """
        out: list[MatchedPr] = []
        for ref in extract_pr_refs(text):
            repo = f"{ref.owner}/{ref.repo}"
            configured = self.cfg.configured_repo(repo)
            if configured is not None:
                out.append(MatchedPr(repo_full=configured, number=ref.number))
                continue
            row = await self.store.get(self.tenant_id, repo, ref.number)
            if row is not None:
                out.append(MatchedPr(repo_full=row.repo, number=ref.number))
                continue
            if self.github is None or self.cfg.excludes_repo(repo):
                continue  # an excluded repository is never taken by the owner rule
            if not self.cfg.lists_owner(repo):
                continue
            try:
                canonical, found = await self._lookup(repo, ref.number)
            except Exception as exc:  # noqa: BLE001 - the other links still count
                self._error(f"github get {repo}#{ref.number}", exc)
                continue
            if found is None:
                self._unreadable(repo, ref.number)
                continue
            out.append(MatchedPr(repo_full=canonical, number=ref.number))
        return out

    async def _handle_reply(
        self, message: dict[str, Any], thread: str, sender: str
    ) -> tuple[str, str]:
        rows = [
            r
            for r in await self.store.list_by_thread(self.tenant_id, thread)
            if r.chat_poster and r.chat_poster == sender
        ]
        if not rows:
            return "ignored", "not a tracked thread, or not the original poster"
        text = str(message.get("text") or message.get("argumentText") or "")
        intent = classify_rereview(text)
        named = mentioned_numbers(text) & {r.number for r in rows}
        if named and len(rows) > 1:
            rows = [r for r in rows if r.number in named]
        if intent == "other":
            return "reply", "not a re-review request"
        if intent == "ambiguous":
            await self._ask(rows)
            return "reply", f"asked x{len(rows)}"
        raised = 0
        for row in rows:
            if _raise_trigger(row, "rereview", self._when(message)):
                raised += 1
                await self.store.save(row)
                if row.status in ACTIVE_STATUSES:
                    await self._say(row, IN_PROGRESS_REPLY)
        self.summary["triggers"] += raised
        if raised and self.chat is not None and self.cfg.claim_reaction:
            await self.chat.react(str(message.get("name") or ""), self.cfg.claim_reaction)
        return "reply", f"rereview x{raised}"

    def _when(self, message: dict[str, Any]) -> datetime:
        """When a Chat request was made: the message's own time, else now."""
        return parse_chat_time(str(message.get("createTime") or "")) or self.now

    async def _ask(self, rows: list[PrReviewRow]) -> None:
        """Answer a message the keyword check could not read: ask once in its
        thread, naming every pull request it covers, and file nothing."""
        if not rows:
            return
        self.summary["asked"] = self.summary.get("asked", 0) + 1
        await self._say(rows[0], ASK_REPLY, also=rows[1:])

    async def _say(
        self, row: PrReviewRow, text: str, also: list[PrReviewRow] | None = None
    ) -> None:
        if not (self.chat and row.chat_space and row.chat_thread):
            return
        named = ", ".join(f"<{r.url}|#{r.number}>" for r in [row, *(also or [])])
        try:
            name = await self.chat.reply(row.chat_space, row.chat_thread, f"{named}: {text}")
        except Exception as exc:  # noqa: BLE001 - an announcement is not the review
            self._error(f"chat reply {row.key}", exc)
            return
        if name:
            # The reply's text, so pr_review_status can count the answers given.
            await self.store.record_message(self.tenant_id, name, "self", f"intake reply: {text}")

    # ── Dispatch ────────────────────────────────────────────────────

    async def _expire_stale(self) -> None:
        cutoff = self.now - timedelta(minutes=self.cfg.stale_after_minutes)
        for row in await self.store.list_active(self.tenant_id):
            if row.updated_at < cutoff:
                row.status = "failed"
                row.error = f"no result within {self.cfg.stale_after_minutes} minutes"
                row.attempts += 1
                row.failed_at = self.now
                await self.store.save(row)
                self.summary["stale"] += 1

    async def _retry_failed(self) -> None:
        """Re-queue failed reviews: a new head at once, the same head after a cooldown."""
        review_cooldown = timedelta(minutes=self.cfg.retry_cooldown_minutes)
        for row in await self.store.list_failed(self.tenant_id):
            if row.pending_trigger:
                continue
            new_head = bool(row.head_sha and row.queued_sha and row.head_sha != row.queued_sha)
            cooldown = (
                min(POST_RETRY_COOLDOWN, review_cooldown) if quick_retry(row) else review_cooldown
            )
            cooled = row.failed_at is None or row.failed_at <= self.now - cooldown
            if (new_head or (row.attempts < MAX_ATTEMPTS and cooled)) and _raise_trigger(
                row, "retry", self.now
            ):
                await self.store.save(row)
                self.summary["retries"] += 1

    async def _dispatch(self) -> None:
        active = len(await self.store.list_active(self.tenant_id))
        for row in await self.store.list_pending(self.tenant_id):
            if await self._dispatch_row(row, active):
                active += 1

    async def _dispatch_row(self, row: PrReviewRow, active: int) -> bool:
        """Dispatch one pending row; True when it took a review slot."""
        if row.status == "closed":
            # Never review a closed row, whatever trigger it still carries:
            # one closed by hand was dispatched and reviewed when capacity
            # freed (2026-10-05). list_pending excludes them too.
            self._clear(row)
            await self.store.save(row)
            return False
        if row.status in ACTIVE_STATUSES:
            if not row.followup:
                row.followup = True
                await self.store.save(row)
            return False
        if active >= self.cfg.max_concurrent:
            self.summary["deferred"] += 1
            return False
        try:
            return await self._dispatch_one(row)
        except Exception as exc:  # noqa: BLE001 - keep the trigger; next tick retries
            self._error(f"dispatch {row.key}", exc)
            row.error = str(exc)[:_ERROR_MAX]
            await self.store.save(row)
            return False

    async def skip(self, pr: str) -> dict[str, Any]:
        """Stop reviewing one pull request (``pr_review_intake(pr=..., action="skip")``).

        Closes the row, clears its trigger and closes its open task. It stays
        stopped through later polls and Chat messages; asking for a review of
        it (``pr_review_intake(pr=...)``) is the way back. A review job already
        running is not killed — cancel it with ``claude_code_cancel`` — but its
        result is never posted, because finalize only posts a row under review.
        """
        parsed = parse_pr_ref(pr)
        if parsed is None:
            return {"error": f"not a pull request: {pr!r} (use a URL or owner/repo#N)"}
        repo, number = parsed
        async with self.store.intake_lock(self.tenant_id) as held:
            if not held:
                return {"skipped": "locked", "note": "an intake run is in progress; ask again"}
            row = await self.store.get(self.tenant_id, repo, number)
            if row is None:
                canonical = self.cfg.configured_repo(repo)
                if canonical is None and self.github is not None:
                    try:
                        canonical, _found = await self._lookup(repo, number)
                    except Exception as exc:  # noqa: BLE001 - stopping needs no GitHub
                        self._error(f"github get {repo}#{number}", exc)
                row = self._new_row(canonical or repo, number, "operator")
            was = row.status
            row.status = "closed"
            row.error = OPERATOR_SKIP_NOTE
            self._clear(row)
            await self.store.save(row)
            close = getattr(self.tasks, "close", None)
            if row.task_id and close is not None:
                try:
                    await close(row.task_id, "Stopped by the operator: not reviewing this PR")
                except Exception as exc:  # noqa: BLE001 - the row is what stops reviews
                    self._error(f"close task {row.key}", exc)
            result: dict[str, Any] = {"pr": row.key, "status": "closed", "was": was}
            if was in ("reviewing", "posting") and row.job_id:
                result["note"] = (
                    f"review job {row.job_id} is still running; its result will not be "
                    "posted (claude_code_cancel stops it)"
                )
            return {"skipped": result, "errors": self.summary["errors"]}

    @staticmethod
    def _clear(row: PrReviewRow) -> None:
        row.pending_trigger = ""
        row.trigger_text = ""
        row.followup = False

    async def _dispatch_one(self, row: PrReviewRow) -> bool:
        assert self.github is not None
        pr = await self.github.get_pr(row.repo, row.number)
        if pr is None:
            row.status = "failed"
            row.error = "pull request not found"
            self._clear(row)
            await self.store.save(row)
            return False
        if str(pr.get("state") or "") != "open":
            row.status = "closed"
            self._clear(row)
            await self.store.save(row)
            self.summary["closed"] += 1
            merged = "merged" if pr.get("merged") or pr.get("merged_at") else "closed"
            await self._say(row, f"This PR is {merged}; skipping the review.")
            return False
        if pr.get("draft"):
            # Stays pending until it is ready for review; say so once.
            if row.error != DRAFT_HOLD_NOTE:
                row.error = DRAFT_HOLD_NOTE
                await self.store.save(row)
                await self._say(row, "This is a draft; I'll review it once it's ready for review.")
            return False
        head = str((pr.get("head") or {}).get("sha") or "")
        if head != row.queued_sha:
            row.attempts = 0  # a new head starts its retry budget over
        elif trigger_is_retry(row) and row.attempts >= MAX_ATTEMPTS:
            row.error = f"gave up after {row.attempts} failed attempts on this head"
            self._clear(row)
            await self.store.save(row)
            return False
        row.head_sha = head
        row.title = str(pr.get("title") or row.title)
        row.author = str((pr.get("user") or {}).get("login") or row.author)
        row.url = str(pr.get("html_url") or row.url)
        trigger = row.pending_trigger

        kind: Literal["initial", "rereview"] = "rereview" if row.last_reviewed_sha else "initial"
        compare_status = None
        if kind == "rereview" and row.last_reviewed_sha != head:
            compare_status = await self.github.compare_status(row.repo, row.last_reviewed_sha, head)
        replies = (
            kind == "rereview"
            and row.last_reviewed_sha == head
            and await replies_pending(self.github, row, peer_logins=self.cfg.peer_logins)
        )
        decision = decide_review(
            kind=kind,
            head_sha=head,
            last_reviewed_sha=row.last_reviewed_sha or None,
            compare_status=compare_status,
            replies_pending=replies,
        )
        if decision.action == "skip":
            # A request made while a review ran was already told it would be
            # checked for newer commits; finding none is not news.
            followup = row.followup
            self._clear(row)
            await self.store.save(row)
            self.summary["no_new_commits"] += 1
            if trigger == "rereview" and not followup:
                await self._say(row, NO_CHANGES_REPLY)
            return False

        files = await self.github.list_files(row.repo, row.number)
        depth = self.depth_policy.depth_for_pr(pr=pr, files=files)
        if depth is Depth.SKIP:
            row.status = "skipped"
            row.queued_sha = head
            row.depth = depth.value
            self._clear(row)
            await self.store.save(row)
            self.summary["skipped"] += 1
            await self._say(
                row,
                "Skipped: nothing to review here (a bot author, a skip label, or only "
                "lockfiles and generated files changed).",
            )
            return False

        spec = ReviewTaskSpec(
            row=row,
            head_sha=head,
            mode=decision.mode or "full",
            since_sha=decision.since_sha or "",
            depth=depth.value,
            trigger=trigger or kind,
            agent_id=self.cfg.agent_id,
        )
        row.task_id = await self.tasks.create(spec)
        row.status = "queued"
        row.queued_sha = head
        row.mode = spec.mode
        row.depth = spec.depth
        row.error = ""
        self._clear(row)
        await self.store.save(row)
        self.summary["tasks_created"] += 1
        return True
