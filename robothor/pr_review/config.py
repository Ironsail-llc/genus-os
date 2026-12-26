"""The pr-reviewer's instance configuration, read from the ``pr_review`` settings group.

Every value is instance data (which repositories, which Chat space, which bot
login), so none of it has a platform default beyond "off". See
``ROBOTHOR_PR_REVIEW_*`` in docs/reference/configuration.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["ReviewerConfig", "load_config", "parse_repo_specs"]


def _csv(value: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in (value or "").split(",") if v.strip())


def parse_repo_specs(
    repos: str, ticket_prefixes: str
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...], tuple[str, ...]]:
    """``(repos, per-repo prefixes, global prefixes)`` from the two settings.

    Both accept ``owner/repo:PREFIX`` entries — the format another review
    bot's ``ALLOWED_REPOS`` uses — so an instance can paste that list. A bare
    ``owner/repo`` in the repositories setting has no prefix of its own; a
    bare ``PREFIX`` in the prefixes setting applies to every repository that
    has none (the earlier format, still accepted).
    """
    out_repos: list[str] = []
    per_repo: list[tuple[str, str]] = []
    global_prefixes: list[str] = []
    for entry in _csv(repos):
        repo, _, prefix = entry.partition(":")
        repo = repo.strip()
        if repo and repo.lower() not in {r.lower() for r in out_repos}:
            out_repos.append(repo)
        if repo and prefix.strip():
            per_repo.append((repo, prefix.strip().upper()))
    for entry in _csv(ticket_prefixes):
        if ":" in entry:
            repo, _, prefix = entry.partition(":")
            if repo.strip() and prefix.strip():
                per_repo.append((repo.strip(), prefix.strip().upper()))
        else:
            global_prefixes.append(entry.upper())
    return tuple(out_repos), tuple(per_repo), tuple(global_prefixes)


@dataclass(frozen=True)
class ReviewerConfig:
    repos: tuple[str, ...] = ()
    watch_repos: bool = False
    #: GitHub organisations whose every readable repository is watched, lowercased.
    watch_orgs: tuple[str, ...] = ()
    #: ``owner/repo`` never watched through an organisation, lowercased.
    exclude_repos: tuple[str, ...] = ()
    bot_login: str = ""
    #: Other automated reviewers on the same pull requests, lowercased.
    peer_logins: tuple[str, ...] = ()
    chat_space: str = ""
    chat_self_users: tuple[str, ...] = ()
    #: Also watch every space the signed-in Google account is a member of.
    chat_all_spaces: bool = False
    #: Spaces discovery never watches (an explicitly listed one still is).
    chat_exclude_spaces: tuple[str, ...] = ()
    chat_lookback_minutes: int = 60
    claim_reaction: str = "\U0001f440"
    approved_reaction: str = "\U0001f44d"
    telegram_digest: bool = False
    require_ticket: bool = False
    #: Prefixes for repositories without their own (bare ``PREFIX`` entries).
    ticket_prefixes: tuple[str, ...] = ()
    #: ``(owner/repo, PREFIX)`` pairs from ``owner/repo:PREFIX`` entries.
    repo_ticket_prefixes: tuple[tuple[str, str], ...] = ()
    blocking_event: str = "REQUEST_CHANGES"
    #: Review tasks the intake keeps open; more than ``workers`` so the next
    #: review is ready the moment a worker frees.
    max_concurrent: int = 6
    #: Reviews pr_review_work runs at once.
    workers: int = 3
    #: Where pr_review_work writes its status; empty writes none.
    status_file: str = ""
    agent_id: str = "pr-reviewer"
    clone_root: str = ""
    #: The review job's CLI backend; empty lets the job resolve it from the
    #: model and ROBOTHOR_CODING_BACKEND.
    review_backend: str = ""
    review_model: str = "opus"
    review_budget_usd: float = 25.0
    review_effort: str = "high"
    review_max_turns: int = 80
    #: Changed lines (additions + deletions) from which a review goes deep: a
    #: higher effort and a full read of the diff before the result.
    deep_lines: int = 1500
    deep_effort: str = "xhigh"
    review_round_timeout_s: float = 1800.0
    guidelines_path: str = ""
    stale_after_minutes: int = 180
    skip_labels: tuple[str, ...] = ()
    retry_cooldown_minutes: int = 60
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def chat_spaces(self) -> tuple[str, ...]:
        """Every watched space: ``chat_space`` is a comma-separated list."""
        return _csv(self.chat_space)

    @property
    def chat_enabled(self) -> bool:
        """Whether there is any Chat space to watch: listed, or discovered."""
        return bool(self.chat_space or self.chat_all_spaces)

    @property
    def configured(self) -> bool:
        return bool(self.repos or self.bot_login or self.chat_enabled or self.watch_orgs)

    def allows_repo(self, repo: str) -> bool:
        """Whether ``repo`` is listed: watched proactively, with its prefixes.

        Not a gate on explicit requests — a pull request the bot is asked to
        review is reviewed in any repository its token can read.
        """
        return self.configured_repo(repo) is not None

    def configured_repo(self, repo: str) -> str | None:
        """``repo`` in its configured casing, or None when it is not listed."""
        return next((r for r in self.repos if r.lower() == repo.lower()), None)

    def lists_owner(self, repo: str) -> bool:
        """Whether ``repo``'s owner also owns a listed repository, or is a
        watched organisation."""
        owner = repo.split("/", 1)[0].lower()
        return self.watches_org_of(repo) or any(
            r.split("/", 1)[0].lower() == owner for r in self.repos
        )

    def watches_org_of(self, repo: str) -> bool:
        """Whether ``repo``'s owner is a watched organisation."""
        return repo.split("/", 1)[0].lower() in {o.lower() for o in self.watch_orgs}

    def excludes_repo(self, repo: str) -> bool:
        """Whether ``repo`` is excluded from organisation watching (any case)."""
        return repo.lower() in {r.lower() for r in self.exclude_repos}

    def requires_ticket(self, repo: str) -> bool:
        """Whether the ticket rule applies to ``repo``.

        A repository reviewed only because someone asked, with no prefixes of
        its own, has nothing to match a ticket key against, so the rule
        does not block it. A repository watched through its organisation is
        held to the rule like a listed one.
        """
        if not self.require_ticket:
            return False
        own = any(r.lower() == repo.lower() for r, _ in self.repo_ticket_prefixes)
        watched = self.watches_org_of(repo) and not self.excludes_repo(repo)
        return own or self.allows_repo(repo) or watched

    def prefixes_for(self, repo: str) -> tuple[str, ...]:
        """The ticket prefixes for ``repo``: its own, else the global ones."""
        own = tuple(p for r, p in self.repo_ticket_prefixes if r.lower() == repo.lower())
        return own or self.ticket_prefixes

    def clone_dir(self, repo: str) -> Path:
        if self.clone_root:
            root = self.clone_root
        else:
            from robothor.settings.sources import workspace_path

            workspace = workspace_path() or Path.home() / "robothor"
            root = str(workspace / ".genus" / "pr-review" / "repos")
        owner, name = repo.split("/", 1)
        return Path(root).expanduser() / owner / name


