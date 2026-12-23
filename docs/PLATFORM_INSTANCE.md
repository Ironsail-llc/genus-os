# Platform vs Instance — Architectural Boundary

Genus OS separates **platform code** (what ships to everyone) from **instance configuration** (what's personal to each deployment). This document explains the model, how it's enforced, and how to make decisions about where new code belongs.

## Three Layers

| Layer        | What                                                     | Tracked in git? | Examples                                                          |
| ------------ | -------------------------------------------------------- | --------------- | ----------------------------------------------------------------- |
| **Platform** | Core engine, tools, migrations, dashboard, docs          | Yes             | `robothor/`, `crm/`, `infra/`, `app/`, `docs/*.md`                |
| **Instance** | Identity, agent configs, learned skills, memory, secrets | No              | `brain/`, `brain/skills/`, `docs/agents/*.yaml`, `local/`, `.env` |
| **Runtime**  | Session state, assembled prompts, tenant context         | No (in-memory)  | System prompts, warmup blocks, scratchpad                         |

A platform upgrade — a new wheel, or a new image tag — only touches Layer 1. Layers 2 and 3 are untouched.

## How Claude Code Sees Both Layers

Claude Code reads `CLAUDE.md` files from the directory tree:

- `CLAUDE.md` (root) — **Platform rules**. Tracked. Every clone gets this.
- `brain/CLAUDE.md` — **Instance rules**. Gitignored. Personal identity and operator preferences.
- `robothor/engine/CLAUDE.md` — **Subsystem rules**. Tracked. Engine-specific dev guidance.
- `crm/CLAUDE.md` — **Subsystem rules**. Tracked. CRM-specific dev guidance.

Claude sees all of them in a session, but only the tracked files enter git. Your personal instance file `brain/CLAUDE.md` stays local.

## How Engine Agents Access Rules

Engine agents don't read `CLAUDE.md` files — they use:

- **Instruction files** (`brain/agents/*.md`) — per-agent behavior rules
- **Warmup context** — memory blocks, status files, peer agent state
- **Tool calls** — `read_file` to access `docs/*.md` when they need reference material
- `brain/SOUL.md` — instance personality, injected via warmup

## Decision Tree: Where Does This Go?

```
Is it personal data (name, email, phone, address)?
  → brain/CLAUDE.md or brain/SOUL.md (instance)

Is it an API key, token, or password?
  → .env or vault (instance, never git)
    vault keys are named by robothor/vault/naming.py, never by hand:
      providers/<provider-id>/api_key[_<N>]   LLM credentials, N >= 2 for spares
      channels/<channel>/<field>              channel tokens and secrets

Is it an agent configuration (schedule, model, tools)?
  → docs/agents/<name>.yaml (instance)

Is it an agent instruction (behavior, procedures)?
  → brain/agents/<name>.md (instance)

Is it a skill an agent wrote for itself?
  → brain/skills/<name>/ (instance) — written there by the engine,
    never by hand. agents/skills/ is the platform's own library.

Is it a platform tool, migration, or engine feature?
  → robothor/ or crm/ or infra/ (platform)

Is it a rule that ALL Claude Code sessions should follow?
  → CLAUDE.md root (platform)

Is it a rule specific to YOUR Claude Code sessions?
  → brain/CLAUDE.md (instance)

Is it a test fixture?
  → Use generic names: Alice, Bob, agent@example.com, test-tenant
```

## Enforcement

Three mechanisms prevent instance data from leaking into platform code:

1. **`.gitignore`** — `brain/*.md`, `brain/skills/`, `docs/agents/*.yaml`, `local/`, `.robothor/`, `.env*` are all excluded from tracking — every instance keeps them local.

2. **Pre-commit hook** (`check-instance-leak`) — Scans staged files for hardcoded user home directory paths, personal email addresses, phone numbers, and street addresses. In documents, templates and examples it also refuses a ticket id, and the organization's name anywhere but in this repository's public address. Blocks the commit with clear messages; CI runs the same check on the files a pull request changes.

3. **`DEFAULT_TENANT`** (`robothor/constants.py`) — All code uses `DEFAULT_TENANT` (from `ROBOTHOR_DEFAULT_TENANT` env var, default `"default"`) instead of hardcoding a tenant name.

## This Repository Is Public

Everything tracked here is world-readable. The platform/instance boundary above
is therefore not only an architectural preference — it is the line between what
ships as a product and what describes one organisation's private estate.

**The boundary applies to prose, not just files.** Commit messages, pull request
titles and bodies, release-note fragments, code comments and test docstrings are
all published. A deployment detail scrubbed from a values file still leaks if it
survives in the commit message that changed it.

Keep the following out of anything tracked or written in a pull request, and
describe them generically instead:

| Instead of                                      | Write                                                   |
| ----------------------------------------------- | ------------------------------------------------------- |
| Another application's name from the same estate | "another application in the same namespace"             |
| An issue-tracker id (`ABC-1234`)                | the behaviour, and why it changed (the one exception: the ticket key at the end of a PR title and commit subject, see `CLAUDE.md`) |
| A deployment hostname                           | `<dashboard-host>`, or the values key that sets it      |
| A cluster namespace or GitOps application name  | "the deployment namespace", "the deploying application" |
| A secret-store path or database endpoint        | the values key, or the secret class name                |
| A link to a private infrastructure repository   | the pattern itself, inline                              |

Describing _our_ deployment is what the downstream, private infrastructure
repository is for. This one describes the product.

### The automated gate does not cover prose

`scripts/check_instance_leak.py` (and its pre-commit hook) scan **changed files
only**. Their patterns target personal data — home directories, emails, phone
numbers, addresses — and, in documents, templates and examples, ticket ids and
the organization's name outside this repository's public address. They will not
catch a hostname, a namespace or a repository that does not carry that name, or
a sibling application's name, and they never see a commit message or a pull
request body at all. Those are on the author.

If something has already been pushed to an open branch: edit the pull request
body, reword the commits (`git filter-branch --msg-filter`), and
`git push --force-with-lease` after confirming `git ls-remote` still matches
your local head. Squash-merging means branch commit messages never reach the
default branch, but they are public in the meantime.

## Operator Identity

The operator (the human who owns this Genus OS instance) is a first-class concept, but their personal data never enters the platform repo.

- **Path is platform** (hardcoded in `robothor.constants.owner_config_path()`): `~/.robothor/owner.yaml` — a user-level dotfile, intentionally independent of `ROBOTHOR_WORKSPACE` (which holds project data, not identity). Every instance looks in the same place.
- **Content is instance** (gitignored via `.robothor/`): the operator's name, emails, nicknames. Template at `templates/owner.yaml.example`.
- **Loaded by** `robothor.owner_config.load_owner_config()` on daemon startup and by resolvers that need to disambiguate the operator from other CRM contacts sharing a first name.
- **Linked to CRM** via `tenant_users.person_id` (migration `039_operator_identity.sql`), populated idempotently by `bootstrap_owner_person_links()` on daemon startup. One owner per tenant, DB-enforced by a partial unique index.

**Rules of thumb:**

| I want to...                                   | Do this                                  | Not this                        |
| ---------------------------------------------- | ---------------------------------------- | ------------------------------- |
| Know who the operator is                       | `get_owner_person(tenant_id)`            | `search_people("<first-name>")` |
| Send to the operator's email                   | `OwnerConfig.email` / `all_emails()`     | Hardcode an email               |
| Check "is the speaker the operator?"           | `OwnerConfig.matches_name(name)`         | First-name string equality      |
| Refuse a write unless approved by the operator | `resolve_task()`'s `requires_human` path | Custom string checks            |

Legacy env vars `ROBOTHOR_OWNER_EMAIL` / `ROBOTHOR_OWNER_NAME` remain as a fallback for one release cycle; the loader emits a `DeprecationWarning` when it falls back.

## The Agent Builder Flow

Agents are built using a CLI + Claude Code workflow:

1. **Scaffold**: `genus agent scaffold <name>` creates a manifest template and instruction file
2. **Refine**: Open Claude Code — the `AGENT_BUILDER.md` guide teaches it how to customize agents for your business
3. **Deploy**: `genus agent install <name>` activates the agent in the fleet
4. **Iterate**: Engine agents (Agent Architect, Nightwatch) can propose improvements via PRs

The Helm's agent builder (`/api/agent-manifests`) is the same flow without the
ssh session: it scaffolds from the same templates, validates with the same
checks, writes the same files, and then reconciles the scheduler so the agent
fires without a restart. The files are written by the engine, which mounts the
workspace; the bridge only gates, audits and forwards. See `docs/AGENT_BUILDER.md`.

Agent manifests and instructions are instance data — they stay in `docs/agents/` and `brain/agents/` (gitignored). Platform code provides the engine, tools, and templates.

Two sub-directories of `docs/agents/` are instance-owned and gitignored too:

| Directory                         | Written by                         | What it holds                                                                                                     |
| --------------------------------- | ---------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `docs/agents/retired/` (instance) | `DELETE /api/agent-manifests/{id}` | Manifests taken off the fleet. Moved, never unlinked — re-instating an agent is a `mv` back.                      |
| `docs/agents/.history/<id>/`      | every manifest write               | The five previous versions of that agent's manifest, newest last. A convenience over `git`, not the backup story. |

Neither is visible to the engine: `load_manifest_dir` globs `*.yaml` one level
deep and non-recursively, so a retired or historical manifest can never be
loaded as a live agent.

## Skills

Skills split the same way, and for the same reason: an agent writes them while
it works, so they are instance data even though the platform ships a library of
its own.

| Directory                                        | Layer    | Tracked | Written by                                                      |
| ------------------------------------------------ | -------- | ------- | --------------------------------------------------------------- |
| `agents/skills/`                                 | Platform | Yes     | Humans, in a pull request. The engine only ever reads it.       |
| `brain/skills/` (`ROBOTHOR_INSTANCE_SKILLS_DIR`) | Instance | No      | `create_skill`, `update_skill`, `skill_archive`, `genus import` |

The bundled library also ships with the code: the wheel carries it as package
data (`bundled_skills` inside the installed package, built by `hatch_build.py`) and the image at `/app/agents/skills`, so an
engine whose workspace has no `agents/skills/` of its own still has every
bundled skill. The engine reads per skill, lowest precedence first: the copy
shipped with the code, then the workspace's `agents/skills/`, then the instance
directory. A skill in the instance **shadows** a bundled one of the same name,
and a workspace tree that holds only a few skills hides none of the rest. That makes
`update_skill` on a bundled skill copy-on-write: the tracked file is never
rewritten, and the revision lands in the instance tree. Retirement
(`skill_archive`) moves a skill into the instance's `brain/skills/.archive/`,
so it can never delete a tracked file.

### Shadowing is deliberate, and it is reported

An instance may override a skill it was given — but a shadow is invisible on
disk (the platform's file is untouched, so a checkout looks clean) while every
agent reads something else. So it is never a side effect:

- `create_skill` and `update_skill` **refuse** a name the platform ships unless
  they are passed `shadow_bundled=true`. The refusal names the bundled skill.
  Once the overlay exists, later revisions need no flag — the decision was
  already taken.
- `list_skills` and `skill_view` report `origin` and `shadows_bundled` on every
  row, so an agent can see which layer the body in front of it came from.
- The loader logs at INFO, naming both paths, the first time it reads an
  override.
- `genus doctor --only skills.shadowed` lists every bundled skill this instance
  has replaced. It never fails; it is the reading nothing else gives you.
- `skill_archive` on an overlay reports `unshadowed_bundled` rather than
  `archived`: nothing was retired, the platform's skill is simply live again.

`genus doctor --only skills.instance_dir` is the one with teeth. It fails if
`ROBOTHOR_INSTANCE_SKILLS_DIR` points back inside `agents/skills/` (which would
recreate this whole defect), outside the workspace (where no snapshot would
carry it), or — when the workspace is a checkout — at a directory the checkout
does not ignore, which `<workspace>/docs/skills` would be: inside the
workspace, outside `agents/`, and still one `add -A` from the repository. It
asks the checkout with `check-ignore` rather than re-reading the ignore rules,
and says nothing when the workspace is not a checkout. `.gitignore` covers the
default instance directory, `brain/skills/`; that check is what covers an
override.

Which layer a skill belongs to is recorded in its `meta.json` as
`"origin": "instance" | "platform"`. Two things read it:

- `tests/test_no_tracked_instance_files.py` fails if a tracked skill under
  `agents/skills/` carries an instance origin — the leak this boundary exists to
  stop.
- `genus skills migrate-instance` moves exactly those out of the platform tree
  and into the instance one. It is idempotent, takes `--dry-run`, reports a
  name that already exists in the instance as a conflict rather than
  overwriting it, and leaves every platform-origin skill alone.

  It walks `SKILL.md`, not `meta.json`, so nothing is invisible to it, and it
  moves only what says whose it is:

  | Bucket         | What it means                                                                                                                                                                                                                    |
  | -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `moved`        | `origin: instance`, or a pre-marker skill carrying `auto_generated` / `write_origin` / `is_agent_created`.                                                                                                                       |
  | `skipped`      | `origin: platform`. The platform's own.                                                                                                                                                                                          |
  | `unmarked`     | A `meta.json` with no origin and no legacy marker — left in place; nothing says whose it is.                                                                                                                                     |
  | `needs-review` | A `SKILL.md` with no `meta.json` at all — left in place, for the operator to place by hand. Most bundled skills are here; so would be a stray written before `meta.json` existed, which is why the pass will not decide for you. |
  | `conflicts`    | The instance already has that name. Nothing is overwritten.                                                                                                                                                                      |

## Upgrade Path

How the platform code arrives depends on the substrate — a compose instance
moves a tag, a host instance moves a wheel — but one migrator moves the schema
either way, and the doctor is what says whether it landed.

```bash
pip install -U genusos     # Host install: the new platform code
genus migrate              # Apply whatever the new release added
genus doctor               # Exit 0, or it names what is wrong
```

`genus migrate --status` shows the ledger with the provenance of every row, and
the migrator holds an advisory lock and verifies each file's checksum. Compose
upgrades are a tag edit and one `up -d`, with the one-shot `migrate` service
holding the platform services until it exits 0 — see
[`docs/deployment.md`](deployment.md).

Upgrades touch platform code only. Your instance's `brain/`, agent configs, and `.env` are untouched. If a template has been updated (e.g., a new field in `templates/SOUL.md`), the upgrade shows a diff and lets you decide whether to adopt it.
