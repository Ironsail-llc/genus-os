"""The deterministic intake against fake GitHub, fake Chat and a fake task sink."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from robothor.pr_review.config import ReviewerConfig
from robothor.pr_review.intake import Intake, parse_chat_time
from robothor.pr_review.store import MemoryStore, PrReviewRow
from robothor.pr_review.tests.fakes import REPO, FakeChat, FakeGitHub, FakeTasks, make_pr

TENANT = "test-tenant"
NOW = datetime(2026, 10, 5, 10, 30, tzinfo=UTC)
SHA1 = "1" * 40
SHA2 = "2" * 40
URL = f"https://github.com/{REPO}/pull/7"


@pytest.fixture
def env():
    return {
        "store": MemoryStore(),
        "github": FakeGitHub(),
        "chat": FakeChat(),
        "tasks": FakeTasks(),
    }


def _cfg(**kw):
    base = {"repos": (REPO,), "watch_repos": False, "chat_space": "spaces/AAAA"}
    base.update(kw)
    return ReviewerConfig(**base)


async def _run(env, cfg=None, now=NOW, **kw):
    intake = Intake(
        cfg or _cfg(),
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"],
        now=now,
        **kw,
    )
    return await intake.run()


async def _finish(env, number=7, sha=SHA1, status="changes_requested"):
    """What pr_review_finalize does to the row after posting."""
    row = await env["store"].get(TENANT, REPO, number)
    row.status = status
    row.last_reviewed_sha = sha
    row.review_ids = [*row.review_ids, 100 + len(row.review_ids)]
    await env["store"].save(row)


async def test_top_level_link_claims_and_creates_one_task(env):
    env["github"].add(make_pr(7, SHA1))
    msg = env["chat"].post(f"please review {URL}")
    summary = await _run(env)
    assert summary["tasks_created"] == 1
    assert env["chat"].reactions == [(msg["name"], "\U0001f440")]
    task = env["tasks"].created[0]
    assert task["title"] == f"pr-review {REPO}#7 @{SHA1[:7]}"
    body = task["body"]
    for line in (
        f"repo: {REPO}",
        "number: 7",
        f"head_sha: {SHA1}",
        "last_reviewed_sha: none",
        "mode: full",
        "depth: full",
        "chat_thread: spaces/AAAA/threads/t1",
        f"prReview: {REPO}#7@{SHA1}",
        # The Chat message's own time: where pr_review_status's latency starts.
        "requested_at: 2026-10-05T10:00:00+00:00",
    ):
        assert line in body
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.status == "queued" and row.queued_sha == SHA1
    assert row.chat_poster == "users/alice"


async def test_links_to_other_owners_repos_are_ignored(env):
    # A link to someone else's project mentioned in the review space (an
    # upstream fix, a reference) is not a request to review it there.
    env["github"].add(make_pr(1, SHA1, repo="other/repo"), repo="other/repo")
    env["chat"].post("see https://github.com/other/repo/pull/1")
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert env["chat"].reactions == []


async def test_a_link_to_an_unlisted_repo_of_a_listed_owner_is_claimed(env):
    env["github"].add(make_pr(5, SHA1, repo="Acme/Gadgets"), repo="Acme/Gadgets")
    msg = env["chat"].post("please review https://github.com/acme/gadgets/pull/5")
    summary = await _run(env)
    assert summary["tasks_created"] == 1
    assert env["chat"].reactions == [(msg["name"], "\U0001f440")]
    row = await env["store"].get(TENANT, "acme/gadgets", 5)
    assert row.repo == "Acme/Gadgets" and row.chat_thread


async def test_a_link_to_a_tracked_pr_in_any_repo_is_claimed(env):
    # Requested on GitHub first, so it is tracked; a re-review link for it in
    # the review space is honoured like any other tracked pull request.
    env["github"].add(make_pr(5, SHA1, repo="other/gadgets"), repo="other/gadgets")
    env["github"].requested = [("other/gadgets", 5)]
    cfg = _cfg(bot_login="review-bot")
    await _run(env, cfg)
    row = await env["store"].get(TENANT, "other/gadgets", 5)
    row.status, row.last_reviewed_sha = "changes_requested", SHA1
    await env["store"].save(row)
    env["github"].add(make_pr(5, SHA2, repo="other/gadgets"), repo="other/gadgets")
    env["github"].requested = []
    msg = env["chat"].post(
        "re-review https://github.com/other/gadgets/pull/5", time="2026-10-05T10:20:00.000000Z"
    )
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert (msg["name"], "\U0001f440") in env["chat"].reactions


async def test_an_unreadable_chat_link_is_logged(env, caplog):
    env["chat"].post("please review https://github.com/acme/secret/pull/9")
    with caplog.at_level("WARNING", logger="robothor.pr_review.intake"):
        summary = await _run(env)
    assert summary["unreadable"] == ["acme/secret#9"]
    assert any("acme/secret#9" in r.getMessage() for r in caplog.records)
    assert env["chat"].reactions == []


async def test_second_tick_does_not_duplicate_the_task(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert len(env["tasks"].created) == 1


async def test_rereview_from_the_poster_with_a_new_sha_queues_incremental(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    reply = env["chat"].post("fixed, ptal", reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 1
    task = env["tasks"].created[-1]
    assert "mode: incremental" in task["body"]
    assert f"since_sha: {SHA1}" in task["body"]
    assert f"last_reviewed_sha: {SHA1}" in task["body"]
    assert (reply["name"], "\U0001f440") in env["chat"].reactions


async def test_rereview_from_someone_else_is_ignored(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    # No new push: a push to a pull request someone asked for is re-reviewed on
    # its own, and this is about what the message does.
    env["chat"].post("ptal", reply=True, sender="users/bob", time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 0


async def test_an_ambiguous_reply_is_asked_in_its_thread_and_files_no_task(env):
    # No model decides it any more, and it is never dropped without a word.
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    # No new push: a push to a pull request someone asked for is re-reviewed on
    # its own, and this is about what the message does.
    env["chat"].post("not fixed yet", reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 0 and len(env["tasks"].created) == 1
    assert env["chat"].replies[-1][2] == f'<{URL}|#7>: Want a re-review? Reply "re-review".'
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.pending_trigger == "" and row.trigger_text == ""
    # Asked once; the next tick does not ask again.
    await _run(env)
    assert len(env["chat"].replies) == 1


async def test_an_ambiguous_repost_is_asked_in_its_new_thread(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    # No new push: a push to a pull request someone asked for is re-reviewed on
    # its own, and this is about what the message does.
    env["chat"].post(
        f"will push later {URL}", thread="spaces/AAAA/threads/t9", time="2026-10-05T10:05:00Z"
    )
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert env["chat"].replies[-1][1:] == (
        "spaces/AAAA/threads/t9",
        f'<{URL}|#7>: Want a re-review? Reply "re-review".',
    )


async def test_acknowledgement_reply_triggers_nothing(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    # No new push: a push to a pull request someone asked for is re-reviewed on
    # its own, and this is about what the message does.
    env["chat"].post("thanks!", reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 0


async def test_rereview_without_new_commits_says_so(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    env["chat"].post("ptal", reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert summary["no_new_commits"] == 1
    assert env["chat"].replies[-1][2] == f"<{URL}|#7>: No changes?"


async def test_malformed_message_is_recorded_and_skipped(env):
    env["github"].add(make_pr(7, SHA1))
    bad = env["chat"].post("x")
    bad["thread"] = "not-a-dict"  # .get on a str raises inside the handler
    env["chat"].post(f"review {URL}", time="2026-10-05T10:01:00.000000Z")
    summary = await _run(env)
    assert summary["chat_errors"] == 1
    assert summary["tasks_created"] == 1
    assert env["store"].messages[(TENANT, bad["name"])]["kind"] == "error"
    # The next tick does not retry it.
    summary = await _run(env)
    assert summary["chat_errors"] == 0


async def test_cursor_persists_and_moves_forward(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", time="2026-10-05T10:01:00.123456789Z")
    await _run(env)
    cursor = await env["store"].get_cursor(TENANT, "chat")
    assert cursor == "2026-10-05T10:01:00.123456Z"
    await _run(env)
    # Second poll starts 60 s before the stored cursor, not from the lookback.
    assert env["chat"].list_calls[-1] == "2026-10-05T10:00:00.123456Z"
    assert env["chat"].list_calls[0] == "2026-10-05T09:30:00.000000Z"


async def test_bot_and_self_messages_are_ignored(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", sender="users/robot")
    summary = await _run(env, _cfg(chat_self_users=("users/robot",)))
    assert summary["tasks_created"] == 0


async def test_watched_repo_new_sha_reenqueues_once(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    assert (await _run(env, cfg))["tasks_created"] == 1
    await _finish(env)
    assert (await _run(env, cfg))["tasks_created"] == 0  # same head, already reviewed
    env["github"].add(make_pr(7, SHA2))
    assert (await _run(env, cfg))["tasks_created"] == 1
    assert (await _run(env, cfg))["tasks_created"] == 0  # task open for SHA2
    assert [t["spec"].head_sha for t in env["tasks"].created] == [SHA1, SHA2]


async def test_new_sha_during_a_review_waits_for_finalize(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    await _run(env, cfg)
    env["github"].add(make_pr(7, SHA2))
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 0
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.followup is True and row.pending_trigger  # kept for after finalize
    await _finish(env, sha=SHA1)
    assert (await _run(env, cfg))["tasks_created"] == 1


async def test_drafts_and_closed_prs_are_not_reviewed(env):
    env["github"].add(make_pr(7, SHA1, draft=True))
    env["github"].add(make_pr(8, SHA2, state="closed"))
    summary = await _run(env, _cfg(watch_repos=True, chat_space=""))
    assert summary["tasks_created"] == 0


async def test_lockfile_only_change_is_skipped(env):
    env["github"].add(
        make_pr(7, SHA1),
        files=[{"filename": "package-lock.json", "additions": 900, "deletions": 3}],
    )
    summary = await _run(env, _cfg(watch_repos=True, chat_space=""))
    assert summary["skipped"] == 1 and summary["tasks_created"] == 0
    summary = await _run(env, _cfg(watch_repos=True, chat_space=""))
    assert summary["skipped"] == 0  # not re-evaluated at the same head


async def test_max_concurrent_defers_the_rest(env):
    for n in (1, 2, 3):
        env["github"].add(make_pr(n, str(n) * 40))
    summary = await _run(env, _cfg(watch_repos=True, chat_space="", max_concurrent=2))
    assert summary["tasks_created"] == 2 and summary["deferred"] == 1


async def test_a_review_request_on_an_unlisted_repo_is_reviewed(env):
    # Someone asked the bot for its review: that is the invitation, whatever
    # ROBOTHOR_PR_REVIEW_REPOS lists (it names the repos watched proactively).
    env["github"].add(make_pr(5, SHA1, repo="other/gadgets"), repo="other/gadgets")
    env["github"].add(make_pr(6, SHA2))
    env["github"].requested = [("other/gadgets", 5), (REPO, 6)]
    summary = await _run(env, _cfg(bot_login="review-bot", chat_space=""))
    assert summary["tasks_created"] == 2
    assert sorted(t["spec"].row.number for t in env["tasks"].created) == [5, 6]
    row = await env["store"].get(TENANT, "other/gadgets", 5)
    assert row.source == "review_request" and row.status == "queued"


async def test_a_review_request_uses_githubs_casing_for_the_repo(env):
    env["github"].add(make_pr(5, SHA1, repo="Other/Gadgets"), repo="Other/Gadgets")
    env["github"].requested = [("other/GADGETS", 5)]
    await _run(env, _cfg(bot_login="review-bot", chat_space=""))
    row = await env["store"].get(TENANT, "other/gadgets", 5)
    assert row.repo == "Other/Gadgets"
    assert row.url == "https://github.com/Other/Gadgets/pull/5"


async def test_a_listed_repo_keeps_its_configured_casing(env):
    env["github"].add(make_pr(6, SHA2))
    env["github"].requested = [(REPO.upper(), 6)]
    await _run(env, _cfg(bot_login="review-bot", chat_space=""))
    assert (await env["store"].get(TENANT, REPO, 6)).repo == REPO


async def test_an_unreadable_requested_pr_is_logged_not_dropped(env, caplog):
    env["github"].requested = [("other/secret", 9)]
    with caplog.at_level("WARNING", logger="robothor.pr_review.intake"):
        summary = await _run(env, _cfg(bot_login="review-bot", chat_space=""))
    assert summary["unreadable"] == ["other/secret#9"]
    lines = [r.getMessage() for r in caplog.records if "other/secret#9" in r.getMessage()]
    assert len(lines) == 1
    assert summary["tasks_created"] == 0


async def test_one_failing_repo_does_not_stop_the_others(env):
    env["github"].add(make_pr(5, SHA1, repo="acme/gadgets"), repo="acme/gadgets")
    env["github"].fail_list = {REPO}
    cfg = _cfg(repos=(REPO, "acme/gadgets"), watch_repos=True, chat_space="")
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert summary["errors"] and "boom" in summary["errors"][0]


async def test_stale_review_is_failed_and_frees_the_slot(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="", stale_after_minutes=30)
    await _run(env, cfg)
    later = datetime.now(UTC) + timedelta(hours=2)
    summary = await _run(env, cfg, now=later)
    assert summary["stale"] == 1
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.status == "failed"


class _Jobs:
    """``job_state`` for the intake: one coding job's status and finish time."""

    def __init__(self, **jobs):
        self.jobs = jobs

    async def __call__(self, job_id):
        return self.jobs.get(job_id)


