"""Reviewer configuration defaults."""

from __future__ import annotations


def test_watch_repos_is_off_by_default():
    """Enabling the suite must not review every open PR in the configured repos.

    The default is the reference bot's behaviour: only PRs posted in the Chat
    space or requesting the bot's review are picked up.
    """
    from robothor.pr_review.config import ReviewerConfig
    from robothor.settings.model import PrReviewSettings

    assert ReviewerConfig().watch_repos is False
    assert PrReviewSettings().watch_repos is False


def test_default_clone_root_follows_the_workspace(monkeypatch, tmp_path):
    from pathlib import Path

    from robothor.pr_review.config import ReviewerConfig

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path / "ws"))
    cfg = ReviewerConfig(clone_root="")
    assert cfg.clone_dir("acme/widgets") == Path(
        tmp_path / "ws" / ".genus" / "pr-review" / "repos" / "acme" / "widgets"
    )


def test_three_reviews_run_at_once_with_a_queue_ready_behind_them(monkeypatch):
    from robothor.pr_review.config import ReviewerConfig, load_config
    from robothor.settings.model import PrReviewSettings

    assert PrReviewSettings().workers == 3 and ReviewerConfig().workers == 3
    assert PrReviewSettings().max_concurrent == 6 and ReviewerConfig().max_concurrent == 6
    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_WORKERS", "5")
    from robothor.settings import reset_settings

    reset_settings()
    try:
        assert load_config().workers == 5
    finally:
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_WORKERS")
        reset_settings()


def test_the_status_file_defaults_into_the_workspace_memory(monkeypatch, tmp_path):
    from robothor.pr_review.config import load_config
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path / "ws"))
    reset_settings()
    try:
        assert load_config().status_file == str(
            tmp_path / "ws" / "brain" / "memory" / "pr-reviewer-status.md"
        )
    finally:
        monkeypatch.delenv("ROBOTHOR_WORKSPACE")
        reset_settings()


def test_requires_ticket_only_where_there_are_prefixes_to_match():
    from robothor.pr_review.config import ReviewerConfig

    cfg = ReviewerConfig(
        repos=("acme/widgets",),
        require_ticket=True,
        ticket_prefixes=("ABC",),
        repo_ticket_prefixes=(("other/tools", "TOOL"),),
    )
    assert cfg.requires_ticket("Acme/Widgets")  # listed: unchanged
    assert cfg.requires_ticket("other/tools")  # its own prefixes
    assert not cfg.requires_ticket("other/gadgets")  # neither: nothing to match
    assert not ReviewerConfig(repos=("acme/widgets",)).requires_ticket("acme/widgets")


def test_all_spaces_alone_turns_the_reviewer_and_chat_on():
    from robothor.pr_review.config import ReviewerConfig
    from robothor.settings.model import PrReviewSettings

    default = ReviewerConfig()
    assert default.chat_all_spaces is False and default.chat_exclude_spaces == ()
    assert default.chat_enabled is False and default.configured is False
    assert PrReviewSettings().chat_all_spaces is False
    assert PrReviewSettings().chat_exclude_spaces == ""
    assert ReviewerConfig(chat_space="spaces/AAAAexample1").chat_enabled is True
    cfg = ReviewerConfig(chat_all_spaces=True)
    assert cfg.chat_enabled is True and cfg.configured is True


def test_all_spaces_and_the_exclude_list_are_read_from_settings(monkeypatch):
    from robothor.pr_review.config import load_config
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES", "true")
    monkeypatch.setenv(
        "ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES", "spaces/AAAAexample1, spaces/AAAAexample2"
    )
    reset_settings()
    try:
        cfg = load_config()
        assert cfg.chat_all_spaces is True
        assert cfg.chat_exclude_spaces == ("spaces/AAAAexample1", "spaces/AAAAexample2")
    finally:
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES")
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES")
        reset_settings()


def test_watched_orgs_alone_turn_the_reviewer_on():
    from robothor.pr_review.config import ReviewerConfig
    from robothor.settings.model import PrReviewSettings

    default = ReviewerConfig()
    assert default.watch_orgs == () and default.exclude_repos == ()
    assert PrReviewSettings().watch_orgs == "" and PrReviewSettings().exclude_repos == ""
    assert default.configured is False
    assert not default.lists_owner("acme/widgets")
    cfg = ReviewerConfig(watch_orgs=("acme",))
    assert cfg.configured is True
    assert cfg.lists_owner("Acme/brand-new")
    assert not cfg.lists_owner("globex/tools")


def test_exclude_repos_matches_regardless_of_case():
    from robothor.pr_review.config import ReviewerConfig

    cfg = ReviewerConfig(exclude_repos=("acme/secret",))
    assert cfg.excludes_repo("Acme/Secret")
    assert not cfg.excludes_repo("acme/widgets")
    assert not ReviewerConfig().excludes_repo("acme/secret")


def test_watched_orgs_and_excluded_repos_are_read_from_settings(monkeypatch):
    from robothor.pr_review.config import load_config
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_WATCH_ORGS", "Acme, globex")
    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS", "Acme/Secret, globex/old")
    reset_settings()
    try:
        cfg = load_config()
        assert cfg.watch_orgs == ("acme", "globex")
        assert cfg.exclude_repos == ("acme/secret", "globex/old")
        assert cfg.repos == () and cfg.watch_repos is False
    finally:
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_WATCH_ORGS")
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS")
        reset_settings()


def test_the_ticket_rule_covers_a_watched_organisations_repositories():
    from robothor.pr_review.config import ReviewerConfig

    cfg = ReviewerConfig(
        watch_orgs=("acme",),
        exclude_repos=("acme/secret",),
        require_ticket=True,
        ticket_prefixes=("WID",),
    )
    assert cfg.requires_ticket("Acme/widgets")  # watched through its organisation
    assert not cfg.requires_ticket("acme/secret")  # excluded: only reviewed on request
    assert not cfg.requires_ticket("other/tools")


def test_review_backend_loads_from_env(monkeypatch):
    from robothor.pr_review.config import ReviewerConfig, load_config
    from robothor.settings import reset_settings

    assert ReviewerConfig().review_backend == ""
    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_BACKEND", "AGY")
    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_MODEL", "gemini-4-neon-high")
    reset_settings()
    try:
        cfg = load_config()
        assert cfg.review_backend == "agy"
        assert cfg.review_model == "gemini-4-neon-high"
    finally:
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_BACKEND")
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_MODEL")
        reset_settings()


def test_default_claude_alias_is_dropped_when_reviews_run_on_agy(monkeypatch):
    # The default `opus` is a Claude Code alias; a review backend that is not
    # Claude Code uses its own default unless a model was configured.
    from robothor.pr_review.config import load_config
    from robothor.settings import reset_settings

    monkeypatch.delenv("ROBOTHOR_PR_REVIEW_MODEL", raising=False)
    monkeypatch.setenv("ROBOTHOR_PR_REVIEW_BACKEND", "agy")
    reset_settings()
    try:
        assert load_config().review_model == ""
    finally:
        monkeypatch.delenv("ROBOTHOR_PR_REVIEW_BACKEND")
        reset_settings()
