"""Watching every Google Chat space the reviewer's account is a member of.

``ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES`` adds the account's spaces to the
explicit ``ROBOTHOR_PR_REVIEW_CHAT_SPACE`` list, so adding the bot to a space
is all it takes. An explicit list without it behaves exactly as before.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from robothor.pr_review.config import ReviewerConfig
from robothor.pr_review.intake import Intake
from robothor.pr_review.store import MemoryStore, PrReviewRow
from robothor.pr_review.tests.fakes import REPO, FakeChat, FakeGitHub, FakeTasks, make_pr

TENANT = "test-tenant"
NOW = datetime(2026, 10, 5, 10, 30, tzinfo=UTC)
SHA1 = "1" * 40
SHA2 = "2" * 40
URL = f"https://github.com/{REPO}/pull/7"
EYES = "\U0001f440"

LISTED = "spaces/AAAAlisted"
D1 = "spaces/AAAAexample1"
D2 = "spaces/AAAAexample2"
D3 = "spaces/AAAAexample3"


def _fmt(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@pytest.fixture
def env():
    return {
        "store": MemoryStore(),
        "github": FakeGitHub(),
        "chat": FakeChat(),
        "tasks": FakeTasks(),
    }


def _cfg(**kw):
    base = {"repos": (REPO,), "watch_repos": False, "chat_space": LISTED}
    base.update(kw)
    return ReviewerConfig(**base)


def _all(**kw):
    """Every space the account is in, and no explicit list."""
    return _cfg(chat_space="", chat_all_spaces=True, **kw)


async def _run(env, cfg, now=NOW, **kw):
    intake = Intake(
        cfg,
        env["store"],
        TENANT,
        tasks=env["tasks"],
        github=env["github"],
        chat=env["chat"],
        now=now,
        **kw,
    )
    return await intake.run()


async def _finish(env, number=7, sha=SHA1):
    row = await env["store"].get(TENANT, REPO, number)
    row.status = "changes_requested"
    row.last_reviewed_sha = sha
    await env["store"].save(row)


def _polled_spaces(chat: FakeChat, start: int = 0) -> list[str]:
    return [space for space, _ in chat.polled[start:]]


# ── Discovered spaces are watched like listed ones ──────────────────────


async def test_a_pr_link_in_a_discovered_space_is_claimed_and_answered_there(env):
    env["github"].add(make_pr(7, SHA1))
    env["chat"].join(D1, "Team reviews")
    msg = env["chat"].post(f"please review {URL}", space=D1)
    summary = await _run(env, _all())
    assert summary["tasks_created"] == 1
    assert (msg["name"], EYES) in env["chat"].reactions
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_space == D1 and row.chat_thread == f"{D1}/threads/t1"
    await _finish(env)
    env["chat"].post("ptal", reply=True, space=D1, time="2026-10-05T10:05:00.000000Z")
    await _run(env, _all(), now=NOW + timedelta(minutes=3))
    assert env["chat"].replies[-1][:2] == (D1, f"{D1}/threads/t1")


async def test_the_first_listed_space_keeps_its_cursor_and_discovered_ones_get_their_own(env):
    cfg = _cfg(chat_space=LISTED, chat_all_spaces=True)
    env["chat"].join(LISTED)
    env["chat"].join(D1)
    await env["store"].set_cursor(TENANT, "chat", "2026-10-05T10:30:00.000000Z")
    env["github"].add(make_pr(7, SHA1))
    env["github"].add(make_pr(8, SHA2))
    # Before the listed space's cursor: already handled, never re-read.
    env["chat"].post(f"review {URL}", space=LISTED, time="2026-10-05T10:00:00.000000Z")
    env["chat"].post(
        f"review https://github.com/{REPO}/pull/8", space=D1, time="2026-10-05T10:20:00.000000Z"
    )
    summary = await _run(env, cfg)
    assert summary["tasks_created"] == 1
    assert await env["store"].get(TENANT, REPO, 7) is None
    assert (await env["store"].get(TENANT, REPO, 8)).chat_space == D1
    assert await env["store"].get_cursor(TENANT, f"chat:{D1}")
    assert await env["store"].get_cursor(TENANT, f"chat:{LISTED}") == ""
    assert await env["store"].get_cursor(TENANT, "chat") == "2026-10-05T10:30:00.000000Z"


async def test_with_all_spaces_off_only_the_listed_spaces_are_polled(env):
    env["chat"].join(LISTED)
    env["chat"].join(D1)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space=D1)
    summary = await _run(env, _cfg(chat_space=LISTED))
    assert env["chat"].list_spaces_calls == 0
    assert set(_polled_spaces(env["chat"])) == {LISTED}
    assert summary["tasks_created"] == 0


async def test_direct_messages_and_group_chats_are_not_polled(env):
    env["chat"].join("spaces/AAAAdirect", space_type="DIRECT_MESSAGE")
    env["chat"].join("spaces/AAAAgroup", space_type="GROUP_CHAT")
    env["chat"].join(D1)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space="spaces/AAAAdirect")
    summary = await _run(env, _all())
    assert _polled_spaces(env["chat"]) == [D1]
    assert summary["tasks_created"] == 0


async def test_an_excluded_space_is_skipped_and_a_listed_space_is_always_polled(env):
    # LISTED is not in the account's spaces as listed, and is even excluded:
    # an explicit entry wins over discovery either way.
    cfg = _cfg(chat_space=LISTED, chat_all_spaces=True, chat_exclude_spaces=(D2, LISTED))
    env["chat"].join(D1)
    env["chat"].join(D2)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space=D2)
    summary = await _run(env, cfg)
    assert sorted(_polled_spaces(env["chat"])) == sorted([LISTED, D1])
    assert summary["tasks_created"] == 0


# ── The discovery cache ─────────────────────────────────────────────────


async def test_the_space_list_is_refreshed_at_most_every_ten_minutes(env):
    env["chat"].join(D1)
    await _run(env, _all(), now=NOW)
    assert env["chat"].list_spaces_calls == 1
    await _run(env, _all(), now=NOW + timedelta(minutes=5))
    assert env["chat"].list_spaces_calls == 1
    assert _polled_spaces(env["chat"]) == [D1, D1]  # the cached list is still polled
    await _run(env, _all(), now=NOW + timedelta(minutes=11))
    assert env["chat"].list_spaces_calls == 2


async def test_a_failed_space_list_uses_the_cache_and_github_and_dispatch_still_run(env):
    cfg = _all(watch_repos=True)
    env["chat"].join(D1)
    await _run(env, cfg, now=NOW)
    env["chat"].fail_list_spaces = True
    env["github"].add(make_pr(8, SHA1))
    env["github"].add(make_pr(9, SHA2))
    env["chat"].post(
        f"review https://github.com/{REPO}/pull/8", space=D1, time="2026-10-05T10:35:00.000000Z"
    )
    summary = await _run(env, cfg, now=NOW + timedelta(minutes=11))
    assert len([e for e in summary["errors"] if "chat spaces list" in e]) == 1
    assert (await env["store"].get(TENANT, REPO, 8)).chat_space == D1
    assert await env["store"].get(TENANT, REPO, 9) is not None
    assert summary["tasks_created"] == 2


async def test_a_failed_first_space_list_polls_only_the_listed_spaces(env):
    env["chat"].join(D1)
    env["chat"].fail_list_spaces = True
    summary = await _run(env, _cfg(chat_space=LISTED, chat_all_spaces=True))
    assert _polled_spaces(env["chat"]) == [LISTED]
    assert len([e for e in summary["errors"] if "chat spaces list" in e]) == 1


async def test_one_failing_space_does_not_stop_the_others_or_github(env):
    cfg = _all(watch_repos=True)
    env["chat"].join(D1)
    env["chat"].join(D2)
    env["chat"].fail_spaces = {D1}
    await env["store"].set_cursor(TENANT, f"chat:{D1}", "2026-10-05T10:10:00.000000Z")
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review https://github.com/{REPO}/pull/7", space=D2)
    summary = await _run(env, cfg)
    assert (await env["store"].get(TENANT, REPO, 7)).chat_space == D2
    assert summary["tasks_created"] == 1
    assert any(D1 in e for e in summary["errors"])
    assert await env["store"].get_cursor(TENANT, f"chat:{D1}") == "2026-10-05T10:10:00.000000Z"


async def test_a_newly_joined_or_rejoined_space_starts_at_the_lookback(env):
    env["chat"].join(D1)
    await _run(env, _all(), now=NOW)
    # D2 was watched once, then the account left it; D3 is brand new.
    await env["store"].set_cursor(TENANT, f"chat:{D2}", "2026-10-01T00:00:00.000000Z")
    env["chat"].join(D2)
    env["chat"].join(D3)
    later = NOW + timedelta(minutes=11)
    start = len(env["chat"].polled)
    await _run(env, _all(), now=later)
    since = dict(env["chat"].polled[start:])
    lookback = _fmt(later - timedelta(minutes=60))
    assert since[D2] == lookback
    assert since[D3] == lookback


async def test_the_first_discovery_keeps_a_space_cursor_it_finds(env):
    env["chat"].join(D1)
    await env["store"].set_cursor(TENANT, f"chat:{D1}", "2026-10-05T10:10:00.000000Z")
    await _run(env, _all(), now=NOW)
    assert dict(env["chat"].polled)[D1] == "2026-10-05T10:09:00.000000Z"  # cursor - overlap


async def test_a_message_without_a_link_in_a_discovered_space_is_seen_and_left_alone(env):
    env["chat"].join(D1)
    msg = env["chat"].post("good morning, all", space=D1)
    await _run(env, _all())
    assert await env["store"].message_seen(TENANT, msg["name"])
    assert env["chat"].reactions == [] and env["chat"].replies == []


# ── The time budget ─────────────────────────────────────────────────────


async def test_discovered_spaces_past_the_budget_are_deferred_to_the_next_tick(env):
    cfg = _cfg(chat_space=LISTED, chat_all_spaces=True)
    for space in (D1, D2, D3):
        env["chat"].join(space)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space=LISTED)
    chat = env["chat"]

    def clock() -> float:
        return 60.0 * len(chat.polled)  # each poll takes a minute

    summary = await _run(env, cfg, clock=clock)
    assert _polled_spaces(chat) == [LISTED, D1]
    assert summary["chat_spaces_deferred"] == 2
    assert summary["tasks_created"] == 1  # dispatch still ran
    start = len(chat.polled)
    summary = await _run(env, cfg, now=NOW + timedelta(minutes=1), clock=clock)
    # Listed first, always; then the discovered spaces from where the last tick stopped.
    assert _polled_spaces(chat, start) == [LISTED, D2]
    assert summary["chat_spaces_deferred"] == 2  # D3, then D1 again
    start = len(chat.polled)
    await _run(env, cfg, now=NOW + timedelta(minutes=2), clock=clock)
    assert _polled_spaces(chat, start) == [LISTED, D3]


async def test_an_explicit_list_alone_reports_nothing_deferred(env):
    summary = await _run(env, _cfg(chat_space=LISTED))
    assert summary["chat_spaces_deferred"] == 0


# ── A pull request already answered in another space ────────────────────


async def test_a_discovered_space_never_moves_a_thread_from_another_space(env):
    cfg = _cfg(chat_space=LISTED, chat_all_spaces=True)
    env["chat"].join(D1)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space=LISTED)
    await _run(env, cfg)
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    replies, created = len(env["chat"].replies), len(env["tasks"].created)
    msg = env["chat"].post(f"re-review {URL}", space=D1, time="2026-10-05T10:10:00.000000Z")
    await _run(env, cfg, now=NOW + timedelta(minutes=3))
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_space == LISTED and row.chat_thread == f"{LISTED}/threads/t1"
    assert len(env["chat"].replies) == replies
    assert (msg["name"], EYES) not in env["chat"].reactions
    # The push is re-reviewed on its own (the pull request was asked for in the
    # listed space); the message from the discovered space requested nothing.
    assert [t["spec"].trigger for t in env["tasks"].created[created:]] == ["new_head"]
    assert await env["store"].message_seen(TENANT, msg["name"])


async def test_a_listed_space_still_moves_the_thread_as_before(env):
    cfg = _cfg(chat_space=f"{LISTED}, {D1}", chat_all_spaces=True)
    env["chat"].join(D1)
    env["github"].add(make_pr(7, SHA1))
    env["chat"].post(f"review {URL}", space=LISTED)
    await _run(env, cfg)
    await _finish(env)
    env["github"].add(make_pr(7, SHA2))
    msg = env["chat"].post(f"re-review {URL}", space=D1, time="2026-10-05T10:10:00.000000Z")
    await _run(env, cfg, now=NOW + timedelta(minutes=3))
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_space == D1 and row.chat_thread == f"{D1}/threads/t1"
    assert (msg["name"], EYES) in env["chat"].reactions
    assert len(env["tasks"].created) == 2


async def test_a_discovered_space_claims_a_tracked_pr_with_no_thread_yet(env):
    await env["store"].save(
        PrReviewRow(tenant_id=TENANT, repo=REPO, number=7, url=URL, source="review_request")
    )
    env["chat"].join(D1)
    env["github"].add(make_pr(7, SHA1))
    msg = env["chat"].post(f"review {URL}", space=D1)
    await _run(env, _all())
    row = await env["store"].get(TENANT, REPO, 7)
    assert row.chat_space == D1 and row.chat_thread == f"{D1}/threads/t1"
    assert (msg["name"], EYES) in env["chat"].reactions


async def test_the_discovery_cache_records_names_and_display_names(env):
    env["chat"].join(D1, "Team reviews")
    await _run(env, _all(), now=NOW)
    cache = json.loads(await env["store"].get_cursor(TENANT, "chat-spaces"))
    assert cache["spaces"] == [{"name": D1, "displayName": "Team reviews"}]
    assert datetime.fromisoformat(cache["at"]) == NOW


# ── Review findings: exclusion and the budget ───────────────────────────


async def test_a_space_taken_off_the_exclude_list_starts_at_the_lookback(env):
    env["chat"].join(D1)
    await _run(env, _all(), now=NOW)
    await env["store"].set_cursor(TENANT, f"chat:{D1}", "2026-10-01T00:00:00.000000Z")
    await _run(env, _all(chat_exclude_spaces=(D1,)), now=NOW + timedelta(minutes=11))
    later = NOW + timedelta(minutes=22)
    start = len(env["chat"].polled)
    await _run(env, _all(), now=later)
    assert dict(env["chat"].polled[start:])[D1] == _fmt(later - timedelta(minutes=60))


async def test_slow_listed_spaces_never_starve_the_discovered_ones(env):
    cfg = _cfg(chat_space=LISTED, chat_all_spaces=True)
    for space in (D1, D2):
        env["chat"].join(space)
    chat = env["chat"]

    def clock() -> float:
        return 100.0 * len(chat.polled)  # the listed space alone spends the budget

    summary = await _run(env, cfg, clock=clock)
    assert _polled_spaces(chat) == [LISTED, D1]
    assert summary["chat_spaces_deferred"] == 1
    start = len(chat.polled)
    await _run(env, cfg, now=NOW + timedelta(minutes=1), clock=clock)
    assert _polled_spaces(chat, start) == [LISTED, D2]