async def _orphan(env, job_id="job-1"):
    """A review whose run died after prepare: the row is ``reviewing``, bound
    to a job, and its task is still IN_PROGRESS with nobody attending it."""
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    await _run(env, cfg)
    row = await env["store"].get(TENANT, REPO, 7)
    row.status = "reviewing"
    row.job_id = job_id
    await env["store"].save(row)
    return cfg, row.task_id


async def _count(env, cfg, job_state, now=NOW):
    intake = Intake(
        cfg,
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        now=now,
        job_state=job_state,
    )
    return await intake.run(count_only=True)


async def test_finished_job_with_no_run_attending_wakes_the_agent(env):
    """Observed 2026-10-05: a pr-reviewer run died mid-review; its job finished,
    but the row stayed ``reviewing`` and the run workflow (which wakes the agent
    only for queued work) never woke it, so the review sat until the 180-minute
    stale timeout failed it."""
    cfg, task_id = await _orphan(env)
    jobs = _Jobs(**{"job-1": ("done", NOW - timedelta(minutes=15))})
    counts = await _count(env, cfg, jobs)
    assert counts["resumable_tasks"] == 1
    assert counts["queued_tasks"] == 1  # the run workflow's wake condition
    summary = await _run(env, cfg, job_state=jobs)
    assert env["tasks"].reopened == [task_id]  # back to TODO for any instructions
    assert summary["resumable_tasks"] == 1
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.status == "reviewing" and row.job_id == "job-1"  # prepare returns it


