# Genus OS

Genus OS is an AI agent platform that operators deploy as instances with their own identity, agents and workflows. "Robothor" is the legacy package, CLI and env-var name (`robothor`, `ROBOTHOR_*`); `genus` is the CLI verb. This file is the instruction file for every coding agent; `AGENTS.md` points here.

## Commands

```bash
pip install -e ".[dev]" && pre-commit install && npm ci            # once; npm ci installs commitlint for the commit-msg hook
pytest tests/ robothor/ -m "not slow and not llm and not e2e and not integration"   # fast unit suite, no database
ruff check robothor/ bench/ scripts/ && ruff format --check robothor/ bench/ scripts/ && mypy robothor/ --ignore-missing-imports
python scripts/check_doc_links.py && python scripts/check_doc_commands.py
python scripts/gen_cli_doc.py; python scripts/gen_configuration_doc.py   # after a CLI verb/flag or settings change
python3 scripts/changelog_fragments.py lint
cd app && pnpm lint && pnpm exec tsc --noEmit && pnpm test               # dashboard; Playwright for user flows
```

Run the checks that cover your change before pushing, because no hook runs mypy or the suite and CI reports only after the push. Test markers, integration tests and the fresh-install gate: `CONTRIBUTING.md`.

## This repository is public

Commit messages, PR bodies and release notes are published too, and the leak hooks scan only changed files. So nothing tracked or written in PR prose names a person, company, email, domain, host, namespace, GitOps app, secret path or issue id; describe it generically or name the values key. The one exception is the `(KEY-N)` ticket key at the end of a PR title and commit subject. Platform code lives in `robothor/`, `crm/`, `infra/`, `app/`, `docs/*.md`; instance data (`brain/`, `docs/agents/*.yaml`, `local/`, `.robothor/`) is gitignored. Details: `docs/PLATFORM_INSTANCE.md`.

## Rules

Code and tests cite these by number ("CLAUDE.md rule 1"), so never renumber; append.

1. Platform code never contains instance data (names, emails, domains, phone numbers, addresses, hardcoded tenant ids), because every instance and the public repo get it: tenant-scoped code takes a `tenant_id` parameter defaulting to `DEFAULT_TENANT` from `robothor/constants.py`, fixtures are generic (Alice, Bob, `agent@example.com`, `test-tenant`), and prose says "the operator", not a name.
2. Paths come from `os.environ.get("ROBOTHOR_WORKSPACE", Path.home() / "robothor")`, never a hardcoded home, because each instance lives somewhere else.
3. Secrets are never committed: they are SOPS-encrypted and decrypted to tmpfs at runtime, so read them with `os.getenv()` or `$VAR` (gitleaks enforces this).
4. All agents run through `robothor/engine/`, and the YAML manifests in `docs/agents/` are the canonical agent config.
5. Long-running processes on a host are system-level systemd units (`infra/systemd/`), enabled on boot with `Restart=always`, `RestartSec=5`, so they come back after a crash or reboot.
6. Model assignments live in the manifests' `model:` blocks, not in code.
7. Agent instructions never contain localhost URLs, because the engine's `web_fetch` blocks loopback; internal code and infra docs may use them.
8. Behaviour changes are test-first: a failing test (a bug fix reproduces the bug), then the minimum code, then refactor, each its own commit (`test(…)`, `feat`/`fix(…)`, `refactor(…)`). Push after green, not after red, because CI runs the unit suite on every push. Typos, docs and config-only edits are exempt. Never delete or weaken a test to get green.
9. Docs change in the same PR as the code (`docs/DOC_MAINTENANCE.md`).
10. Engine internals are fully async; `asyncio.run()` belongs only in entry points (`daemon.py`, `cli.py`) and standalone scripts, and no coroutine makes a blocking DB, file or HTTP call on the event loop (`robothor/engine/CLAUDE.md`).
11. `brain/`, `docs/agents/*.yaml` and `docs/CRON_MAP.md` are instance data, gitignored, so agent configs survive platform upgrades.
12. The operator is resolved with `robothor.crm.dal.get_owner_person(tenant_id)` (from `~/.robothor/owner.yaml` via `robothor.owner_config.load_owner_config()`), never by searching CRM people for a first name, because other contacts can share it. New instances copy `templates/owner.yaml.example`.