def _backend_or_none(review_backend: str) -> str | None:
    """The backend a review job with no model would run on; None when misnamed.

    A misnamed backend is not refused here: the job start rejects it with a
    message naming the valid values, where the operator sees it.
    """
    from robothor.engine.coding.codex_runner import resolve_backend

    try:
        return resolve_backend(model=None, backend=review_backend or None)
    except ValueError:
        return None


def load_config() -> ReviewerConfig:
    from robothor.engine.coding.codex_runner import CLAUDE_MODEL_ALIASES
    from robothor.settings import get_settings, provenance

    settings = get_settings()
    s = settings.pr_review
    workspace = settings.paths.workspace.strip()
    base = Path(workspace).expanduser() if workspace else Path.home() / "robothor"
    clone_root = s.clone_root.strip() or str(base / ".genus" / "pr-review" / "repos")
    status_file = s.status_file.strip() or str(base / "brain" / "memory" / "pr-reviewer-status.md")
    repos, per_repo, global_prefixes = parse_repo_specs(s.repos, s.ticket_prefixes)
    effort = s.review_effort.strip().lower()
    review_model = s.review_model.strip()
    review_backend = s.review_backend.strip().lower()
    if (
        review_model.lower() in CLAUDE_MODEL_ALIASES
        and not provenance.is_configured("pr_review.review_model")
        and _backend_or_none(review_backend) not in (None, "claude_code")
    ):
        # The default `"opus"` is a Claude Code alias; leave it unset under
        # another CLI so that CLI uses its own default unless the operator
        # configured a model.
        review_model = ""
    return ReviewerConfig(
        repos=repos,
        watch_repos=bool(s.watch_repos),
        watch_orgs=tuple(org.lower() for org in _csv(s.watch_orgs)),
        exclude_repos=tuple(repo.lower() for repo in _csv(s.exclude_repos)),
        bot_login=s.bot_login.strip(),
        peer_logins=tuple(login.lower() for login in _csv(s.peer_logins)),
        chat_space=s.chat_space.strip(),
        chat_self_users=_csv(s.chat_self_users),
        chat_all_spaces=bool(s.chat_all_spaces),
        chat_exclude_spaces=_csv(s.chat_exclude_spaces),
        chat_lookback_minutes=max(1, int(s.chat_lookback_minutes)),
        claim_reaction=s.claim_reaction.strip(),
        telegram_digest=bool(s.telegram_digest),
        require_ticket=bool(s.require_ticket),
        ticket_prefixes=global_prefixes,
        repo_ticket_prefixes=per_repo,
        blocking_event=s.blocking_event.strip().upper() or "REQUEST_CHANGES",
        max_concurrent=max(1, int(s.max_concurrent)),
        workers=max(1, int(s.workers)),
        status_file=status_file,
        agent_id=s.agent_id.strip() or "pr-reviewer",
        clone_root=clone_root,
        review_backend=review_backend,
        review_model=review_model,
        review_budget_usd=float(s.review_budget_usd),
        review_effort=effort,
        review_max_turns=max(1, int(s.review_max_turns)),
        deep_lines=max(1, int(s.deep_lines)),
        deep_effort=s.deep_effort.strip().lower(),
        review_round_timeout_s=max(60.0, float(s.review_round_timeout_s)),
        guidelines_path=s.guidelines_path.strip(),
        approved_reaction=s.approved_reaction.strip(),
        stale_after_minutes=max(10, int(s.stale_after_minutes)),
        skip_labels=_csv(s.skip_labels),
        retry_cooldown_minutes=max(1, int(s.retry_cooldown_minutes)),
    )