@pytest.mark.parametrize(
    "state",
    [
        ("running", None),
        ("queued", None),
        # Just finished: the run that started it is most likely finalizing now.
        ("done", NOW - timedelta(minutes=1)),
        None,  # unknown job: left to the stale timeout
    ],
)
async def test_a_job_still_attended_is_not_resumable(env, state):
    cfg, _ = await _orphan(env)
    jobs = _Jobs(**({"job-1": state} if state else {}))
    counts = await _count(env, cfg, jobs)
    assert counts["resumable_tasks"] == 0
    await _run(env, cfg, job_state=jobs)
    assert env["tasks"].reopened == []


async def test_a_review_in_flight_wakes_the_worker_at_once(env):
    # Review feedback on #677: a worker run that hit its deadline leaves its
    # task IN_PROGRESS and the row reviewing; counting it only after the job
    # ended plus ORPHAN_GRACE left it 10+ minutes. Counted now, the next tick's
    # pr_review_work resumes it (a run still in progress returns skipped:
    # running, so nothing runs twice).
    cfg, _ = await _orphan(env)
    jobs = _Jobs(**{"job-1": ("running", None)})
    counts = await _count(env, cfg, jobs)
    assert counts["in_flight_tasks"] == 1
    assert counts["queued_tasks"] == 1


async def test_without_a_job_lookup_nothing_is_resumable(env):
    cfg, _ = await _orphan(env)
    summary = await _run(env, cfg)
    assert summary["resumable_tasks"] == 0 and env["tasks"].reopened == []


@pytest.mark.parametrize(("status", "reopened"), [("IN_PROGRESS", True), ("TODO", False)])
async def test_crm_sink_reopens_only_an_in_progress_task(monkeypatch, status, reopened):
    from robothor.crm import dal
    from robothor.pr_review.tasks import CrmTaskSink

    updates = []
    monkeypatch.setattr(dal, "get_task", lambda task_id, tenant_id: {"status": status})
    monkeypatch.setattr(
        dal, "update_task", lambda task_id, **kw: updates.append((task_id, kw)) or True
    )
    await CrmTaskSink(TENANT).reopen("task-1")
    assert bool(updates) is reopened
    if reopened:
        assert updates[0][0] == "task-1" and updates[0][1]["status"] == "TODO"
        assert updates[0][1]["tenant_id"] == TENANT