## Design rules

- A schema change is a new migration plus a line in `robothor/migrations/manifest.txt`; never edit an applied migration, because instances have already run it.
- A new or re-scoped engine tool is documented in `docs/TOOLS.md`, with when to pick it over any overlapping tool.
- New behaviour ships on as the only code path, never behind a feature flag, kill switch or observe/enforce rung; its safety is proved by tests and rollback is `git revert` (`docs/PERFORMANCE.md`, "Feature flags").
- `CHANGELOG.md`, `docs/reference/cli.md` and `docs/reference/configuration.md` are generated; regenerate, never hand-edit.
- A change an operator, admin or agent author would notice carries a release-note fragment in `changelog.d/` (`changelog.d/README.md`).
- Tests follow `CONTRIBUTING.md` "Test Guidelines": only a `*_test` database, mocked LLMs (real calls only under `@pytest.mark.llm`), assertions on properties not exact model output, and patches on the module the code imports from, not a re-export, because a patched re-export once let tests write to a production table.

## Tickets, reviews and merging

- Work starts with a ticket in the project's Jira (objective, approach, success criteria) and ends with a comment on it (what changed, tests, PR, status), also when you stop midway. Task notes live there, not in files here.
- Every PR gets both reviews when it opens: the review bot as reviewer and the second reviewer via its comment trigger. The exact commands are deployment detail and live in the operator's private instructions.
- Answer every review thread (fix and name the commit, or give the reason you won't) and re-request review after each push; a push dismisses approvals, which is expected.
- Nothing merges without the operator's explicit approval: agents never merge, never push to `main`, never use `--no-verify`, and never treat a bot's approval as the operator's.

## Git and releases

- Conventional Commits, enforced by commitlint and the `PR Title` check. PR title `type(scope): description (KEY-N)`, scope a subsystem (`engine`, `crm`, `helm`, `app`, `ci`), lowercase subject, 1-72 characters with the key; it becomes the squash commit on `main`. Branch commit subjects end with the same `(KEY-N)`, and the key appears nowhere else (code, docs, tests, fragments, PR body).
- `main` is the only release branch. `chore`, `docs` (non-README), `style`, `test`, `ci` and `build` do not release; use `feat`, `fix` or `perf` when a deploy is expected. The `Release Preview` PR comment says in advance.
- semantic-release on `main` tags `vX.Y.Z` and bumps `helm/genus-os/values-production.yaml`. The `deploy-staging` PR label deploys `pr-N-sha-<short>` to the single staging slot via `helm/genus-os/values-staging.yaml`; if another PR holds it, unlabel that one first. Images are on GHCR, never `:latest`.
- Deployment conventions live with the deployment, not here: this repo owns the chart and pipeline, not any one deployment.

## Where to look

`docs/READING_GUIDE.md` (system map), `docs/SYSTEM_ARCHITECTURE.md`, `docs/OBSERVABILITY.md` (check logs and traces after a deploy), `CONTRIBUTING.md`. Subsystem rules: `robothor/engine/CLAUDE.md`, `crm/CLAUDE.md`. Instance rules go in the gitignored `brain/CLAUDE.md`.

<!-- Maintenance: keep this file near 80 lines. The PR review bot reads only this file (from the base branch), so a rule reviewers must apply goes here. Subsystem CLAUDE.md files are capped at 80 lines by the claude-md-size hook. -->

## GitHub Actions runners

- Never use `ubuntu-latest`; the `runner-labels` check fails on it.
- New workflows: `runs-on: ubuntu-26.04`.
- Changing an existing workflow: move all its jobs from `ubuntu-24.04` to `ubuntu-26.04` in the same PR and get CI green. Deploy/release workflows move only after the repo's CI is green on 26.04.
