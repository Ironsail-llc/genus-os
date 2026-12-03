"""Watching every repository of a GitHub organisation.

``ROBOTHOR_PR_REVIEW_WATCH_ORGS`` watches every repository the token can read
in the named organisations, so a new repository is reviewed from its first
pull request with no configuration change. The pull requests already open
when an organisation is first watched are baselined — recorded, not
reviewed — until their head moves, someone asks for the bot's review, or
they are linked in Chat. With the setting empty nothing changes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from robothor.pr_review.config import ReviewerConfig
from robothor.pr_review.intake import Intake
from robothor.pr_review.store import MemoryStore, PrReviewRow
from robothor.pr_review.tests.fakes import FakeChat, FakeGitHub, FakeTasks, make_pr

TENANT = "test-tenant"
NOW = datetime(2026, 10, 5, 10, 30, tzinfo=UTC)
SHA1 = "1" * 40
SHA2 = "2" * 40
SHA3 = "3" * 40
WIDGETS = "acme/widgets"
GADGETS = "acme/gadgets"
SECRET = "acme/secret"
OTHER = "globex/tools"
OUTSIDE = "initech/tools"
SPACE = "spaces/AAAAlisted"
BOT = "review-bot"
EYES = "\U0001f440"


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chat_time(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@pytest.fixture
def env():
    return {
        "store": MemoryStore(),
        "github": FakeGitHub(),
        "chat": FakeChat(),
        "tasks": FakeTasks(),
    }


def _add(env, repo, number, head, **kw):
    env["github"].add(make_pr(number, head, repo=repo, **kw), repo=repo)


def _cfg(**kw):
    base = {"watch_orgs": ("acme",), "bot_login": BOT}
    base.update(kw)
    return ReviewerConfig(**base)


async def _run(env, cfg, now=NOW, chat=False):
    intake = Intake(
        cfg,
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"] if chat else None,
        now=now,
    )
    return await intake.run()


async def _row(env, repo, number):
    return await env["store"].get(TENANT, repo, number)


async def _cursor(env, org):
    text = await env["store"].get_cursor(TENANT, f"github:org:{org}")
    return json.loads(text) if text else None


def _specs(env):
    return [t["spec"] for t in env["tasks"].created]


# ── 1. The first tick baselines what is already open ────────────────────


async def test_the_first_tick_baselines_open_prs_and_reviews_none(env):
    _add(env, WIDGETS, 7, SHA1)
    _add(env, GADGETS, 3, SHA2)
    summary = await _run(env, _cfg())
    assert summary["tasks_created"] == 0
    assert summary["baselined"] == 2
    for repo, number, head in ((WIDGETS, 7, SHA1), (GADGETS, 3, SHA2)):
        row = await _row(env, repo, number)
        assert row.source == "baseline" and row.status == "pending"
        assert row.head_sha == head and row.queued_sha == head
        assert row.last_reviewed_sha == "" and row.pending_trigger == ""
    cursor = await _cursor(env, "acme")
    assert datetime.fromisoformat(cursor["since"]) == NOW - timedelta(minutes=10)
    assert datetime.fromisoformat(cursor["polled_at"]) == NOW
    assert sorted(cursor["repos"]) == [GADGETS, WIDGETS]
    assert cursor["open_prs"] == 2
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 0 and summary["triggers"] == 0
    assert summary["baselined"] == 0
    assert datetime.fromisoformat((await _cursor(env, "acme"))["since"]) == NOW - timedelta(
        minutes=10
    )
    assert datetime.fromisoformat((await _cursor(env, "acme"))["polled_at"]) == NOW + timedelta(
        minutes=2
    )


async def test_a_push_to_a_baselined_pr_gets_one_full_review(env):
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, _cfg())
    _add(env, WIDGETS, 7, SHA2)
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 1
    [spec] = _specs(env)
    assert spec.head_sha == SHA2 and spec.mode == "full"
    await _run(env, _cfg(), now=NOW + timedelta(minutes=4))
    assert len(env["tasks"].created) == 1


# ── 2. What appears after the watch started ─────────────────────────────


async def test_a_pr_opened_after_the_baseline_in_a_new_repo_is_reviewed_at_once(env):
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, _cfg())
    _add(env, "acme/brand-new", 1, SHA2, created_at=_iso(NOW + timedelta(minutes=5)))
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=6))
    assert summary["tasks_created"] == 1
    [spec] = _specs(env)
    assert spec.row.repo == "acme/brand-new" and spec.row.number == 1
    assert spec.mode == "full"


async def test_a_pr_opened_just_before_the_first_tick_finished_is_still_reviewed(env):
    """``since`` sits ten minutes before the first tick, so a pull request
    opened while that tick ran is never lost between the two."""
    await _run(env, _cfg())
    _add(env, GADGETS, 4, SHA2, created_at=_iso(NOW - timedelta(minutes=1)))
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 1


async def test_an_old_pr_in_a_newly_visible_repo_is_baselined_not_reviewed(env):
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, _cfg())
    # Transferred in, unarchived, or newly readable: open since long ago.
    _add(env, "acme/moved-in", 2, SHA2, created_at=_iso(NOW - timedelta(days=30)))
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=6))
    assert summary["tasks_created"] == 0
    assert summary["baselined"] == 1
    row = await _row(env, "acme/moved-in", 2)
    assert row.source == "baseline" and row.queued_sha == SHA2


async def test_a_draft_open_at_baseline_is_reviewed_when_it_becomes_ready(env):
    _add(env, WIDGETS, 9, SHA1, draft=True)
    summary = await _run(env, _cfg())
    assert summary["tasks_created"] == 0
    await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert env["tasks"].created == []
    _add(env, WIDGETS, 9, SHA1, draft=False)
    summary = await _run(env, _cfg(), now=NOW + timedelta(days=3))
    assert summary["tasks_created"] == 1
    [spec] = _specs(env)
    assert spec.row.number == 9 and spec.mode == "full"


async def test_a_draft_opened_after_the_baseline_is_reviewed_when_ready(env):
    await _run(env, _cfg())
    _add(env, WIDGETS, 11, SHA1, draft=True, created_at=_iso(NOW + timedelta(minutes=1)))
    await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert env["tasks"].created == []
    _add(env, WIDGETS, 11, SHA1, draft=False, created_at=_iso(NOW + timedelta(minutes=1)))
    summary = await _run(env, _cfg(), now=NOW + timedelta(days=3))
    assert summary["tasks_created"] == 1


# ── 3. Asking for the review always wins ────────────────────────────────


async def test_a_pr_requesting_the_bot_at_baseline_time_is_reviewed(env):
    _add(env, WIDGETS, 7, SHA1)
    _add(env, GADGETS, 3, SHA2)
    env["github"].requested = [(WIDGETS, 7)]
    summary = await _run(env, _cfg())
    assert summary["tasks_created"] == 1
    assert _specs(env)[0].row.number == 7
    assert (await _row(env, GADGETS, 3)).source == "baseline"
    assert (await _row(env, WIDGETS, 7)).source != "baseline"


async def test_a_later_review_request_on_a_baselined_pr_is_reviewed(env):
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, _cfg())
    env["github"].requested = [(WIDGETS, 7)]
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 1
    [spec] = _specs(env)
    assert spec.head_sha == SHA1 and spec.mode == "full"
    assert (await _row(env, WIDGETS, 7)).source == "review_request"


async def test_a_review_request_on_a_baselined_pr_counts_even_when_the_org_search_fails(env):
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, _cfg())
    env["github"].fail_orgs = {"acme"}
    env["github"].requested = [(WIDGETS, 7)]
    summary = await _run(env, _cfg(), now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 1


async def test_a_chat_link_to_a_baselined_pr_gets_a_full_review(env):
    cfg = _cfg(chat_space=SPACE)
    _add(env, WIDGETS, 7, SHA1)
    await _run(env, cfg, chat=True)
    assert env["tasks"].created == []
    msg = env["chat"].post(
        f"please review https://github.com/{WIDGETS}/pull/7",
        space=SPACE,
        time=_chat_time(NOW + timedelta(minutes=1)),
    )
    summary = await _run(env, cfg, now=NOW + timedelta(minutes=2), chat=True)
    assert summary["tasks_created"] == 1
    [spec] = _specs(env)
    assert spec.mode == "full" and spec.head_sha == SHA1
    assert (msg["name"], EYES) in env["chat"].reactions


# ── 4. Excluded repositories ────────────────────────────────────────────


async def test_an_excluded_repo_is_never_watched_through_the_org(env):
    cfg = _cfg(exclude_repos=("acme/secret",))
    _add(env, "Acme/Secret", 4, SHA1)
    summary = await _run(env, cfg)
    assert summary["baselined"] == 0
    _add(env, "Acme/Secret", 5, SHA2, created_at=_iso(NOW + timedelta(minutes=1)))
    summary = await _run(env, cfg, now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 0
    assert await _row(env, SECRET, 4) is None and await _row(env, SECRET, 5) is None
    assert "Acme/Secret" not in (await _cursor(env, "acme"))["repos"]


async def test_an_owner_rule_chat_link_to_an_excluded_repo_is_ignored(env):
    # A listed repository of the same owner makes the owner rule apply.
    cfg = _cfg(watch_orgs=(), repos=(WIDGETS,), chat_space=SPACE, exclude_repos=(SECRET.upper(),))
    _add(env, SECRET, 4, SHA1)
    msg = env["chat"].post(f"review https://github.com/{SECRET}/pull/4", space=SPACE)
    summary = await _run(env, cfg, chat=True)
    assert summary["tasks_created"] == 0
    assert await _row(env, SECRET, 4) is None
    assert (msg["name"], EYES) not in env["chat"].reactions


async def test_an_already_tracked_pr_in_an_excluded_repo_still_counts_in_chat(env):
    cfg = _cfg(watch_orgs=(), repos=(WIDGETS,), chat_space=SPACE, exclude_repos=(SECRET,))
    _add(env, SECRET, 5, SHA1)
    await env["store"].save(
        PrReviewRow(
            tenant_id=TENANT,
            repo=SECRET,
            number=5,
            url=f"https://github.com/{SECRET}/pull/5",
            source="review_request",
        )
    )
    msg = env["chat"].post(f"review https://github.com/{SECRET}/pull/5", space=SPACE)
    summary = await _run(env, cfg, chat=True)
    assert summary["tasks_created"] == 1
    assert (msg["name"], EYES) in env["chat"].reactions


async def test_a_listed_repo_is_watched_per_repo_even_if_excluded(env):
    cfg = _cfg(repos=(WIDGETS,), watch_repos=True, exclude_repos=(WIDGETS,))
    _add(env, WIDGETS, 7, SHA1)
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert env["github"].listed == [WIDGETS]


# ── 5. Failures ─────────────────────────────────────────────────────────


async def test_a_failed_org_search_baselines_nothing_and_the_rest_still_runs(env):
    cfg = _cfg(watch_orgs=("acme", "globex"), repos=(OUTSIDE,), watch_repos=True)
    env["github"].fail_orgs = {"acme"}
    _add(env, WIDGETS, 7, SHA1)
    _add(env, OTHER, 2, SHA2)
    _add(env, OUTSIDE, 3, SHA3)
    summary = await _run(env, cfg)
    assert [e for e in summary["errors"] if e.startswith("github org acme")]
    assert await _row(env, WIDGETS, 7) is None
    assert await _cursor(env, "acme") is None
    assert (await _row(env, OTHER, 2)).source == "baseline"
    assert await _cursor(env, "globex") is not None
    assert summary["tasks_created"] == 1
    assert _specs(env)[0].row.repo == OUTSIDE
    # The next tick that completes is the first sight: it baselines.
    env["github"].fail_orgs = set()
    summary = await _run(env, cfg, now=NOW + timedelta(minutes=2))
    assert summary["tasks_created"] == 0
    assert (await _row(env, WIDGETS, 7)).source == "baseline"


# ── 6. Listed repositories ──────────────────────────────────────────────


async def test_a_listed_repo_in_a_watched_org_is_covered_by_the_org_search(env):
    cfg = _cfg(
        repos=("Acme/Widgets",), watch_repos=True, repo_ticket_prefixes=(("Acme/Widgets", "WID"),)
    )
    _add(env, WIDGETS, 7, SHA1)
    summary = await _run(env, cfg)
    assert env["github"].listed == []
    # A watched listed repository was watched before the organisation was:
    # its pull requests are reviewed, never baselined.
    assert summary["tasks_created"] == 1 and summary["baselined"] == 0
    [spec] = _specs(env)
    assert spec.row.repo == "Acme/Widgets"
    assert cfg.prefixes_for(spec.row.repo) == ("WID",)
    assert env["github"].listed == []


async def test_a_listed_repo_outside_the_watched_orgs_behaves_as_before(env):
    cfg = _cfg(repos=(OUTSIDE,), watch_repos=True)
    _add(env, OUTSIDE, 3, SHA1)
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert env["github"].listed == [OUTSIDE]
    assert (await _row(env, OUTSIDE, 3)).source == "github"


async def test_without_watched_orgs_the_org_search_is_never_called(env):
    cfg = ReviewerConfig(repos=(WIDGETS,), watch_repos=True, bot_login=BOT)
    _add(env, WIDGETS, 7, SHA1)
    summary = await _run(env, cfg)
    assert env["github"].org_calls == []
    assert summary["tasks_created"] == 1
    assert summary["baselined"] == 0


async def test_watched_orgs_without_a_token_is_an_error(env):
    intake = Intake(_cfg(bot_login=""), env["store"], TENANT, tasks=env["tasks"], now=NOW)
    summary = await intake.run()
    assert any("GITHUB_TOKEN" in e for e in summary["errors"])


async def test_a_listed_repo_is_still_polled_when_its_org_search_fails(env):
    cfg = _cfg(repos=(WIDGETS,), watch_repos=True)
    env["github"].fail_orgs = {"acme"}
    _add(env, WIDGETS, 7, SHA1)
    summary = await _run(env, cfg)
    assert [e for e in summary["errors"] if e.startswith("github org acme")]
    assert env["github"].listed == [WIDGETS]
    assert summary["tasks_created"] == 1
    assert (await _row(env, WIDGETS, 7)).source == "github"


async def test_a_listed_but_unwatched_repo_in_a_watched_org_is_baselined(env):
    """Listed only for its prefixes (``watch_repos`` off): the organisation is
    what starts watching it, so its open pull requests are baselined."""
    cfg = _cfg(repos=(WIDGETS,), watch_repos=False)
    _add(env, WIDGETS, 7, SHA1)
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 0 and summary["baselined"] == 1