async def _closed_with_trigger(env):
    """Observed 2026-10-05: a row closed by hand kept its pending trigger and
    was dispatched — and reviewed — when capacity freed 17 minutes later."""
    row = PrReviewRow(tenant_id=TENANT, repo=REPO, number=7, status="closed")
    row.pending_trigger = "initial"
    await env["store"].save(row)
    env["github"].add(make_pr(7, SHA1))


async def test_a_closed_row_is_never_dispatched_and_its_trigger_is_cleared(env):
    await _closed_with_trigger(env)
    summary = await _run(env, _cfg(chat_space=""))
    assert summary["tasks_created"] == 0 and env["tasks"].created == []
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.status == "closed"


async def test_list_pending_excludes_closed_rows(env):
    await _closed_with_trigger(env)
    assert await env["store"].list_pending(TENANT) == []


async def test_pg_store_list_pending_excludes_closed_rows(monkeypatch):
    from robothor.pr_review.store import PgStore

    seen = []
    store = PgStore()
    monkeypatch.setattr(
        store, "_select", lambda tenant, where, params, order: seen.append((where, order)) or []
    )
    assert await store.list_pending(TENANT) == []
    assert "pending_trigger <> ''" in seen[0][0] and "status <> 'closed'" in seen[0][0]
    assert seen[0][1] == "requested_at NULLS LAST, updated_at"


async def test_dispatch_clears_the_trigger_of_a_closed_row(env):
    await _closed_with_trigger(env)
    intake = Intake(_cfg(chat_space=""), env["store"], TENANT, tasks=env["tasks"], now=NOW)
    await intake._dispatch_row(await env["store"].get(TENANT, REPO, 7), active=0)
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.pending_trigger == "" and env["tasks"].created == []


def _intake(env, cfg):
    return Intake(cfg, env["store"], TENANT, tasks=env["tasks"], github=env["github"], now=NOW)


async def test_the_operator_can_stop_reviews_of_one_pull_request(env):
    """``pr_review_intake(pr=..., action="skip")``: closed, trigger cleared,
    open task closed — and it stays stopped through later polls (watch_repos
    would otherwise reopen a closed row whose pull request is open)."""
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    await _run(env, cfg)
    task_id = (await env["store"].get(TENANT, REPO, 7)).task_id
    result = await _intake(env, cfg).skip(f"{REPO}#7")
    assert result["skipped"]["status"] == "closed"
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.status == "closed" and row.pending_trigger == ""
    assert env["tasks"].closed == [task_id]
    env["github"].add(make_pr(7, SHA2))  # a new head
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 0
    assert (await env["store"].get(TENANT, REPO, 7)).status == "closed"
    # An explicit request for this pull request is the way back.
    again = await _intake(env, cfg).request(f"{REPO}#7")
    assert again["requested"]["status"] == "queued"


async def test_skip_refuses_what_is_not_a_pull_request(env):
    assert "error" in await _intake(env, _cfg(chat_space="")).skip("not a pr")


async def test_skip_works_for_an_unlisted_repo(env):
    env["github"].add(make_pr(5, SHA1, repo="Other/Gadgets"), repo="Other/Gadgets")
    cfg = _cfg(chat_space="", bot_login="review-bot")
    result = await _intake(env, cfg).skip("other/gadgets#5")
    assert result["skipped"]["status"] == "closed"
    row = await env["store"].get(TENANT, "other/gadgets", 5)
    assert row.repo == "Other/Gadgets" and row.status == "closed"
    # A later review request does not reopen what the operator stopped.
    env["github"].requested = [("other/gadgets", 5)]
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 0


async def test_the_operator_can_request_a_review_on_an_unlisted_repo(env):
    env["github"].add(make_pr(5, SHA1, repo="Other/Gadgets"), repo="Other/Gadgets")
    out = await _intake(env, _cfg(chat_space="")).request("other/gadgets#5")
    assert out["requested"]["status"] == "queued"
    assert out["requested"]["pr"].lower() == "other/gadgets#5"
    assert (await env["store"].get(TENANT, "other/gadgets", 5)).repo == "Other/Gadgets"


async def test_an_operator_request_for_an_unreadable_pr_says_so(env):
    out = await _intake(env, _cfg(chat_space="")).request("other/secret#9")
    assert "not found" in out["error"] and "other/secret#9" in out["error"]
    assert env["tasks"].created == []


async def test_not_configured_runs_nothing(env):
    summary = await _run(env, ReviewerConfig())
    assert summary["tasks_created"] == 0 and summary["errors"] == []


def test_parse_chat_time_accepts_nanoseconds():
    assert parse_chat_time("2026-10-05T10:01:00.123456789Z") == datetime(
        2026, 10, 5, 10, 1, 0, 123456, tzinfo=UTC
    )
    assert parse_chat_time("") is None
    assert parse_chat_time("garbage") is None


# ── serialization ───────────────────────────────────────────────────────


async def test_a_concurrent_intake_run_is_skipped(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    async with env["store"].intake_lock(TENANT) as held:
        assert held
        summary = await _run(env)
    assert summary == {"skipped": "locked"}
    assert env["tasks"].created == []


async def test_count_only_never_dispatches(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    intake = Intake(
        _cfg(),
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"],
        now=NOW,
    )
    await intake._poll_chat("spaces/AAAA", "chat")  # a trigger is pending, nothing dispatched yet
    summary = await Intake(
        _cfg(),
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"],
        now=NOW,
    ).run(count_only=True)
    assert env["tasks"].created == []
    assert summary["queued_tasks"] == 0 and summary["pending"] == 1


async def test_a_trigger_raised_during_posting_survives_the_post(env):
    # The intake and finalize write one row; neither may revert the other's columns.
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    reviewer_copy = await env["store"].get(TENANT, REPO, 7)
    intake_copy = await env["store"].get(TENANT, REPO, 7)
    intake_copy.pending_trigger = "rereview"
    await env["store"].save(intake_copy)
    reviewer_copy.status = "commented"
    reviewer_copy.last_reviewed_sha = SHA1
    await env["store"].save(reviewer_copy)
    row = await env["store"].get(TENANT, REPO, 7)
    assert (row.pending_trigger, row.status) == ("rereview", "commented")


# ── say why, retry failures ─────────────────────────────────────────────


async def test_a_closed_chat_pr_gets_a_reply_saying_so(env):
    env["github"].add(make_pr(7, SHA1, state="closed"))
    env["chat"].post(f"review {URL}")
    await _run(env)
    assert env["chat"].replies and "closed" in env["chat"].replies[-1][2].lower()


async def test_a_draft_chat_pr_is_told_once(env):
    env["github"].add(make_pr(7, SHA1, draft=True))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _run(env)
    assert len(env["chat"].replies) == 1 and "draft" in env["chat"].replies[0][2].lower()


async def test_a_skipped_chat_pr_gets_a_reply_saying_why(env):
    env["github"].add(
        make_pr(7, SHA1), files=[{"filename": "yarn.lock", "additions": 900, "deletions": 3}]
    )
    env["chat"].post(f"review {URL}")
    await _run(env)
    assert env["chat"].replies and "skip" in env["chat"].replies[-1][2].lower()


async def _fail_review(env, sha=SHA1, attempts=1, minutes_ago=0):
    row = await env["store"].get(TENANT, REPO, 7)
    row.status = "failed"
    row.queued_sha = sha
    row.attempts = attempts
    row.failed_at = NOW - timedelta(minutes=minutes_ago)
    await env["store"].save(row)


async def test_a_failed_review_is_retried_after_the_cooldown(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    await _run(env, cfg)
    await _fail_review(env, minutes_ago=10)
    assert (await _run(env, cfg))["tasks_created"] == 0  # cooling down
    await _fail_review(env, minutes_ago=61)
    env["tasks"].by_key.clear()  # the first task was resolved
    assert (await _run(env, cfg))["tasks_created"] == 1


async def test_a_failed_review_stops_after_three_attempts_on_one_head(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(watch_repos=True, chat_space="")
    await _run(env, cfg)
    await _fail_review(env, attempts=3, minutes_ago=600)
    env["tasks"].by_key.clear()
    assert (await _run(env, cfg))["tasks_created"] == 0
    env["github"].add(make_pr(7, SHA2))  # a new head starts over
    assert (await _run(env, cfg))["tasks_created"] == 1


# ── real-thread shapes (synthetic) ──────────────────────────────────────


async def _thread_of_two(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].add(make_pr(8, SHA1))
    env["chat"].post(f"two for review {URL} https://github.com/{REPO}/pull/8")
    await _run(env)
    await _finish(env, 7)
    await _finish(env, 8)
    env["github"].add(make_pr(7, SHA2))
    env["github"].add(make_pr(8, SHA2))


async def test_a_reply_naming_one_pr_of_a_multi_pr_thread_rereviews_only_that_one(env):
    await _thread_of_two(env)
    env["chat"].post("8 is ready for re-review", reply=True, time="2026-10-05T10:05:00.000000Z")
    await _run(env)
    # Both were pushed to, so both are reviewed again; the reply is why #8 is
    # a requested re-review and #7 only a new head.
    triggers = {t["spec"].row.number: t["spec"].trigger for t in env["tasks"].created[2:]}
    assert triggers == {7: "new_head", 8: "rereview"}


async def _thread_of_five(env):
    links = " ".join(f"https://github.com/{REPO}/pull/{n}" for n in range(1, 6))
    for n in range(1, 6):
        env["github"].add(make_pr(n, SHA1))
    env["chat"].post(f"five for review {links}")
    await _run(env, _cfg(max_concurrent=10))
    for n in range(1, 6):
        await _finish(env, n)


async def test_one_ambiguous_reply_in_a_thread_of_five_asks_once(env):
    await _thread_of_five(env)
    before = len(env["chat"].replies)
    env["chat"].post("not fixed yet", reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    asked = env["chat"].replies[before:]
    assert len(asked) == 1
    assert asked[0][2].endswith('Want a re-review? Reply "re-review".')
    assert all(f"#{n}" in asked[0][2] for n in range(1, 6))
    assert summary["tasks_created"] == 0
    rows = [await env["store"].get(TENANT, REPO, n) for n in range(1, 6)]
    assert all(r.pending_trigger == "" for r in rows)


async def test_one_ambiguous_repost_of_five_links_asks_once(env):
    await _thread_of_five(env)
    before = len(env["chat"].replies)
    links = " ".join(f"https://github.com/{REPO}/pull/{n}" for n in range(1, 6))
    env["chat"].post(f"will push later {links}", thread=T2, time="2026-10-05T10:05:00Z")
    await _run(env)
    asked = env["chat"].replies[before:]
    assert len(asked) == 1 and asked[0][1] == T2


async def test_a_reply_naming_no_pr_rereviews_the_whole_thread(env):
    await _thread_of_two(env)
    env["chat"].post("updated, ready for re-review", reply=True, time="2026-10-05T10:05:00.000000Z")
    await _run(env)
    assert sorted(t["spec"].row.number for t in env["tasks"].created[2:]) == [7, 8]


@pytest.mark.parametrize(
    "text",
    ["#7: Approved", "#7: Comments/change request", "#7: No changes?", "Changes requested on both"],
)
async def test_review_status_lines_in_the_thread_trigger_nothing(env, text):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    # No new push: a push to a pull request someone asked for is re-reviewed on
    # its own, and this is about what the message does.
    env["chat"].post(text, reply=True, time="2026-10-05T10:05:00.000000Z")
    summary = await _run(env)
    assert summary["tasks_created"] == 0 and summary["triggers"] == 0


# ── A new top-level message about a pull request already tracked ─────────
# 2026-10-07: the operator posted "re-review <three PR links>" as a NEW
# message. The intake took it for a duplicate post and dropped it — no
# reaction, no reply, no review. A repost is a request: it re-reviews, and
# the answers go to the thread the person is looking at now.

T2 = "spaces/AAAA/threads/t2"
LATER = "2026-10-05T10:05:00.000000Z"


async def _reviewed(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)


async def test_a_new_rereview_message_with_new_commits_queues_a_review(env):
    await _reviewed(env)
    env["github"].add(make_pr(7, SHA2))
    msg = env["chat"].post(f"re-review {URL}", thread=T2, sender="users/bob", time=LATER)
    summary = await _run(env)
    assert summary["tasks_created"] == 1
    assert "mode: incremental" in env["tasks"].created[-1]["body"]
    assert (msg["name"], "\U0001f440") in env["chat"].reactions
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_thread == T2 and row.chat_poster == "users/bob"


async def test_a_new_rereview_message_without_new_commits_answers_in_its_thread(env):
    await _reviewed(env)
    msg = env["chat"].post(f"re-review {URL}", thread=T2, time=LATER)
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert (msg["name"], "\U0001f440") in env["chat"].reactions
    assert env["chat"].replies[-1][1:] == (T2, f"<{URL}|#7>: No changes?")


async def test_a_plain_repost_of_a_reviewed_pr_is_a_request_too(env):
    await _reviewed(env)
    env["github"].add(make_pr(7, SHA2))
    env["chat"].post(URL, thread=T2, time=LATER)
    summary = await _run(env)
    assert summary["tasks_created"] == 1
    assert "trigger: rereview" in env["tasks"].created[-1]["body"]


async def test_a_plain_repost_without_new_commits_gets_no_changes(env):
    # 2026-10-13: these were dismissed by the agent with no reply at all.
    await _reviewed(env)
    env["chat"].post(URL, thread=T2, time=LATER)
    summary = await _run(env)
    assert summary["tasks_created"] == 0
    assert env["chat"].replies[-1][1:] == (T2, f"<{URL}|#7>: No changes?")


async def test_a_new_message_while_a_review_runs_says_so_in_its_thread(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    row = await env["store"].get(TENANT, REPO, 7)
    row.status = "reviewing"
    await env["store"].save(row)
    env["chat"].post(f"re-review {URL}", thread=T2, time=LATER)
    await _run(env)
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.followup is True and row.pending_trigger == "rereview"
    assert env["chat"].replies[-1][1] == T2
    assert "already running" in env["chat"].replies[-1][2]


async def test_a_new_message_about_a_pr_the_operator_stopped_is_still_ignored(env):
    await _reviewed(env)
    from robothor.pr_review.intake import OPERATOR_SKIP_NOTE

    row = await env["store"].get(TENANT, REPO, 7)
    row.status, row.error = "closed", OPERATOR_SKIP_NOTE
    await env["store"].save(row)
    env["github"].add(make_pr(7, SHA2))
    env["chat"].post(f"re-review {URL}", thread=T2, time=LATER)
    summary = await _run(env)
    assert summary["tasks_created"] == 0


# ── The author answered a finding on GitHub ─────────────────────────────
# Team feedback 2026-10-08: "acknowledge replies". When the author replies
# to one of our findings ("out of scope", "not needed") the reviewer must
# look again, even with no new commits — never answer "No changes?".


def _thread(*, ours_last: bool = False) -> list[dict]:
    out = [
        {
            "id": 77,
            "user": {"login": "genus-bot", "type": "User"},
            "body": "missing retry",
            "created_at": "2026-10-05T09:00:00Z",
        },
        {
            "id": 78,
            "in_reply_to_id": 77,
            "user": {"login": "alice", "type": "User"},
            "body": "out of scope for this ticket",
            "created_at": "2026-10-05T09:30:00Z",
        },
    ]
    if ours_last:
        out.append(
            {
                "id": 79,
                "in_reply_to_id": 77,
                "user": {"login": "genus-bot", "type": "User"},
                "body": "**Acknowledged**",
                "created_at": "2026-10-05T09:40:00Z",
            }
        )
    return out


async def _reviewed_with_finding(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}")
    await _run(env)
    await _finish(env)
    row = await env["store"].get(TENANT, REPO, 7)
    row.last_review = {
        "issues": [{"comment_id": 77, "severity": "major", "title": "missing retry"}]
    }
    await env["store"].save(row)


async def test_a_rereview_request_with_an_answered_finding_reviews_without_new_commits(env):
    await _reviewed_with_finding(env)
    env["github"].thread_comments[(REPO, 7)] = _thread()
    env["chat"].post("please re-review", reply=True, time=LATER)
    summary = await _run(env, now=NOW + timedelta(minutes=3))
    assert summary["tasks_created"] == 1
    assert not env["chat"].replies or "No changes" not in env["chat"].replies[-1][2]


async def test_an_answered_finding_is_noticed_without_any_chat_message(env):
    await _reviewed_with_finding(env)
    env["github"].thread_comments[(REPO, 7)] = _thread()
    summary = await _run(env, now=NOW + timedelta(minutes=10))
    assert summary["tasks_created"] == 1


async def test_a_thread_we_already_answered_triggers_nothing(env):
    await _reviewed_with_finding(env)
    env["github"].thread_comments[(REPO, 7)] = _thread(ours_last=True)
    summary = await _run(env, now=NOW + timedelta(minutes=10))
    assert summary["tasks_created"] == 0


# ── More than one Chat space ────────────────────────────────────────────
# 2026-10-08: a second review channel ("Ecommerce PR Reviews"). Every space
# in ROBOTHOR_PR_REVIEW_CHAT_SPACE (comma-separated) is watched the same way,
# and a pull request's answers go back to the space it was posted in.

B = "spaces/BBBB"


def _two_spaces():
    return _cfg(chat_space="spaces/AAAA, spaces/BBBB")


def test_the_config_reads_a_list_of_spaces():
    assert _two_spaces().chat_spaces == ("spaces/AAAA", "spaces/BBBB")
    assert _cfg().chat_spaces == ("spaces/AAAA",)


async def test_a_link_in_the_second_space_is_claimed_and_answered_there(env):
    env["github"].add(make_pr(7, SHA1))
    msg = env["chat"].post(f"please review {URL}", space=B)
    summary = await _run(env, _two_spaces())
    assert summary["tasks_created"] == 1
    assert (msg["name"], "\U0001f440") in env["chat"].reactions
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_space == B and row.chat_thread == f"{B}/threads/t1"
    await _finish(env)
    env["chat"].post("ptal", reply=True, space=B, time="2026-10-05T10:05:00.000000Z")
    await _run(env, _two_spaces(), now=NOW + timedelta(minutes=3))
    assert env["chat"].replies[-1][:2] == (B, f"{B}/threads/t1")


async def test_each_space_keeps_its_own_cursor_and_the_first_keeps_the_old_one(env):
    env["github"].add(make_pr(7, SHA1))
    await env["store"].set_cursor(TENANT, "chat", "2026-10-05T10:30:00.000000Z")
    env["chat"].post(f"review {URL}", time="2026-10-05T10:00:00.000000Z")  # before cursor
    env["github"].add(make_pr(8, SHA2))
    env["chat"].post(
        f"review https://github.com/{REPO}/pull/8", space=B, time="2026-10-05T10:20:00.000000Z"
    )
    summary = await _run(env, _two_spaces())
    assert summary["tasks_created"] == 1  # only the new space's message; the old one was seen
    assert await env["store"].get(TENANT, REPO, 7) is None
    assert await env["store"].get_cursor(TENANT, f"chat:{B}")


# ── Queue order ─────────────────────────────────────────────────────────
# list_pending sorted by updated_at, which moves whenever a row is touched for
# any reason: a request could lose its place to a newer one. It is ordered by
# when the request was made.


async def test_a_request_keeps_its_place_when_its_row_is_touched(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].add(make_pr(8, SHA1))
    env["chat"].post(f"review {URL}", time="2026-10-05T10:01:00.000000Z")
    env["chat"].post(
        f"review https://github.com/{REPO}/pull/8",
        thread="spaces/AAAA/threads/t8",
        time="2026-10-05T10:02:00.000000Z",
    )
    cfg = _cfg(max_concurrent=0)  # hold everything in the queue
    await _run(env, cfg, now=NOW)
    first = await env["store"].get(TENANT, REPO, 7)
    assert first.requested_at is not None
    first.title = "touched after #8 was requested"
    await env["store"].save(first)
    pending = await env["store"].list_pending(TENANT)
    assert [r.number for r in pending] == [7, 8]
    await _run(env, _cfg(max_concurrent=1), now=NOW + timedelta(minutes=1))
    assert [t["spec"].row.number for t in env["tasks"].created] == [7]


async def test_requested_at_is_set_when_a_trigger_is_raised_and_kept_on_later_touches(env):
    from robothor.pr_review.intake import _raise_trigger

    row = PrReviewRow(tenant_id=TENANT, repo=REPO, number=7)
    assert _raise_trigger(row, "new_head", NOW)
    assert row.requested_at == NOW
    # A stronger request on a row already waiting keeps the original time.
    assert _raise_trigger(row, "rereview", NOW + timedelta(minutes=5))
    assert row.requested_at == NOW


# ── Watching off: a pull request is followed once someone asked ──────

_ASKED = {"bot_login": "review-bot", "chat_space": ""}


async def test_with_watching_off_an_unasked_pull_request_is_not_reviewed(env):
    env["github"].add(make_pr(7, SHA1))
    summary = await _run(env, _cfg(**_ASKED))
    assert summary["tasks_created"] == 0
    assert await env["store"].get(TENANT, REPO, 7) is None


async def test_a_requested_pull_request_is_rereviewed_on_a_new_push(env):
    """GitHub drops the review request once the review is posted, so the
    request alone cannot bring the next push back: the row is followed."""
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 1
    await _finish(env)
    env["github"].requested = []
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 0  # same head
    env["github"].add(make_pr(7, SHA2))
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 1
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 0  # task open for SHA2
    assert [t["spec"].head_sha for t in env["tasks"].created] == [SHA1, SHA2]
    assert env["tasks"].created[1]["spec"].trigger == "new_head"


async def test_a_pull_request_posted_in_chat_is_rereviewed_on_a_new_push(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"please review {URL}")
    assert (await _run(env))["tasks_created"] == 1
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    later = NOW + timedelta(minutes=4)
    assert (await _run(env, now=later))["tasks_created"] == 1
    assert env["tasks"].created[1]["spec"].head_sha == SHA2


async def test_an_operator_requested_pull_request_is_rereviewed_on_a_new_push(env):
    env["github"].add(make_pr(7, SHA1))
    cfg = _cfg(**_ASKED)
    assert (await _intake(env, cfg).request(f"{REPO}#7"))["requested"]["status"] == "queued"
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    assert (await _run(env, cfg))["tasks_created"] == 1


async def test_a_pull_request_found_by_watching_is_not_followed_until_asked(env):
    env["github"].add(make_pr(7, SHA1))
    assert (await _run(env, _cfg(watch_repos=True, **_ASKED)))["tasks_created"] == 1
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 0  # watching is off now
    env["github"].requested = [(REPO, 7)]
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 1
    assert (await env["store"].get(TENANT, REPO, 7)).source == "review_request"
    await _finish(env, sha=SHA2)
    env["github"].requested = []
    env["github"].add(make_pr(7, "3" * 40))
    assert (await _run(env, _cfg(**_ASKED)))["tasks_created"] == 1


async def test_a_request_while_watching_marks_the_pull_request_as_asked(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    await _run(env, _cfg(watch_repos=True, **_ASKED))
    assert (await env["store"].get(TENANT, REPO, 7)).source == "review_request"


async def test_a_followed_pull_request_the_operator_stopped_stays_stopped(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env)
    env["github"].requested = []
    await _intake(env, cfg).skip(f"{REPO}#7")
    env["github"].add(make_pr(7, SHA2))
    assert (await _run(env, cfg))["tasks_created"] == 0
    assert (await env["store"].get(TENANT, REPO, 7)).status == "closed"


async def test_a_followed_pull_request_that_closed_is_left_alone(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env)
    env["github"].requested = []
    env["github"].add(make_pr(7, SHA2, state="closed"))
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 0 and summary["errors"] == []


async def test_one_failing_repo_does_not_stop_the_other_followed_ones(env):
    env["github"].add(make_pr(7, SHA1))
    env["github"].add(make_pr(5, SHA1, repo="other/gadgets"), repo="other/gadgets")
    env["github"].requested = [(REPO, 7), ("other/gadgets", 5)]
    cfg = _cfg(**_ASKED)
    assert (await _run(env, cfg))["tasks_created"] == 2
    await _finish(env)
    row = await env["store"].get(TENANT, "other/gadgets", 5)
    row.status, row.last_reviewed_sha = "approved", SHA1
    await env["store"].save(row)
    env["github"].requested = []
    env["github"].add(make_pr(7, SHA2))
    env["github"].add(make_pr(5, SHA2, repo="other/gadgets"), repo="other/gadgets")
    env["github"].fail_list = {REPO}
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert any(REPO in e for e in summary["errors"])
    assert env["tasks"].created[-1]["spec"].row.repo == "other/gadgets"


async def test_pg_store_list_followed_is_the_open_rows_someone_asked_for(monkeypatch):
    from robothor.pr_review.store import PgStore

    seen = []
    store = PgStore()
    monkeypatch.setattr(
        store, "_select", lambda tenant, where, params, *order: seen.append((where, params)) or []
    )
    assert await store.list_followed(TENANT) == []
    where, params = seen[0]
    assert "status <> 'closed'" in where and "chat_thread <> ''" in where
    assert set(params[0]) == {"review_request", "chat", "operator"}


async def test_a_followed_pull_request_that_merged_is_retired_and_its_repo_no_longer_listed(env):
    """Asked, approved, merged at that head: the row must not keep its
    repository on the every-tick listing for ever."""
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env, status="approved")
    env["github"].requested = []
    env["github"].add(make_pr(7, SHA1, state="closed"))
    listed: list[str] = []
    real = env["github"].list_open_prs

    async def counting(repo):
        listed.append(repo)
        return await real(repo)

    env["github"].list_open_prs = counting
    await _run(env, cfg)
    assert (await env["store"].get(TENANT, REPO, 7)).status == "closed"
    assert listed == [REPO]
    await _run(env, cfg)
    assert listed == [REPO]  # nothing followed there any more


async def test_a_followed_pull_request_missing_from_a_capped_listing_is_kept(env):
    """The listing is capped; a pull request it left out but that is still
    open is not retired."""
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env, status="approved")
    env["github"].requested = []

    async def empty(repo):
        return []

    env["github"].list_open_prs = empty
    await _run(env, cfg)
    assert (await env["store"].get(TENANT, REPO, 7)).status == "approved"


async def test_a_still_requested_pull_request_is_not_looked_up_on_every_run(env):
    """A review request stays on GitHub while a pull request is a draft or
    waits for its turn. Its repository is listed anyway for the rows being
    followed, so the request must be answered from that listing: one lookup
    per open request on every run uses the hourly API quota on its own."""
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env, status="approved")
    looked_up: list[tuple[str, int]] = []
    real = env["github"].get_pr

    async def counting(repo, number):
        looked_up.append((repo, number))
        return await real(repo, number)

    env["github"].get_pr = counting
    await _run(env, cfg)
    await _run(env, cfg)
    assert looked_up == []
    assert (await env["store"].get(TENANT, REPO, 7)).status == "approved"


async def test_a_new_request_in_a_listed_repository_needs_no_lookup(env):
    """A second pull request of a repository already listed for a followed
    row is in that listing too."""
    env["github"].add(make_pr(7, SHA1))
    env["github"].requested = [(REPO, 7)]
    cfg = _cfg(**_ASKED)
    await _run(env, cfg)
    await _finish(env, status="approved")
    env["github"].add(make_pr(8, SHA2))
    env["github"].requested = [(REPO, 7), (REPO, 8)]
    looked_up: list[tuple[str, int]] = []
    real = env["github"].get_pr

    async def counting(repo, number):
        looked_up.append((repo, number))
        return await real(repo, number)

    env["github"].get_pr = counting
    intake = Intake(
        cfg,
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"],
        now=NOW,
    )
    await intake._poll_github()
    assert looked_up == []
    row = await env["store"].get(TENANT, REPO, 8)
    assert row is not None and row.source == "review_request"
