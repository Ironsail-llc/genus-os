# Deployment

One installer, three places to put an instance:

| Where | How you get there | This page |
|-------|-------------------|-----------|
| Containers on one box | `genus init --substrate compose` | [Docker Compose](#docker-compose) |
| The host, with systemd units | `genus init` (the `local` substrate), then `scripts/install-units.sh` | [Systemd services](#systemd-services) |
| Kubernetes | The `helm/genus-os` chart | [Helm](#helm) |

The wizard, the setup link and the doctor are the same on all three; the
[quick start](quickstart.md) is where an operator starts. This page is what
comes after: upgrades, unit installation, secrets backends, the chart's
readiness contract and the full diagnostic inventory.

## Docker Compose

Two compose files make the whole platform, and two overlays adjust it:

| File | What it carries |
|------|-----------------|
| `infra/docker-compose.yml` | PostgreSQL (pgvector), Redis, Ollama, plus the optional monitoring/TTS/media/tunnel profiles |
| `infra/docker-compose.apps.yml` | The release stack: `migrate`, `engine`, `bridge`, `orchestrator`, `dashboard`, all from GHCR |
| `infra/docker-compose.gpu.yml` | Ollama's NVIDIA reservation. Add it only where the NVIDIA container runtime works — it fails the whole stack where it does not |
| `infra/docker-compose.dev.yml` | Source bind mounts and local builds, for working on Genus OS itself |

### The short way

`genus init --substrate compose` does everything below — writes the env file,
picks the overlays, starts the stack, waits for all four `/ready` endpoints and
prints a single-use `/setup` link. See the [quick start](quickstart.md).

### By hand

```bash
# One directory holds the compose files, the env file and the workspace.
mkdir -p "$HOME/genus/workspace" && cd "$HOME/genus"
curl -fsSLO https://raw.githubusercontent.com/Ironsail-llc/genus-os/main/infra/docker-compose.yml
curl -fsSLO https://raw.githubusercontent.com/Ironsail-llc/genus-os/main/infra/docker-compose.apps.yml

# Every credential, in one file nothing else may read. The paths inside it
# must be the paths you are standing in: compose resolves each service's
# env_file against them, and dockerd would create a missing bind-mount source
# as a root-owned directory the containers cannot write.
cat > genus.env <<ENV
GENUS_IMAGE_TAG=v1.69.2
GENUS_WORKSPACE=$HOME/genus/workspace
GENUS_ENV_FILE=$HOME/genus/genus.env
GENUS_UID=$(id -u)
GENUS_GID=$(id -g)
ROBOTHOR_DB_NAME=robothor_memory
ROBOTHOR_DB_USER=robothor
ROBOTHOR_DB_PASSWORD=choose-a-password
ROBOTHOR_SECRETS_BACKEND=env
AUTH_SECRET=$(openssl rand -base64 32)
GENUS_BRIDGE_SSO_SECRET=$(openssl rand -base64 32)
GENUS_LOCAL_LOGIN=true
OPENROUTER_API_KEY=sk-your-key
ENV
chmod 600 genus.env

docker compose --env-file ./genus.env \
  -f docker-compose.yml -f docker-compose.apps.yml up -d
```

`AUTH_SECRET`, `GENUS_BRIDGE_SSO_SECRET` and one sign-in method are not
optional: the dashboard's `/api/ready` reports unhealthy without all three, so
the stack never finishes coming up. `genus init --substrate compose` generates
them for you.

`docker compose config` prints this file's contents in full, including the
database password and the provider key. Redirect it to a file only you can
read, or do not redirect it at all.

**`GENUS_IMAGE_TAG`** is required and has no default. The release build
publishes `vX.Y.Z`, `vX.Y`, `vX` and `sha-<short>` and deliberately no
`latest`, so a default here would name a tag that does not exist; compose
refuses to start instead, naming the variable. It *is* a declared setting —
`genus config explain GENUS_IMAGE_TAG` works, and it appears in the
[`substrate` group of the reference](reference/configuration.md).

The other four configure the compose FILE rather than the platform, so none of
them is declared and `genus config` does not know them:

- **`GENUS_WORKSPACE`** — the host directory holding this instance's own
  `brain/`, `docs/agents/` and `.robothor/` (instance data, created by
  `genus init`), mounted at `/workspace`. Create it before `up`: a missing bind
  source is created by dockerd as root.
- **`GENUS_UID` / `GENUS_GID`** — the account the python services run as
  (default 1000, the image's own user). Everything in the workspace is 0600 and
  owned by whoever installed, and the bridge must be able to read
  `.robothor/setup_token.yaml` — that file is the only door into a fresh
  instance. `genus init` writes your real uid and gid here and refuses to run
  as root.
- **`GENUS_ENV_FILE`** — the file above. Every service reads it through
  `env_file`; nothing is inlined in the compose file.

The container-side names (`ROBOTHOR_WORKSPACE=/workspace`,
`ROBOTHOR_DB_HOST=postgres`, `ROBOTHOR_OWNER_CONFIG=/workspace/.robothor/owner.yaml`)
are set explicitly per service and therefore outrank the env file. A
host-oriented value cannot point a container back at itself.

### The schema

The `migrate` service runs `python -m robothor.cli migrate` once, and the
engine, bridge and orchestrator start only after it exits 0
(`depends_on: migrate: condition: service_completed_successfully`) — the compose
equivalent of the chart's `wait-for-migrations` init container. Nothing else
creates schema: no SQL is mounted into `docker-entrypoint-initdb.d`, so every
applied file is recorded in the `schema_migrations_v2` ledger with its SHA-256
checksum. A schema created any other way leaves that ledger empty, and a later
upgrade cannot tell it apart from an empty database.

```bash
docker compose --env-file ./genus.env -f docker-compose.yml -f docker-compose.apps.yml ps
docker compose --env-file ./genus.env -f docker-compose.yml -f docker-compose.apps.yml logs migrate
```

### Upgrading

There is no floating tag to chase, so an upgrade is a one-line edit and one
`up -d`. Four steps, in this order:

```bash
# 1. Name the release you are moving to -- a real tag from the releases page.
#    There is no `latest` to pull by accident.
sed -i 's/^GENUS_IMAGE_TAG=.*/GENUS_IMAGE_TAG=vX.Y.Z/' genus.env

# 2. Pull it before anything stops, so a bad tag fails while the old stack is up.
docker compose --env-file ./genus.env \
  -f docker-compose.yml -f docker-compose.apps.yml pull

# 3. Reconcile. Compose re-runs the one-shot `migrate` service and holds the
#    engine, bridge and orchestrator until it exits 0 (the dashboard waits
#    on those three being healthy, so it is held one step behind them).
docker compose --env-file ./genus.env \
  -f docker-compose.yml -f docker-compose.apps.yml up -d

# 4. Ask, rather than assume.
genus doctor
```

Step 3 is where the schema moves: `migrate` carries `restart: "no"`, and the
engine, bridge and orchestrator gate on `service_completed_successfully` — and
the dashboard on those three being healthy — so a migration that fails leaves
them on the **old** images rather than starting against a half-migrated
database. Read `logs migrate`, fix, and run `up -d` again — it is
the same command either way.

Nothing here is a rolling upgrade: the services restart. Take a snapshot first
on an instance whose data you care about (`genus snapshot create`), and read
[the schema](#the-schema) before upgrading a database this migrator did not
create.

### Working on Genus OS itself

The dev overlay restores the source bind mounts and the local builds the
release file gave up. It needs no `genus.env` — the release file's `env_file`
entry is optional — but two variables are interpolated with `:?`, so compose
refuses to render without them, and they live in two different files:
`ROBOTHOR_DB_PASSWORD` in the base file, and `GENUS_IMAGE_TAG` in the release
file (any value will do, because the overlay replaces every image it names):

```bash
export ROBOTHOR_DB_PASSWORD=choose-a-password
export GENUS_IMAGE_TAG=dev
docker compose \
  -f infra/docker-compose.yml \
  -f infra/docker-compose.apps.yml \
  -f infra/docker-compose.dev.yml up -d --build
```

### Ollama Model Setup

After Ollama starts, pull the required models:

```bash
# Required: embedding model (639 MB)
docker exec robothor-ollama ollama pull qwen3-embedding:0.6b

# Required: reranker model (1.2 GB)
docker exec robothor-ollama ollama pull Qwen3-Reranker-0.6B:F16

# Optional: generation model (loaded on demand for RAG)
docker exec robothor-ollama ollama pull qwen3:8b

# Optional: vision model (for scene analysis)
docker exec robothor-ollama ollama pull llama3.2-vision:11b
```

### GPU Support

The base file reserves nothing: a `deploy.resources.devices` block fails the
entire stack on a box without the NVIDIA container runtime. Add the overlay
where GPUs work, and nothing where they do not:

```bash
docker compose -f infra/docker-compose.yml -f infra/docker-compose.gpu.yml up -d
```

`genus init --substrate compose` adds it when `nvidia-smi` answers, and says so
in the plan.

## Systemd Services

Run `genus init` first: the units are how an already-initialized instance
survives a reboot, not a second way to install one.

**Do not copy a unit file into `/etc` by hand.** One script renders and installs
every one of them:

```bash
sudo mkdir -p /etc/robothor
sudo cp infra/systemd/robothor.env.example /etc/robothor/robothor.env
sudo chmod 640 /etc/robothor/robothor.env
# Edit /etc/robothor/robothor.env: at minimum ROBOTHOR_SERVICE_USER,
# ROBOTHOR_WORKSPACE and the database settings for this box.

sudo scripts/install-units.sh
sudo systemctl daemon-reload
sudo systemctl enable --now robothor-engine robothor-bridge robothor-app
```

`scripts/install-units.sh` does four things a `cp` cannot:

- **It renders.** Every template goes through `scripts/render-unit.sh`, which
  expands `ROBOTHOR_WORKSPACE`, `ROBOTHOR_SERVICE_USER` and the rest, and
  **refuses** a unit left holding an unexpanded placeholder or a literal `%h`
  (which systemd resolves to `/root` in a system unit — the bug that put an
  agent's workspace in root's home).
- **It verifies.** Each rendered `.service` is gated on `systemd-analyze verify`,
  and nothing is installed unless every one of them rendered.
- **It is idempotent, and it reports.** installed / updated / unchanged, per
  unit, so re-running it after a `git pull` is the supported way to pick up a
  template fix. Hand-edited copies in `/etc` are exactly the drift that made
  repo fixes never reach the box.
- **It installs the pieces that are not units**: the restart handler into
  `/usr/local/lib/robothor/` (root-owned, outside the checkout, so an agent
  cannot rewrite what runs as root) and the `tmpfiles.d` fragments that create
  `/run/robothor`.

It only ever installs `robothor-*` units — never anything instance-local. By
default it restarts nothing and prints the follow-up as **one** command:
`daemon-reload`, then a single `systemctl restart` naming the secrets unit and
every service that `Requires=` it. `--restart` runs exactly that. Do not split
it into a secrets restart followed by a services restart — the second restart
supersedes the first one's start jobs and kills their `ExecStartPre`, which
pages (`docs/runbooks/PAGING.md`, "A deploy restarts each unit once").

`scripts/instance_doctor.sh` answers the other direction: what is installed on
this box that no template describes. `genus doctor --only host.unit_drift` wraps
it; the findings are catalogued in
`docs/runbooks/INSTANCE_DOCTOR.md` in the repository.

Service features are declared per template, and they are **not** uniform — read
the unit rather than assuming:

| | engine | bridge | orchestrator | app |
|---|---|---|---|---|
| `Restart=` | `always` | `always` | `on-failure` | `always` |
| `KillMode=` | `mixed` | `control-group` | `mixed` | `control-group` |
| `NoNewPrivileges` / `ProtectSystem=strict` / `PrivateTmp` | yes | yes | — | — |
| `EnvironmentFile=/etc/robothor/robothor.env` | yes | yes | via drop-ins | yes |
| `EnvironmentFile=-/run/robothor/secrets.env` | yes | yes | yes | yes |
| `Requires=robothor-secrets.service` | yes | yes | yes | yes |

The orchestrator's `KillMode=mixed` sends `SIGTERM` to uvicorn directly rather
than to the whole cgroup, because under the default mode every stop timed out.
The engine's does the same so the daemon, not systemd, stops its Claude Code
jobs: it parks them for the next engine to resume, where a cgroup-wide `SIGTERM`
killed them mid-round and failed them as over budget. Its `Restart=on-failure`
carries no rationale anywhere in the tree — the observable difference is simply
that a **clean** exit is not restarted there, where the other three restart
whatever the exit status. Its `restart-forever.conf` drop-in also sets
`StartLimitIntervalSec=0`, so a crash loop is never rate-limited into a
permanently stopped service.

Every unit has the secrets dependency, which is the one that must never be
optional — a bridge with no shared SSO secret is worse than a bridge that is
not running.

View logs: `journalctl -u robothor-engine -f`

### The sign-in secrets the units need

`genus init` mints `AUTH_SECRET` and `GENUS_BRIDGE_SSO_SECRET` into the
workspace's `genus.env` (mode 0600). `genus doctor` reads that file from the
workspace, and so does the wizard's own `verify` step — but **systemd does
not**, because the units read `/etc/robothor/robothor.env`. Point them at it
once, with a drop-in:

```bash
sudo systemctl edit robothor-bridge
# [Service]
# EnvironmentFile=-<workspace>/genus.env
```

or copy the two lines into `/etc/robothor/robothor.env`. Without them the
bridge refuses every `/api/auth/sso` exchange and nobody can sign in. That used
to be invisible: the bridge's `/ready` answered green for eight days while one
instance was locked out of its own dashboard. Both halves now report it — the
bridge's `/ready` carries an `sso_secret` check, and `genus doctor`'s
`secrets.bridge_sso` is the one to run from a terminal.

### Secrets backends

`robothor-secrets.service` runs `scripts/load-secrets.sh` before the other
services start, and every service that needs a credential loads the file it
writes (`/run/robothor/secrets.env`, tmpfs, mode 0600). `ROBOTHOR_SECRETS_BACKEND`
in `/etc/robothor/robothor.env` chooses where that file comes from:

| Backend | Where the secrets live | What the loader does |
|---|---|---|
| `env` | `/etc/robothor/robothor.env`, a unit drop-in, or the container environment | writes an **empty** `secrets.env`, so each consumer's `EnvironmentFile=` resolves |
| `file` | a plaintext `KEY=VALUE` file you manage (`ROBOTHOR_SECRETS_BACKEND_FILE`, default `/etc/robothor/secrets.env`) | validates it and copies it to `secrets.env` at mode 0600 |
| `sops` | `/etc/robothor/secrets.enc.json`, encrypted to the age key at `/etc/robothor/age.key` | runs `scripts/decrypt-secrets.sh` |

Leave `ROBOTHOR_SECRETS_BACKEND` unset and the loader **auto-detects**: `sops`
if the encrypted store exists, otherwise `file` if the plaintext file exists,
otherwise `env`. It prints the backend it chose on one line, so
`journalctl -u robothor-secrets` says which path a boot took. Nothing about an
existing SOPS instance changes.

**SOPS is opt-in.** It used to be a prerequisite: the unit carried
`ConditionPathExists=/etc/robothor/secrets.enc.json` and the engine's
`ExecStartPre` ran the decrypt directly, so an operator without an age key could
not start the platform at all.

The `file` backend refuses anything it should not load, and says why in one
line:

- it must be a **regular file** at the configured path,
- its mode must be **0600 or 0400** — anything group- or world-readable exposes
  every credential the instance owns,
- it must be owned by **root or the service account** — otherwise a third party
  can rewrite what the platform loads into every service's environment.

Failures reach a human rather than degrading quietly: the loader exits non-zero,
`robothor-secrets.service` has `OnFailure=robothor-alert@%n.service`, and its
four consumers `Requires=` it. Nothing retries a `oneshot`, so a failed load is
a four-service outage that will not heal itself — see `infra/systemd/README.md`
for the recovery.

In Python, read a credential through the one accessor rather than `os.environ`:

```python
from robothor.secrets import get_secret, secret_source

get_secret("OPENROUTER_API_KEY")      # value, or None
secret_source("OPENROUTER_API_KEY")   # "env" | "vault" | "missing" | "unavailable"
```

It walks the process environment (whatever the backend put there) and then the
encrypted vault (`genus vault set …`), and never raises. The fourth source value
is the load-bearing one: **`unavailable` is not `missing`**. `missing` means the
credential is genuinely not configured; `unavailable` means the vault could not
be read, so nothing can say whether it holds the key. Collapsing the two is how
an unreachable credential store reads as an empty one. An unreadable vault sits
out five minutes before it is probed again, rather than putting a synchronous
database connect on the LLM hot path.

### Model providers

Agents name their models in the instance's `docs/agents/_defaults.yaml` (`model:
primary` and `fallbacks`, instance data) and in each manifest; the engine dials whatever those
name, and the credential for each provider comes from the environment. Set one
key per provider you use and name none you do not: a provider whose key is
absent is simply never tried.

The fleet default can also be changed from the dashboard's Providers page
(**Save default**) or the setup wizard. The engine writes `_defaults.yaml` into
its own manifest directory and reloads it before it answers, so the bridge
needs no access to the workspace volume for this.

The visual canvas (the dashboard's AI-generated view) has its own, optional
model: **Canvas model** on the same page, saved by the same **Save default**
as `model: canvas` in `_defaults.yaml`. A fast model is enough for it. The
canvas tries, in order, the `DASHBOARD_MODEL` environment variable (an
override, unset by default), the canvas model, the fleet's `primary`, and
`ROBOTHOR_LAST_RESORT_MODEL`; the first that answers draws the page. The
whole chain has one deadline, 15 seconds to decide whether the page needs
updating and 120 seconds to draw it, shared equally among the models but
never less than 5 and 30 seconds each, so on a long chain the last models
may not get a turn: that is why a fast canvas model is worth setting. Leave the
canvas model at "Same as the fleet default" and the canvas runs on whatever
the fleet runs on. Every id is dialled exactly as written, with no provider
prefix added, so the canvas works on any provider the instance has a key for.
When none of these is set, the canvas falls back to
`openrouter/google/gemini-2.5-flash-lite`, which needs an OpenRouter key.

| Models | Environment |
|---|---|
| `openai/*` | `OPENAI_API_KEY`; `OPENAI_API_BASE` when the key belongs to a regional project (for example a US data-residency key, which `api.openai.com` rejects) |
| `anthropic/*` | `ANTHROPIC_API_KEY` |
| `openrouter/*` | `OPENROUTER_API_KEY` |
| `gemini/*` | `GEMINI_API_KEY` (the Gemini Developer API, not Vertex) |
| `vertex_ai/*` | `VERTEXAI_CREDENTIALS` holding the service-account JSON itself (or a path to it), `VERTEXAI_PROJECT`, and `VERTEXAI_LOCATION`: a region such as `us-central1`, or the `us` / `eu` multi-region; `global` processes requests in any location, so a residency commitment usually rules it out |
| `bedrock/*` | The standard AWS credential chain, with no key of its own: a role attached to the engine's service account or instance, or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`, plus `AWS_REGION` (or `AWS_REGION_NAME`) naming the Region the request is sent from |

Amazon Bedrock models are named by inference profile, for example
`bedrock/us.amazon.nova-2-lite-v1:0`: the `us.` prefix keeps processing inside
United States Regions, where `global.` may route anywhere. The identity needs
`bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the
profile and on the model it routes to. Amazon's own models need nothing more;
a third-party model on Bedrock is sold through AWS Marketplace, so the account
also needs a payment method Marketplace accepts, or the first calls are refused
with an access error that names the payment instrument rather than a
permission.

A provider that sells a faster lane per request can be asked for it:
`service_tier: priority` beside `primary` in `_defaults.yaml`, or in one
agent's `model:` block, puts every call that agent's runs make in the lane.
It reaches the OpenAI API today, is billed at that provider's premium, and is
sent to no other route, so a fallback on another provider is unaffected.

Vertex AI is the Gemini surface covered by Google Cloud's enterprise terms; the
service account needs the Vertex AI User role on the project. The engine-wide
settings whose defaults name a provider (`ROBOTHOR_LAST_RESORT_MODEL`,
`ROBOTHOR_RLM_ROOT_MODEL`, `ROBOTHOR_RLM_SUB_MODEL`, `ROBOTHOR_VISION_REMOTE_MODEL`)
are listed in the [configuration reference](reference/configuration.md); point
them at a provider you have a key for, or the first run that reaches one fails.

## Preparing the dependencies by hand

The `local` substrate needs PostgreSQL and Redis running before `genus init`
will plan. This is how you get them there — it is not a fourth way to install
the platform.

### PostgreSQL

```bash
# Install pgvector extension
sudo apt install postgresql-16-pgvector  # Debian/Ubuntu

# Create the database and the roles. No schema is created here.
sudo -u postgres createdb robothor_memory
sudo -u postgres psql -d robothor_memory -c "CREATE EXTENSION vector"
sudo -u postgres psql -d robothor_memory -c "CREATE EXTENSION \"uuid-ossp\""
sudo -u postgres psql -c "CREATE USER robothor WITH PASSWORD 'your-password'"
sudo -u postgres psql -c "GRANT ALL ON DATABASE robothor_memory TO robothor"
sudo -u postgres psql -d robothor_memory -c "GRANT ALL ON ALL TABLES IN SCHEMA public TO robothor"
sudo -u postgres psql -d robothor_memory -c "GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO robothor"
```

#### Connection poolers

The engine and bridge keep their own connection pool and need a session that
outlives a transaction: each pooled connection is bound to its tenant and given
pgvector's scan mode once, and later transactions on it rely on both. Connect
them to PostgreSQL directly, or through a pooler in **session** mode. A
transaction-mode pooler (PgBouncer's `pool_mode = transaction`, for example)
hands each transaction to whichever server connection is free, so the tenant
binding can belong to another tenant and the scan mode can be missing.
`genus doctor --only db.session_settings` sets a throwaway session setting and
reads it back across several transactions; it fails, and `genus doctor` exits
non-zero, when they do not agree, because a tenant binding that may belong to
another tenant is a broken data boundary.

**Never hand a SQL file to `psql` to create the schema.** The only thing that
creates tables is the migrator — `genus init` runs it, the compose stack runs it
as a one-shot service, and you can run it yourself:

```bash
genus migrate
genus migrate --status
```

It reads `ROBOTHOR_DB_HOST`, `ROBOTHOR_DB_PORT`, `ROBOTHOR_DB_NAME`,
`ROBOTHOR_DB_USER` and `ROBOTHOR_DB_PASSWORD`, applies the whole ordered
manifest, and records each file in the `schema_migrations_v2` ledger with its
SHA-256 checksum. A schema created any other way leaves that ledger empty, and a
later upgrade cannot tell it apart from an empty database.

When the engine connects as a least-privilege role, that role cannot create
tables, so run `genus migrate` as the account that owns the schema — for example
`ROBOTHOR_DB_USER=<schema-owner> genus migrate`. The engine checks the ledger
read-only at startup. If a migration is pending, the ledger was never
initialised, or the ledger holds a verdict `genus migrate` cannot fix (DRIFT,
MISSING, an unadopted baseline, or AHEAD beside a pending migration), it logs
an error and raises one critical alert, because writes may be refused until it
is fixed. A ledger that is only AHEAD, the state a rollback leaves, logs a
warning and does not page. For the last
two, the alert sends you to `genus doctor --only db.migrations`, which the
least-privilege role can run (`genus migrate --status` needs the schema owner).
Restarts inside `ROBOTHOR_ALERT_COOLDOWN_SECONDS` do not page again for the
same condition. The stamp lives in
`ROBOTHOR_ALERT_STATE_DIR` when the engine can write it. The root-run pager
usually creates that directory as root, and then the stamp goes to
`ROBOTHOR_ALERT_FALLBACK_STATE_DIR` if set, otherwise to `engine-alert-cooldown`
beside it (under `/run/robothor` on a systemd install, which survives restarts),
and only as a last resort to the temp dir (`docs/runbooks/PAGING.md` explains
why).

If you are upgrading a database whose schema this migrator did not create — one
seeded by an SQL file mounted into `docker-entrypoint-initdb.d`, or by a
pre-ledger upgrade path — it refuses to run rather than replay migrations over
your data. Replaying is not harmless: `019_unified_session.sql` deletes chat
sessions, `035_drop_legacy_buddy_columns.sql` aborts mid-chain.

Adopt the history once. This records the baseline, plus every migration named in
the legacy `.robothor/migrations_applied.yaml` side-ledger, as applied *without
executing them*, then applies whatever genuinely remains:

```bash
genus migrate --adopt-baseline
```

Keep `.robothor/migrations_applied.yaml` until this has run — its `migrations:`
list is the only record of what the pre-ledger path applied, and it is retired
on its own once `schema_migrations_v2` covers every entry it names.
`genus migrate --status` shows the provenance of each row.

If that side-ledger is gone and the schema is past the baseline, `--adopt-baseline`
refuses a second time: adopting only `001_init` and then running everything after
it would be the same replay. Say how far the schema actually got instead:

```bash
genus migrate --status  # spell the id exactly; do not trust the applied/pending
                        # split here — reconciled rows are hearsay
genus migrate --adopt-through 040_memory_episodes
```

`--adopt-through <migration_id>` adopts every migration up to and including that
id without executing any of them, then applies the rest normally. It implies
`--adopt-baseline`, so it can be used on its own.

**Pick the id from the schema, not from the status output.** On a database in
this state the ledger's "applied" rows were copied from the legacy
`schema_migrations` table, which `018_migration_tracking.sql` backfills as far
as 018 regardless of what actually ran — so `--status` will happily suggest an
id that is nowhere near where the schema really is. Check which tables and
columns exist instead.

Adoption is effectively irreversible: undoing it means hand-editing
`schema_migrations_v2`. And a migration skipped by too late an id is recorded as
applied with a valid checksum, so it will never be reported as missing or as
drift — it becomes a permanent, silent gap in the schema. Err early: name the
last id you are *certain* of and let the remaining migrations apply, since
re-applying a migration whose objects already exist is the case those files are
written to tolerate.

#### Rolling back to an older release

Migrations only move forward; rolling back a release does not undo the schema.
The older release's migrator finds ledger rows its manifest does not list, and
it decides what they are by number:

| What the older release finds | Verdict | Effect |
|---|---|---|
| Every migration it ships, applied and undrifted, plus rows numbered **strictly above** its highest migration | `AHEAD` | Starts. A warning names the newer migrations; `genus doctor` reports `db.migrations` as failing (not fixable) until you roll forward. |
| An unknown row numbered at or below its highest migration | `MISSING` | Refuses. Usually the newer release's own migration, numbered at or below the older release's highest; sometimes a renamed file or another chain's migration. |
| A newer row while one of its own migrations is still pending | refused | Refuses. Applying an old migration over a schema a newer one has already changed is not a rollback. |
| Drift in any migration it ships | `DRIFT` | Refuses, as always. |

**Most rollbacks across a parallel-branch merge are refused.** Nothing makes
a later release number its migrations above an earlier one's: branches that
merge in a different order routinely land the same or a lower number (the
manifest has several migrations sharing one number). If any migration the
newer release added is numbered at or below the older release's highest, the
older release reports it as `MISSING` and its migration Job fails. Before you
roll back, compare the numbers: `genus migrate --status` on the newer release
lists what it applied, and the older release's `robothor/migrations/manifest.txt`
shows its highest. When the check fails, restore instead of rolling back.

Code written before a migration is expected to run beside it, because
migrations here are additive. If the release you are rolling forward from
shipped a migration that is not (one that drops or renames something the older
code reads), restore the database from before it instead (see
[PITR](runbooks/PITR.md)).

One migration is a deliberate exception that does not need a restore:
`167_agent_schedules_tenant_key` changes the `agent_schedules` primary key from
`agent_id` to `(tenant_id, agent_id)`. An older release beside it starts as
usual, and no ledger row needs deleting, but its `ON CONFLICT (agent_id)` upsert
no longer finds a matching key. Each write logs `Failed to upsert schedule for
<agent>`, the jobs stay in memory and keep firing, and rows already written stay
readable; only new and changed schedules stop reaching the table until you roll
forward. There is no reverse migration, because restoring the old key would
mean choosing which tenant's row survives.

**What an admin set in the running engine does not go back with it.** An older
release may not read it yet. The files and rows are kept, and apply again once
you roll forward. Until then:

| Set by an admin | Under a release that does not read it |
|---|---|
| An agent's standing instructions (`brain/agents/<id>.d/operator.md`) | They are missing from its prompt from the next run on, without an error. |
| A workflow's edited text (`brain/workflows/<id>.yaml`) or its schedule (`<id>.schedule.json`) | The shipped text runs, at the times in it. |
| A pause (`<id>.pause.json`) | The workflow runs at its next event or time. The events kept during the pause stay in `workflow_waiting_events`, unread. |

So before the older engine starts:

1. Resume every paused workflow and let its events run, unless it has to stay off.
2. Where a workflow has to stay off, or its shipped text must not run, take the
   `triggers` out of its file in the workflow directory (`docs/workflows/` in the
   workspace, or `ROBOTHOR_WORKFLOW_DIR`). It still loads, and no event or time
   starts it. Do not delete the file: the next `genus plugin sync` writes a
   plugin's file again where it is missing, and leaves a changed one alone.
3. Where an agent must not work without its standing instructions, add them to
   the end of its instruction file.

Once you have rolled forward, delete the files you changed and run `genus plugin
sync`, which writes the plugin's own again. Put a file of your own back by hand.

The rule lives in the release you roll back **to**. Rolling back to a release
older than it still refuses a newer ledger, and the migration Job fails; roll
forward again, or restore the database to a point before the newer release
migrated it.

### Redis

```bash
sudo apt install redis-server
# Set maxmemory in /etc/redis/redis.conf:
#   maxmemory 2gb
#   maxmemory-policy allkeys-lru
sudo systemctl enable --now redis-server
```

### Ollama

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3-embedding:0.6b
ollama pull Qwen3-Reranker-0.6B:F16
```

## Running `genus init` on a server

`genus init` is two phases. The first runs every step's check and prints the
plan; the second applies it, recording each finished step in
`<workspace>/.robothor/init_state.yaml` so an interrupted install resumes at the
next step rather than the first. If a **required** check fails, phase 2 never
starts: nothing is written and the command exits 1 naming the check. That is
what makes it safe to put in a provisioning script — it either produces a
running instance or changes nothing.

For an unattended install, give it everything up front:

```bash
export ROBOTHOR_DB_HOST=db.internal.test
export ROBOTHOR_DB_PASSWORD="$DB_PASSWORD"
export OPENROUTER_API_KEY="$PROVIDER_KEY"
genus init --yes --json \
  --owner-name "Ada Lovelace" --owner-email ada@example.com \
  --preset standard --secrets-backend sops
```

`--json` puts one document on stdout — `plan`, `steps`, `first_run_url` and
`exit_code` — with the human narration on stderr. No credential appears in
either stream; the setup token appears exactly once, inside `first_run_url`,
which is the point of it.

What the wizard writes, and where:

| What | Where | Why there |
|------|-------|-----------|
| Operator identity | `~/.robothor/owner.yaml` | The file the platform reads. Never `.env` — two files naming one operator is how an instance answers to one name and files CRM rows under another. |
| Settings (database, provider model, secrets backend) | `<workspace>/.robothor/config.yaml` | Written through the same writer `genus config set` uses. |
| Workspace pointer | `<workspace>/.env` | `ROBOTHOR_WORKSPACE` only — config.yaml lives inside the workspace and cannot say where it is. |
| Provider key | The instance vault, slot 1 | Secrets never go in config.yaml, which gets copied into bug reports. |
| Telegram bot token | `genus.env` on the compose substrate; **nowhere** on `local`, where `--telegram-token` verifies it and records only the bot's name | The channel and `genus doctor` both read `ROBOTHOR_TELEGRAM_BOT_TOKEN` from the environment — see the [quick start](quickstart.md#next-steps). |
| Resume state | `<workspace>/.robothor/init_state.yaml` | One `step: completed` line each. |

Re-running is routine. An existing `owner.yaml` is never overwritten, and
completed steps are skipped — except `ack`, `signin`, `services`, `verify` and
`link`, which run every time because each one mints, prints or checks something
that has to be current. On the compose substrate `render`, `up-infra`, `up` and
`wait` re-run too: reconciling a stack that is already up is what `up -d` is
for.

## First run on a headless box

A fresh instance has no operator account, so the dashboard's sign-in page has
nothing to render. The way in is the first-run wizard at `/setup`, reached with
a single-use token.

`genus init` prints that link at the end of an install. On a server you were not
watching — a container, a provisioning script, someone else's terminal — mint a
fresh one:

```bash
genus auth setup-link
```

It prints a URL carrying a token that is good once, for 30 minutes
(`GENUS_SETUP_TOKEN_TTL_SECONDS`). `--ttl 2h` widens the window for an install
you have to walk away from; `--json` is for a provisioning script. The command
is deliberately local-only: minting requires shell access to the box, which is
the one credential the wizard's gate can rely on before an account exists.

The printed address is `127.0.0.1` because that is the only address the wizard
can know is right: guessing a public hostname would hand the operator a URL
that does not resolve and a token that has already started expiring.
That is loopback on the **server**, so forward the port rather than exposing it:

```bash
ssh -L 3004:127.0.0.1:3004 box.example.test
```

Then open the printed link on your own machine. `genus init` prints this line
for you whenever stdin is not a terminal — a container, a provisioning script —
because then nobody is sitting at the machine the loopback address belongs to.

### Rate limiting the setup link

`POST /api/setup/claim` allows five attempts a minute per client address, and
the dashboard calls the bridge server-side — so unless the deployment says which
hop is its own edge, every claim on the appliance shares one bucket keyed on the
dashboard. Anyone who can reach `/setup` could then spend that quota
continuously and keep the real operator's claim answering 429 for the life of
their token.

Two allowlists have to agree before an address is believed, exactly as for
`POST /api/auth/login`:

```bash
GENUS_DASHBOARD_TRUSTED_PROXIES=10.42.0.7/32   # what the dashboard will vouch for
GENUS_TRUSTED_PROXIES=10.42.0.7/32             # whose X-Client-IP the bridge honours
```

Prefer a `/32` over a pod CIDR, which would cover every workload in the
namespace. With either unset nothing is asserted and the bridge falls back to
its own peer address — safe, but the limiter is then appliance-wide.

Once the wizard finishes — that is, the moment an operator account exists —
`/setup` and every route behind it answer 404, and `genus auth setup-link`
refuses to mint another. The completion signal is the owner row in the
database, not a file, so deleting anything on disk does not reopen it. From
then on the door is the sign-in page; a forgotten password is
`genus user set-password <email>`.

## Helm

The chart is `helm/genus-os`. It brings its own PostgreSQL and Valkey
subcharts (`postgres.enabled`, `valkey.enabled`) so a cluster with neither can
still render, and splits secret material into independently rotatable classes —
database, cache, signing, SSO/OIDC, dashboard, provider — with per-component
references enforced. The dashboard and the migration job cannot request the
privileged or provider classes.

Every release publishes the packaged chart to GHCR, so an install needs no
clone:

```bash
helm install genus oci://ghcr.io/ironsail-llc/charts/genus-os \
  --version X.Y.Z \
  --namespace genus --create-namespace \
  --values values.yaml

helm test genus --namespace genus
```

The chart version is the release tag with the leading `v` removed — the same
`vX.Y.Z` the images carry, because semantic-release bumps `Chart.yaml` in the
commit the tag points at and the publish job refuses to push when the two
disagree. `helm show values oci://ghcr.io/ironsail-llc/charts/genus-os
--version X.Y.Z` prints the defaults to start your own `values.yaml` from, and
an upgrade is the same line with `helm upgrade`.

**From a checkout**, for chart development and for a change you have not
released yet:

```bash
helm repo add groundhog2k https://groundhog2k.github.io/helm-charts/
helm dependency update helm/genus-os

helm install gos helm/genus-os \
  --namespace genus --create-namespace \
  --values helm/genus-os/values.yaml \
  --values helm/genus-os/values-local.yaml \
  --set vault.enabled=false

helm test gos --namespace genus
```

`values.yaml` carries the chart defaults; `values-local.yaml` is for
minikube/kind (Vault off, secrets created with `kubectl create secret`);
`values-staging.yaml` and `values-production.yaml` are the real environments,
and an infrastructure repository may layer a fourth file on top — it may narrow
a secret class or a NetworkPolicy, never collapse one. An upgrade is
`helm upgrade` with the same values; the release tag in
`values-production.yaml` is what semantic-release bumps and ArgoCD syncs.

### Upgrading the cache to Valkey

The bundled cache is now Valkey from the official valkey-io subchart, not the
groundhog2k Redis StatefulSet. The toggles still work: `redis.enabled` (or the
canonical `valkey.enabled`) deploys it, and `redis.host` and `redis.port` keep
their meaning. But on `helm upgrade` an instance that ran the bundled Redis
gets a new `{release}-valkey` workload with a new, empty volume. Nothing is
copied across, so the event bus's streams start empty: consumer-group offsets,
pending (unacknowledged) entries and the dead-letter queue from before the
upgrade are gone.

1. Let the bus drain before upgrading: stop new work, wait until every
   consumer group has acknowledged its pending entries, and deal with anything
   left in the dead-letter queue.
2. Move any server overrides. `redis.image`, `redis.storage`,
   `redis.resources`, `redis.initResources`, `redis.customLabels` and
   `redis.podLabels` configured the old subchart and now do nothing; size,
   resources and server settings live under `valkey.*` (`valkey.dataStorage`,
   `valkey.resources`, `valkey.initResources`, `valkey.valkeyConfig`).
3. Convert `global.imagePullSecrets` to a list of names. It is now
   `- ghcr-credentials`, not `- name: ghcr-credentials`: the chart's own
   templates add the `name:` wrapper, so a values file still passing maps
   renders `name: map[name:ghcr-credentials]` on every first-party pod and
   pulls from a private registry fail. (The old shape was unusable by any
   standard subchart, which is why it changed.)
4. Upgrade, then confirm `helm test` passes.
5. The old Redis claim is left in place and never migrated. Once the new cache
   is healthy, find it with `kubectl get pvc -n <namespace>` (the one named
   after `{release}-redis`) and delete it.

### Why `/ready` waits for an agent manifest

Production sets three values that the chart turns into engine environment
variables — the same three the compose release file sets:

| Value | Production | Environment variable |
|-------|------------|----------------------|
| `workspace.allowEmptyFleet` | `false` | `ROBOTHOR_ALLOW_EMPTY_FLEET` |
| `workspace.minAgentCount` | `1` | `ROBOTHOR_MIN_AGENT_COUNT` |
| `workspace.requiredAgentIds` | `[main]` | `ROBOTHOR_REQUIRED_AGENT_IDS` |

The engine's `GET /ready` loads every manifest in the workspace's manifest
directory and checks that set against `requiredAgentIds`. A manifest that will
not parse is reported **broken** (never absent), and a required id that is
missing makes readiness fail outright. So on staging and production the pod
stays unready until the instance manifest `docs/agents/main.yaml` exists in the
mounted workspace **and parses** — a fresh PVC starts unready on purpose,
because an engine with no fleet is not something to route traffic at.

Two ways to satisfy it:

- mount a PVC (`workspace.persistence.enabled: true`) and seed it — a
  provisioning job that runs `genus init`, or a restored snapshot;
- mount an immutable workspace from a ConfigMap
  (`workspace.configMap.name` + `items`), which must include
  `docs/agents/main.yaml` (instance data) and every instruction file it names.

Manifests are instance data: `docs/agents/` is gitignored, and the fleet an
instance runs is the operator's, not the platform's.

### Seeding a fleet

The wizard installs a named preset, and so can you afterwards — one code path
either way:

```bash
genus agent catalog                      # what the presets contain
genus agent install --preset standard
```

`minimal` is three agents (one of them with a nightly schedule of its own),
`standard` adds email triage,
calendar watch and briefings, `full` is the whole catalogue. `genus init
--preset NAME` does it during an install.

### Trusting the database's CA

Staging and production connect to PostgreSQL with `sslmode=verify-full`, so
every client has to trust the CA that signed the database server's
certificate. A managed Postgres usually presents a private CA that is in no
default trust store, and without it libpq fails with `root.crt does not
exist` before the first query. Put the CA bundle (PEM) in a ConfigMap in the
release namespace and name it in the values:

```yaml
database:
  sslMode: verify-full
  tls:
    caConfigMap: genus-os-db-ca   # ConfigMap in the release namespace
    caKey: ca.pem                 # key inside it holding the PEM bundle
```

```bash
kubectl -n <namespace> create configmap genus-os-db-ca --from-file=ca.pem=./db-ca.pem
```

The engine, bridge, orchestrator and the migration Job then mount that key
read-only under `/etc/genus/db-ca/` and set `PGSSLROOTCERT` to it; the
dashboard has no database access and gets nothing. A CA bundle is public
material, which is why it is a ConfigMap and not a Secret.

The chart refuses to render `verify-ca` or `verify-full` without
`database.tls.caConfigMap` in any environment, rather than ship a release that
passes CI and render and then cannot connect. The check looks at the TLS
settings, not the environment's name, so a new environment is covered without
anyone remembering to add it. If an environment really relies on libpq's
default `~/.postgresql/root.crt` lookup (the image or a mounted home directory
provides that file), say so explicitly:

```yaml
database:
  sslMode: verify-full
  tls:
    allowDefaultTrustStore: true   # pods provide ~/.postgresql/root.crt
```

Changing `database.tls` (the ConfigMap name or key), or anything else in the
migration Job's pod template (image, environment, labels, scheduling), gives
the Job a new name: the next sync runs migrations once with the new settings
instead of failing on an immutable Job, and a sync that changes none of it
leaves the completed Job alone. Rotating the CA inside the existing ConfigMap
needs no rename and no restart: kubelet refreshes the mounted file and libpq
reads it on each new connection.

### Mounting an extra volume

The engine, bridge and orchestrator each take `extraVolumes` and
`extraVolumeMounts`: lists of raw Kubernetes `volume` and `volumeMount`
objects that the chart renders verbatim into that component's pod, alongside
its own. A typical use is giving a plugin's state directory its own
PersistentVolumeClaim, separate from the workspace:

```yaml
engine:
  extraVolumes:
    - name: plugin-state
      persistentVolumeClaim:
        claimName: plugin-state     # a PVC you create in the release namespace
  extraVolumeMounts:
    - name: plugin-state
      mountPath: /var/lib/plugin-state
```

Each mount's `name` must match a volume in the same component, and must not
reuse a name the chart already gives its own volumes (`workspace`, `tmp`,
`runtime-cache`, `db-ca`, `migration-api-token`). The chart does not create the
claim. The engine runs one replica with the `Recreate` strategy, so a
`ReadWriteOnce` claim is safe there; the bridge and orchestrator run several
replicas with rolling updates, so give them a `ReadWriteMany` claim or a
per-pod volume such as `emptyDir`.

### Running child tenants in one release

Each entry in the chart's `tenants:` list runs one more engine, its own
workspace and its own tenant identity, beside the root engine, in the same
release. An empty list (the default) renders nothing extra. The list names
real tenants, so it belongs in your deployment's values, not in the chart. See
[Tenant cells](https://github.com/Ironsail-llc/genus-os/blob/main/helm/genus-os/README.md#tenant-cells) in the chart README for
what an entry renders and how to seed its workspace.

### Claude Code jobs (PR reviewer)

The released `python` image carries a pinned Claude Code CLI and the
`bubblewrap` and `socat` its Bash sandbox needs; the release workflow's
top-level `env` holds the version and checksums. Turn the jobs on with
`engine.coding.enabled`: the chart puts the coding workspace, the repo roots
and the PR reviewer's clone root under the engine's workspace volume (keep it
persistent) and selects token auth. Put `CLAUDE_CODE_OAUTH_TOKEN` and
`GITHUB_TOKEN` in the `engine-providers` Secret, and allow the engine egress to
the Git host and the model provider.

Under the chart's default pod security the sandbox cannot start: the runtime's
default seccomp profile refuses its user namespace and the masked `/proc`
refuses its `/proc` mount, so every job fails at its first shell command.
`engine.coding.sandbox.relaxPodSecurity: true` lifts exactly those two on the
engine container (`procMount: Unmasked`, an `Unconfined` or `Localhost`
seccomp profile) and sets `hostUsers: false` on the engine pod, which needs
nodes that support user namespaces. Nothing else in the release changes. See
[Claude Code jobs](https://github.com/Ironsail-llc/genus-os/blob/main/helm/genus-os/README.md#claude-code-jobs)
in the chart README for every value, and [PR reviewer](PR_REVIEWER.md#on-a-hosted-deployment)
for the reviewer's own settings.

### Webhook receiver (hooks)

The engine runs as one `Recreate` replica, so webhook deliveries to
`POST /api/webhooks/{channel}` fail while it restarts. The chart's optional
`hooks` component serves that path from its own pods (two replicas, a
surge-only rolling update, a disruption budget): each delivery is verified and
published to the event stream, and the engine consumes it from there.

```yaml
hooks:
  enabled: true
  channels:
    example:
      stream: example
      secret_env: EXAMPLE_WEBHOOK_SECRET
      signature_scheme: hmac_hex
```

`hooks.channels` takes the same keys as `docs/webhooks.yaml` (see
[Webhook ingress](event-bus.md#webhook-ingress)) and is mounted into the pods
as their `webhooks.yaml`. Each `secret_env` is read from the `engine-providers`
Secret. Route the public webhook path to the `<release>-hooks` Service once its
pods are ready; the engine keeps serving the same path until then. With egress
policies on, the hooks pods are in the default `redis` and `https` destination
classes: a `google_oidc` channel fetches Google's signing certificates over
HTTPS on every push, so an environment layer that overrides those lists must
keep `hooks` in them. The chart's README ("Hooks") lists every value and the
network-policy wiring.

## Production Checklist

- [ ] Set a strong `ROBOTHOR_DB_PASSWORD`
- [ ] PostgreSQL: tune `max_connections` (recommended: 200), `shared_buffers`, `work_mem`
- [ ] PostgreSQL: enable SSL for remote connections
- [ ] Redis: set a password if exposed beyond localhost
- [ ] Redis: set `maxmemory` and `appendonly yes` for durability
- [ ] Ollama: confirm the two required models are pulled — `ollama list` should show
      `qwen3-embedding:0.6b` and `Qwen3-Reranker-0.6B:F16`, which are what
      `genus init` installs and what memory search needs
- [ ] Ollama: confirm work is landing where you expect — `ollama ps` lists what is
      loaded and where it is running. `ollama run` on an embedding model generates
      nothing, so use the generation model for that check *if* you pulled it (it is
      an optional multi-gigabyte model, not one of the two above)
- [ ] Run `genus doctor` and clear every `required` failure (exit 0)
- [ ] Run `genus migrate --status` and confirm no drift and nothing pending
- [ ] Set up log rotation for `/var/log/robothor/`
- [ ] Rebuild vector indexes after initial data load: `REINDEX INDEX idx_facts_embedding_active`
- [ ] Set `ROBOTHOR_CAPABILITIES_MANIFEST` if the deployment keeps its
      `agent_capabilities.json` outside the workspace
- [ ] Set up monitoring (health endpoints return JSON)
- [ ] If a reverse proxy, ingress or tunnel sits in front of the dashboard, let it
      admit request bodies of about 22 MB on `POST /api/chat/send`: a chat message
      can carry three 5 MB files, base64-encoded (see
      [Attaching files](channels/webchat.md#attaching-files)). A smaller limit
      refuses those messages before they reach the dashboard
- [ ] Back up PostgreSQL daily (`pg_dump robothor_memory`)

## Diagnostics (`genus doctor`)

`genus doctor` is the single answer to "is this instance actually working?".
It replaces `genus config validate`, which still works and now prints a
deprecation note and runs `genus doctor --offline` — the free checks only, so a
runbook that still types it does not start spending provider budget. Its
`--json` shape is the doctor's; see
[Configuration](configuration.md#validate-is-now-an-alias-for-genus-doctor).

```bash
genus doctor                        # everything, as a table
genus doctor --json                 # the same report, machine-readable
genus doctor --only db.migrations   # one check
genus doctor --category secrets     # one category
genus doctor --offline              # nothing that costs money, leaves the box, or forks
genus doctor --fix                  # repair what can be repaired
genus doctor --fix --dry-run        # say what --fix would repair
```

### What it checks

| Category | Checks |
|----------|--------|
| `config` | settings resolve; no unknown keys in `config.yaml`; no deprecated names in use; nothing waiting on a restart |
| `database` | PostgreSQL reachable; migrations applied and undrifted; the `service` RBAC role is seeded |
| `redis` | Redis answers a PING |
| `models` | a provider credential resolves; the fleet's default model answers a one-token completion; Ollama is reachable |
| `channels` | Telegram is configured consistently (and `getMe` answers); a Slack bot token, if set, is shaped like one; `alerts.delivery`: at least one alert channel (Telegram, an `ROBOTHOR_ALERT_FALLBACK_CHANNELS` entry, or `ROBOTHOR_ALERT_WEBHOOK_URL`) can deliver a page, see `docs/runbooks/PAGING.md`, "Fallback channels for a page" (repository only) |
| `workspace` | Microsoft 365 only (skips on Google): the app credential works, the assistant's inbox and the owner's calendar are readable, a canary mailbox is **denied**, and the owner's mailbox timezone matches the instance. See [Microsoft 365](workspace/microsoft365.md#6-run-the-doctor) |
| `services` | engine, bridge, orchestrator and vision answer a health endpoint at the URL the deployment configured (`ROBOTHOR_ENGINE_URL`, `BRIDGE_URL`, `ORCHESTRATOR_URL`, `VISION_URL`), falling back to the loopback port their settings declare. On a split deployment that points bridge/orchestrator off-host and sets neither `VISION_URL` nor `ROBOTHOR_VISION_PORT`, vision reports not configured and is skipped |
| `manifests` | every agent manifest satisfies the schema; none is present-but-unreadable; `manifests.unrestricted_role` (recommended) lists every agent that declares no `role:` and so runs with the allow-all default service role; `manifests.prompt_files` (recommended) names every agent whose `instruction_file` or `bootstrap_files` entry does not exist in the workspace (the engine skips it and logs a warning once per agent and path) |
| `identity` | an operator is configured in `owner.yaml`; an owner account exists so somebody can sign in; `identity.tenant_name` (recommended) warns when the engine's tenant has no display name of its own (empty, the seed's `Default Instance`, or its id), since agents name the organisation by it |
| `secrets` | the secrets backend is usable; the JWT signing key resolves; the bridge SSO secret is set where auth is enforced. On a split deployment the engine skips `secrets.bridge_sso` when `BRIDGE_URL` points off-host, since only the bridge and dashboard read that secret; the bridge's `/ready` carries its own `sso_secret` check where it runs |
| `budget_stops` | `budget_stops.recent` (info): how many `budget_stop` steps the last 24 hours recorded, by stop and mode. See `docs/BUDGETS_AND_STOPS.md` (repository only) |
| `deferred_runs` | `deferred_runs.recent` (recommended): how many hook workflow runs the tool-call rate limit deferred in the last hour, by workflow, for this doctor's own tenant (`ROBOTHOR_TENANT_ID`, else the default tenant): engines for several tenants can share one Redis, and each tenant's counts are kept apart. It also reports what waits in each hook workflow's backlog now (its depth and the age of its oldest event, deepest five first), and fails when any backlog's oldest event has waited more than an hour. Warns past `ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD` (default 100), naming the top five workflows, and alerts in two tiers: past the warn threshold a `warning` alert, which becomes a row in the alert digest and does not page; past `ROBOTHOR_DEFERRED_RUNS_PAGE_THRESHOLD` (default 500, never below the warn threshold) a `critical` alert. A critical alert pages through the sender the engine daemon registers, so from the doctor's own process it reaches a person only when an alert channel can deliver outside the engine daemon; otherwise it is recorded as an undelivered alert, an `alert_fallback` notification row that the operator agent's heartbeat and first interactive turn show under unread alerts, and the doctor's failing check is the signal. The check's detail says which: page sent, page already sent this hour, or page not delivered from this process. Each tier makes at most one attempt an hour per tenant, the hour counted from that tier's last attempt, and a warning already sent does not hold back the page. An attempt that was not delivered is tried again after ten minutes, not on every run, so a doctor run every minute writes at most one undelivered-alert row per ten minutes; `--dry-run` sends nothing. It only reads the counts, so a second run reports the same number. Skips when Redis is unreachable. See [Agent Builder](AGENT_BUILDER.md#tool-call-rate-limit) |
| `host` | the installed systemd units match the repo (wraps `scripts/instance_doctor.sh`) |

Check ids are dotted `<area>.<name>`, for example `db.migrations` (category
`database`) or `budget_stops.recent` (category `budget_stops`). `--only` takes
the full id; `--category` takes the category from the table above.

Installed plugins may add their own checks through the `genus.doctor`
entry-point group. A plugin's check ids must be prefixed with its distribution
name and may not shadow a built-in; a plugin that breaks either rule has all of
its checks skipped and the refusal logged.

### Severities

| Severity | Meaning |
|----------|---------|
| `required` | the instance does not work. Exit code 1 |
| `recommended` | it works, but something an operator would want is missing or drifting. Reported; fatal only when `--only` names the check |
| `info` | recorded for the record; not a verdict |

A check that could not run — no credential, no systemd, Ollama not configured —
is reported as `skip` with the reason. A skip is never a pass.

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | no required check failed |
| 1 | a required check failed, or the one check `--only` named failed, whatever its severity |
| 2 | the doctor itself could not run (an unknown `--only` id, a registry that would not import) |

2 is deliberately separate from 1: "nothing is wrong" and "nothing was checked"
must never share an exit code, or a typo in a CI gate becomes a permanently
green build.

### What `--fix` covers

Two repairs, both idempotent, both re-run their own check afterwards and report
what the re-run found rather than what the repair claimed:

- `db.migrations` — applies pending migrations (the same work as
  `genus migrate`). Drift and a ledger row this checkout does not ship are
  **not** repairable; they need a human. A row newer than everything this
  release ships is what rolling back a release leaves behind: it is reported,
  the release runs, and rolling forward clears it (see
  [Rolling back to an older release](#rolling-back-to-an-older-release)).
- `db.rbac_service_role` — executes migration `107_seed_service_role.sql`.
- `db.rls_coverage` — executes migration `120_tenant_rls_cover_new_tables.sql`, which
  policies every `tenant_id` table that has no `tenant_isolation` policy yet.

Everything else reports the command to run. `identity.owner_account` is
deliberately not auto-fixable: minting a privileged account from a diagnostic
that can run on a timer would be a privilege-escalation path, not a repair.

Each check is time-boxed to five seconds (`--timeout S`); one that exceeds it is
reported as a failure and the run continues.

### From the dashboard

`GET /api/doctor` on the bridge serves the same report as `--json --offline`,
gated on the operator role. Its `status` and `checks` keys mirror the readiness
contract so the Helm's Health view renders either payload.

The bridge adds one row of its own, `bridge.engine` (severity `recommended`):
whether it reaches the engine's `GET /live`. Its `detail` names the address it
tried as `scheme://host:port/live` — never credentials, a path or a query from
`ROBOTHOR_ENGINE_URL` — and, on failure, the failure class (`ConnectError`,
`HTTP 403`, `timeout`). The probe has a two-second budget and runs on every
request, outside the memo.

The bridge's `/ready` probes the same address but does **not** gate on it: an
unreachable engine breaks every Helm call the bridge proxies, but not sign-in,
the CRM or this report, and pulling the bridge out of its Service would take
those down too. So `/ready` still answers by its own checks and adds two keys:

| Key | Value |
|-----|-------|
| `engine` | `"ok"`, or `"unreachable:<class>"` (`unreachable:ConnectError`, `unreachable:HTTP 503`) |
| `degraded` | `true` when the engine is unreachable; absent otherwise |

Alert on `degraded`, not on the status code. Each failed probe also logs
`Readiness check engine failed: <class>` at warning level.

It runs **offline**, under a 30-second budget for the whole run on top of the
per-check five seconds, and its report is **memoised for 30 seconds behind a
single-flight lock** — concurrent polls share one run, and a poll inside the
window reuses the last report rather than running the doctor again. Use the CLI
when you need an answer taken just now. This is what a Health panel polls: online, every
refresh would make a paid completion through the fleet's default model, a call
to Telegram and a fork of the host script, so two operator tabs at 30-second
intervals would be thousands of provider calls a day caused by a dashboard.
The three checks that cost money, leave the box or fork report themselves
`skip` with the reason; run the CLI for those. Checks the total budget does not
reach are reported as **not run**, never as passing.

### The Helm's Observe pages

Three more operator surfaces on the bridge, behind the same operator gate as
`/api/doctor` (owner or admin, platform tenant, never a service token).

**Memory.** `GET /api/memory/facts` pages what this tenant believes, newest
first, filtered by `q` (which goes through the same search path as
`/api/memory/search`), `entity`, and `active=true|false|all`. The filters
compose: `q` with `entity` still filters by entity. `cursor` is keyset
pagination over the browse order only — combined with `q` it is a `422`, because
a relevance ranking has no keyset.

`POST /api/memory/facts/{id}/forget/preview` writes nothing. It lists
the named fact and linked active summaries in `would_deactivate`. The
`references` object includes the fact's entities, counts of active
episodes and insights tied to the evidence, and memory blocks that
quote the text. For text shorter than twelve characters, the preview
skips the block scan and returns `references.blocks_scanned = false`.

`POST /api/memory/facts/{id}/forget` requires a reason of 3–500 characters.
Genus makes the fact inactive and records an end date if it lacks one.
A replaced value can be forgotten once and keeps its original end date.
A second forget returns `409`. A fact in another tenant returns `404`.
The audit row records the fact ID and reason without the fact text.

Forgetting or changing the text or entities retires generated summaries
with recorded links to the fact. It also retires episodes and insights
that used the evidence. Both responses include `withdrawn_summary_ids`
for summaries actually retired in the transaction. The original records
and independently active facts remain.

`PATCH /api/memory/facts/{id}` corrects one **active** fact: a body of
`fact_text`, `entities` (a list of names) or both, and a `reason` under the
same 3–500 rule. Before the row changes, its original text, entities and the
editing operator are written to `memory_facts_audit` with
`reason = 'operator_edit'`. The row then carries
`metadata.operator_confirmed = {at, by}`, which `GET /api/memory/facts` returns
as `operator_confirmed`, and a recomputed `content_hash`. An edit whose text
matches another active fact is a `409` ("an active fact with this text already
exists"); an inactive fact is a `409`, as for forget; another tenant's fact
is a `404`. A text under 15 characters is a `422` unless the fact's category is
`decision`, `preference` or `resolution`, because the nightly quality prune
retires shorter facts in every other category. The
`memory.edit` audit event carries the fact id and the reason, never the old or
the new text. **A text edit refreshes the fact's vector when the bridge can
reach the embedding provider**, in the same request; an entities-only edit, or
one that saves the same words, leaves the vector alone. When the provider is
not reachable from the bridge the edit still saves, keeps the old vector and
sets `metadata.embedding_stale = true`, which the fact payload returns as
`embedding_stale`: vector search ranks the fact by its old wording until it is
re-indexed (by a later text edit; there is no background re-index yet). The
vector is never cleared, because nothing backfills a missing one. The
embedding gets one attempt within 8 seconds, so an unreachable provider costs
the save at most that long rather than outlasting the dashboard's 30-second
request timeout.

**An operator-confirmed fact is the operator's word, and no automatic path
retires it.** When a later extraction contradicts or updates it, the new
extraction is stored already superseded by the confirmed fact, so the
pipeline's reading stays on record while the operator's stays active; the
nightly quality prune, consolidation, dechurn and resolution capture all skip
it. Only an operator's forget (or another edit) changes it.

The bridge needs `ROBOTHOR_OLLAMA_URL` and `ROBOTHOR_EMBEDDING_MODEL` to reach
the embedding provider; without them it tries `127.0.0.1:11434`. On the Helm
chart the `ollama` egress class admits the bridge, but the chart sets neither
variable: the deployment supplies them in the bridge's environment.

**Audit.** `GET /api/controls/audit` reads the guardrail change log
(`feature_flag_audit`, written on every `PATCH /api/controls`), newest first.
Each change is also a `control.set` event in the audit log (flag, value,
reason, actor), and a change whose reason is blank or longer than 500
characters is refused with a 422.
`GET /api/audit/events.csv` exports the audit log itself — same filters as
`/api/audit/events`, up to 5,000 rows, as a `text/csv` attachment. Both admit
the `auditor` role as well as an operator; nothing else on `/api/controls`
does. Cells are sanitised, run through the platform's secret redactor, and
anything a spreadsheet would evaluate is prefixed with an apostrophe, so an
audit detail cannot become a formula or carry a credential off the box. A
failed export is a real `500` rather than an empty file.

An agent's tool calls are recorded with the agent's id as `actor`, so
`?actor=<agent id>` is the filter by agent identity; the Helm's Audit page
offers the fleet's ids in an Agent picker for an operator (the fleet listing is
operator-only, so an auditor types the id into Actor instead), and the export
carries the same filter.

**Who sees which rows.** Since migration 163 every `audit_log` row records the
tenant it happened in — a bridge request's *acting* tenant, else the writing
process's own. The platform tenant's operator or auditor, **at home**, still
reads the appliance-wide trail: every tenant, independent root tenants such as
the benchmark sandbox, and the rows written before the migration (which carry
no tenant). Everyone else — a child tenant's admin, and a root admin acting in
a child — reads `/api/audit/events`, its CSV and `/api/audit/stats` for the
acting tenant and, for an owner or admin, its descendants, and never the
untenanted rows. The `<tenant>` in the filename is the acting tenant. The
guardrail change log remains appliance-wide. `/api/audit/guardrails` inherits
tenant scope from its parent runs, but its appliance-wide view stays with the
platform's operator or auditor at home; that root-only reader and the
guardrail part of `/api/audit/stats` widen RLS for their queries.

**Logs.** `GET /api/logs/units` lists the units that may be followed — derived
from the unit files `scripts/install-units.sh` installs, so a unit added to
`infra/systemd` appears without a code change — and `GET /api/logs?unit=…`
serves the last `lines` (1–1000) of one, with optional `since` (`30m`, `1h`,
`7d`, or an ISO-8601 timestamp) and a `grep` substring applied in the bridge,
never by journalctl. Every message passes through the platform's secret
redactor before it leaves the process.

**Logs need journald**, and a container does not have it. Both routes answer
`{"available": false, "reason": "…"}` with a `200` when `journalctl` is absent
or unusable — the Helm renders that as "not available on this deployment"
rather than an error. On a systemd install the bridge runs as
`$ROBOTHOR_SERVICE_USER`, which must be able to read the journals it is asked
for: membership of `systemd-journal` is enough for the system journal, and the
route reports `available: false` rather than empty output if it is missing. In
Kubernetes and Docker Compose, use the container runtime's own log stream.

**Where a container's logs are.** Pods and containers write their logs to
standard output, and the cluster's log tool (`kubectl logs`, `docker compose
logs`, or the log service the cluster ships to) is where they are read. When
there is no `journalctl` at all, the unavailable answer of `GET /api/logs/units`
says so in a `hint`; a `journalctl` that is installed but fails gets no hint,
because that is a systemd host. Every unavailable answer carries `logs_url`:
the value of `GENUS_LOGS_URL`, or `null` when it is unset. Set it to
the page where this deployment's logs are viewed and the Logs page links to it.
With the Helm chart, set `logs.url`; the chart renders `GENUS_LOGS_URL` on the
bridge only when the value is non-empty. The URL is shown to every operator, so
it must be **credential-free**: never a link that carries a token.

```yaml
logs:
  url: https://logs.example.com/search?service=genus-os
```

### Using the Observe pages

The Helm's **Admin** place carries three tabs over those routes. Memory is
owner/admin; Audit and Logs also admit the read-only `auditor` role, and the
navigation reflects that: an auditor sees those two and not Memory.
The gating in the Helm is a convenience; the bridge checks the caller's role on
every request regardless of what the browser shows.

**Admin › Memory** lists what the instance believes, newest first, with a
search box, an entity filter and an active/inactive/all switch. Browsing pages
with a cursor; searching does not — a relevance ranking has no place to resume
from, so the page offers a wider ranking instead of a next page, and never
reports "N of M" (a search filtered by entity returns a short page for reasons
that have nothing to do with how many facts match).

**Forget** previews the linked summaries, episodes and insights and asks for
a reason. The page flags memory blocks that still quote the text or says
when the text was too short to check. A change to shared evidence refreshes
the generated part of [working context](memory-system.md#memory-blocks).
The engine saves ambiguous older notes for operator review while continuing
to refresh the block. Check manual notes and other blocks separately.
A fact may still appear in the original history.

**Edit** corrects a fact that the pipeline got wrong. It opens an editor under
the fact with its text, its entities as a comma-separated list (shown back as
chips), and a reason of 3–500 characters for the audit record. Saving keeps the
original text in the fact's history first, then shows the row as the bridge
stored it, with an **Operator-confirmed** badge. If another active fact already
says the same thing, the save is refused with that message and the editor stays
open. Inactive facts cannot be edited, and a text under 15 characters is
refused for most facts, because the nightly quality prune would retire it.
Changing the text refreshes the fact's search vector when the bridge can reach
the embedding provider. When it cannot, the card says **search index pending**:
search ranks the fact by its previous wording until it is re-indexed.

**Updating the Memory page.** Update the Bridge and dashboard together.
When the rollout finishes, refresh open pages. A new dashboard requires a
revision from the Bridge to submit an edit or Forget. Older clients that
omit the revision can still write without a comparison. An older Bridge
can ignore a revision even when the page sends one. During an upgrade or
rollback, wait for all replicas to match before relying on conflict checks.

The Memory page keeps the draft if the server reports a changed fact.
Review the current text and names before retrying. A stale Forget needs
a new preview. Use **Inactive** or **All** to find an original that has
already been replaced. It can be forgotten once. The preview shows a lower
bound on other archived inputs to a withdrawn summary. Those inputs stay
archived. The actual change uses current links at confirmation time.

**Admin › Audit** has two tabs: the audit log itself, and the guardrail
change log (every `PATCH /api/controls`, with the reason its operator typed).
**Export CSV** is a plain download link carrying the same filters the table is
showing, up to 5,000 rows. For the platform's operator or auditor at home it is
the whole appliance; for anyone else it is the acting tenant and, for an owner
or admin, its descendants. The events tab has no cursor: "Load more"
re-reads a larger window up to the route's 500-row ceiling, and anything bigger
is an export.

**Admin › Logs needs journald.** In a container there is none, and the page
says so calmly rather than showing an error — nothing is broken. It says the
deployment writes its logs to standard output and that they are read with the
cluster's log tool, shows the bridge's reason underneath, and offers **Open
logs** (a new tab) when `GENUS_LOGS_URL` is configured. Auto-refresh is hidden
in that state, because there is nothing to beat, and **Refresh** asks the bridge
again whether journald is available. Where journald is present, pick a unit from the derived allowlist,
choose 50/200/1000 lines and a time window, and filter. Auto-refresh is off by
default and beats every ten seconds when switched on: each read is one
`journalctl` process on the box. The "window full" notice means the line limit
was reached, not that there is nothing else to find, and the filter is applied
to the **redacted** message — so the pane cannot be used to confirm a value it
will not show.

### Using the Plugins page

**Admin › Settings › Plugins** is not an Observe page and does not sit on the routes
above — it is the operator screen over `/api/plugins`, and it is named here
because it is the other place the Helm writes to the box. It lists one card per
installed distribution, records the lockfile on a box nobody has shelled into,
turns a plugin off, and reloads the engine once afterwards. A damaged lockfile
is reported as what it is: the engine ignores such a file entirely, so every
plugin that was turned off is loading again. See
[Disabling and the lockfile](PLUGINS.md#disabling-and-the-lockfile).

### Acting in another tenant from the Helm

A root-tenant owner or admin whose `GET /api/tenants/accessible` lists more
than one tenant gets a **tenant picker** in the Helm's top bar; anyone with a
single tenant never sees it. Picking a tenant calls the dashboard's
`POST /api/session/switch-tenant`, which asks the bridge to switch and keeps
the acting token inside the existing session cookie (the browser never holds
it), then reloads the page; an **"Acting as … — Switch back"** banner stays
under the header until you return home. The bridge refuses unless
`GENUS_TENANT_SWITCH_MODE=enforce` (see
[Tenant switching over the API](configuration.md#tenant-switching-over-the-api)),
and the picker shows that refusal rather than switching. Because a refresh
always hands back a home token, the dashboard re-enters the acting tenant after
each refresh and, if that is refused, drops to home and says so.

Every engine call the dashboard makes goes to the engine of the tenant in the
session's token — a root admin acting in a child tenant, and equally a user
whose home is a child tenant, on every request. The URL is chosen in three
steps: `GENUS_TENANT_ENGINE_URLS` (a JSON object `{"<tenant>": "<url>"}`), then
`GENUS_TENANT_ENGINE_URL_TEMPLATE` (a URL containing the literal `{tenant}`),
then `ROBOTHOR_ENGINE_URL`. Each of the first two also answers to its older
alias, `ROBOTHOR_TENANT_ENGINE_URLS` and `ROBOTHOR_TENANT_ENGINE_URL_TEMPLATE`;
the `GENUS_` name wins when both are set. The root tenant
(`ROBOTHOR_DEFAULT_TENANT`, default `default`) always uses
`ROBOTHOR_ENGINE_URL`, and a malformed override or template fails the request
instead of falling back to the root engine.

### The command centre

An owner or admin of a tenant with child tenants, signed in to that tenant, gets
**Command centre** as the first tab of Admin (`?v=admin&tab=org`): one card per
company with its status in words (OK, Needs attention, No activity, Could not
read), runs and failures in 24 hours, the 7-day success rate, cost, failing
agents with the classified reason, agents failing in a row, overdue schedules,
open and overdue tasks with the oldest overdue ones and their age in days, and
the last activity, all as of one time shown in the header. The page reads the
figures when it is opened and when **Refresh** beside that time is clicked,
never on its own, because each read leaves an audit row in every child.
Companies needing attention come first. While acting in a child the entry is hidden and the page
is refused; switch back first. Clicking a card switches into that company when
`GENUS_TENANT_SWITCH_MODE=enforce`, and is not a link otherwise. Who sees what
is in [Tenant hierarchy](runbooks/TENANT_HIERARCHY.md#the-command-centre); the
route is in
[configuration](configuration.md#the-command-centre-over-the-api).

Each child company's card also carries a **Connected** block, read from
`GET /api/org/connections` at the same moments as the figures: the company's
plugins with their versions, their connection checks counted as ok, warn and
fail with the failing ones named, and how many of its tools a parent's agent
may use remotely, split into reads and writes. A company whose connections could not be read
says so in one quiet line. Against a bridge without that route the cards read
exactly as before, with no error.

## Health Endpoints

| Service | Endpoint | Expected |
|---------|----------|----------|
| Engine | `GET /health` on :18800 | `{"status": "ok"}`; `/ready` is the one an orchestrator gates on, and it carries the fleet check |
| Orchestrator (RAG API) | `GET /health` on :9099 | `{"status": "ok"}`; `optional.vision` (beside `components`, so it never degrades the dashboard's view) reports whether the last proxied vision call reached the vision service (`available`, `last_error`), without affecting `status` |
| Bridge | `GET /health` on :9100 | `{"status": "ok"}`; its `/ready` also checks the orchestrator and the SSO secret, and reports the engine without gating on it (see below) |
| Dashboard | `GET /api/health` on :3004 | 200; `/api/ready` is what the compose healthcheck polls |
| Vision | `GET /health` on :8600 | `{"status": "ok", "mode": "..."}` |

The engine's `/health` also carries `startup_ms`: how long this process took
from start to READY=1, or `null` while it is still starting. The same number
is logged once at startup as `STARTUP <total>ms <step>=<ms> ...`, one entry
per startup step, so a slow restart names the step that cost it. Steps that do
not depend on one another (resuming interrupted runs, coding jobs, the manifest
scan and system-prompt warm-up) run concurrently; the order the rest keep is
written out at the top of `daemon.main`. The manifest directory is read once
per startup and shared, the database pool and every installed agent's system
prompt are warm before READY=1, and webchat sessions are read off the event
loop and applied before any channel (web, Telegram, Slack, inbound) starts, so
the first message after a restart sees its history.

## Verified fleet artifacts

`robothor.templates.fleet_release.build_release(source, destination, specification)`
compiles an explicit inventory of native agents, workflows, Markdown knowledge,
plugin wheels and optional sales settings into a new artifact directory. It
validates native contracts and references, inspects wheels without importing them,
rejects credential literals in text members, and hashes every member. Source and
platform Git revisions are required metadata; the caller must establish their
provenance. Build into a trusted output directory with a unique destination.

The returned `release_id` fingerprints the complete canonical metadata and member
hashes. Retain it outside the artifact. Call
`verify_release(artifact, expected_digest=release_id)` to detect changed, missing,
additional or symlinked members. Reading the expected digest from the artifact
itself would not establish the externally reviewed version.

The artifact records `activation: not_installed`. Sales integration switches must
be disabled in its settings. Artifact publication does not install plugins, change
the workspace, reconcile schedules, migrate a database or enable integrations.
Coordinated runtime cutover, rollback, plugin installation checks and readiness
remain separate deployment requirements. Existing individual-agent installation
must not be described as an atomic fleet cutover.

`robothor.templates.fleet_snapshot.load_snapshot(artifact, expected_digest=...)`
captures verified bytes in memory and checks member hashes again during capture.
Its `agent(agent_id)` method returns a fresh native `AgentConfig` with immutable
knowledge tuples. `build_system_prompt` and declared warmup-context loading use
those captured files, bypassing workspace reads and the legacy prompt cache.
They refuse references outside the snapshot. Changing or removing the artifact
after admission cannot substitute knowledge in that admitted run; subsequent
admissions reverify it. The [sales runtime](SALES_INTELLIGENCE.md#native-workflow-execution)
supports selecting such a release explicitly. Other manifest-loading callers
retain their existing behavior until a coordinated installer integrates them.

`robothor.templates.fleet_store.stage_release(source, workspace,
expected_digest=...)` privately stages the complete verified artifact at
`.robothor/fleet-releases/<fingerprint>`. Concurrent staging is serialized;
repeated staging reverifies the existing destination. Drift is refused rather
than repaired in place. Files and directory entries are flushed before the
completed directory is published. Interrupted staging can be retried against the
same reviewed fingerprint. A crash after publication is recovered by reverifying
the destination. Hidden staging directories are never runtime lookup targets.

Staging does not change the active release setting, install wheel code, copy
manifests into the loose fleet directories or register schedules. Artifact
metadata remains unchanged. The native sales runner and stager share the same
validated lookup-path function.

Native sales queue ticks hold a shared `sales-fleet` maintenance gate for their
tenant. A controller can acquire an exclusive
`robothor.operations.gates.gate(operations, "sales-fleet")` before its settings
transaction; busy gates refuse immediately. Acquire this gate before settings
or work-row locks. Shared gates allow stop, inbox and research work to proceed
concurrently. Cancelling a caller waits for its bounded worker and gate cleanup,
so a workflow timeout does not falsely report an idle worker boundary.

The gate uses a pooled PostgreSQL transaction for the duration of a queue tick.
A future cutover controller must also inspect durable job/action leases and
unresolved provider effects: an available advisory gate alone cannot prove
quiescence after a process or database failure. Schedule generation, deployed
platform/plugin identity, rollback and activation acknowledgements remain
coordinator requirements.

### Durable sales deployment transitions

Migration 130 adds monotonic sales-settings revisions and tenant-scoped
`sales_deployments` records. `robothor.sales.deployment.DeploymentCoordinator`
prepares a transition against an exact settings revision and staged artifact.
It takes the exclusive maintenance gate, checks running sales jobs (including
expired leases), executing/unknown sales actions and unresolved sales/Pipedrive/
Instantly effects, then records the previous and proposed configurations. Only
one transition may prepare per tenant. The durable pending record blocks native
queue admission across controller/process restarts.

`commit` requires a runtime verifier dependency and rechecks the artifact,
settings revision and unfinished-work conditions. It writes the selected release,
agent/workflow bindings, transition status and audit event in one transaction.
All five integration switches are off after deployment. Current operational
settings, including budgets and policy references, are preserved. A settings edit
after preparation invalidates commit, even if later edits restore the same values.
The normal settings API cannot bypass the coordinator to change managed bindings.

`robothor.engine.source_identity.SourceIdentity` supplies a source-checkout
identity primitive. Capture it once when establishing a runtime generation and
retain it: verification requires the expected clean Git revision and unchanged
tracked-file inventory, including filesystem modification history. Untracked
files in the engine and bridge package trees also refuse verification. A source
edit followed by restoration still requires a fresh generation. The native sales
runtime captures this identity before subsystem construction. Wheel/container installations without a Git
checkout require separate build provenance; a version label is insufficient.
Installed plugin payload verification is described in [Plugins](PLUGINS.md#installed-payload-verification).
Neither primitive by itself establishes loaded-code or schedule readiness.

`prepare_rollback` creates another guarded transition from the latest committed
deployment to its previous structural configuration. It preserves current
operational settings and also leaves integration switches off. `abort` requires
verification that the previous runtime has been restored before it clears the
pending record; it preserves newer operator settings. Failed verification or a
transaction failure leaves the pending transition recoverable and admission closed.

`robothor.engine.sales_runtime.NativeSalesRuntime` supplies the native verifier
for source-checkout engines and service-only fleet plugins. Its async `prepare`,
`commit` and `abort` methods serialize control on the engine loop. Commit/abort
reconcile the selected snapshot, then run the database coordinator off-loop; the
coordinator's synchronous verification bridges back to the owning loop. Evidence
is bound to the exact durable transition, restoration direction and schedule
generation. Callers cannot submit proof dictionaries. Cancellation drains the
actual control transaction before releasing the control lock.

The daemon captures source and plugin startup identity before subsystem
construction, attaches the runtime to its native scheduler, and bootstraps it
after APScheduler starts. A committed selection is reverified and reconciled.
A pending transition loads no managed jobs and remains pending until explicit
commit or abort; restart never chooses between them. `/ready` includes a native
sales check. Failed sales bootstrap preserves core engine/operator access while
managed admission stays closed. Every managed queue admission also verifies
artifact bytes, source identity, installed plugin payload and schedule state;
file work runs off-loop and completes before a worker starts.

Plugin checks pin the boot governance record, installed file history and native
plugin generation. Replacement, edit/restoration or reload requires restart.
Service factories must resolve through the native registry from declared files
inside the governed installed distribution. Runtime inspection uses captured
wheel bytes. Other plugin extension groups and non-Git build provenance need
explicit support. Native preparation refuses an unsupported nonempty unmanaged
sales baseline before creating a transition. Production cutover remains separate
from these implemented controls and their isolated validation.

### Helm sales deployment controls

Open **Sales → Manage sales deployment**. A new workspace can be initialized with
all five integrations explicitly paused through the existing sales settings API.
Inspect a separately retained staged-release fingerprint, review its source and
platform revisions and agent/workflow/adapter inventory, and enter a change reason.
Preparation uses the displayed settings revision. It closes queue admission but
does not install or select the release. The pending panel shows the immutable
target and the restoration target before commit or cancellation.

The engine mounts human-only routes under `/api/admin/sales-deployment`:

| Method | Suffix | Behavior |
| --- | --- | --- |
| GET | root | Selected release, settings revision, pending transition, readiness, control activity and up to 20 recent transitions |
| GET | `/releases/{fingerprint}` | Verify and describe a staged artifact without selecting it or returning filesystem paths |
| POST | `/prepare` | Prepare the exact release using `release_id`, `expected_revision` and `reason` |
| POST | `/transitions/{id}/commit` | Reconcile and commit the exact pending transition; body is `{}` |
| POST | `/transitions/{id}/abort` | Verify restoration before cancellation; requires `reason` |
| POST | `/transitions/{id}/rollback` | Prepare rollback of the latest committed transition using `expected_revision` and `reason`; does not commit it |

Every route requires a verified human owner/admin identity, `engine:control` and
the engine's tenant. Service tokens and insecure development identities are
refused. Request contracts reject caller-supplied tenants, actors, readiness proof
and activation switches. Preparation attribution is shown as **Prepared by**;
the actual committing/restoring human is independently recorded in the operation
audit. Readiness responses report observed engine state, not client assertions.

The narrow Next.js `/api/sales/deployment/[[...path]]` proxy forwards the verified
human session token directly to the engine. It accepts only the listed operation
shapes and typed identifiers, ignores caller authorization headers, refuses
redirects and does not cache responses. It never substitutes a bridge service
identity. UI initialization uses the existing human-scoped bridge settings API.

The UI invalidates inspection when the fingerprint changes and disables mutations
while another control operation runs. An uncertain response never causes an
automatic retry: refresh authoritative status before another change. Successful
commit and rollback leave integrations paused. A staged artifact or an installed
fleet is not proof that provider connectivity or the customer pilot has succeeded.

### Managed workflow schedule generations

`robothor.engine.fleet_schedules.FleetSchedules` reconciles a verified snapshot's
cron workflows through the native workflow engine and APScheduler. It owns only
the definitions and jobs it introduces, refuses collisions with loose workflows,
removes retired jobs and preserves unrelated schedules. Call it on its owning
engine event loop while the deployment's durable pending record blocks queue
admission. Interrupted reconciliation invalidates the generation until retried.
The initial supported baseline is an empty managed fleet; existing loose sales
workflows require a separately verified migration rather than silent adoption.

Verification checks the exact workflow definitions, callback identity and
arguments, cron fields/timezone, running scheduler, non-paused jobs and execution
limits. Every reconciliation creates a fresh generation, even when restoring the
same release. An old callback or an in-flight workflow reaching the queue after
reconciliation is refused. A managed queue tick requires an in-process native
invocation matching its tenant, selected release and workflow; it rechecks the
generation inside shared admission before invoking a worker. Unmanaged fleets
retain their existing behavior. HTTP arguments cannot supply this context.

This component is tested through native scheduled execution, tool registry,
service identity and queue admission against the isolated database. Additional
native deployment tests exercise actual source verification, coordinator commit,
restart, rollback, restoration and cancellation recovery. These establish the
integrated deployment path in isolation; they do not prove a live customer pilot.

## Directory Structure (systemd install)

The unit templates spell the workspace `/opt/robothor` and
`scripts/install-units.sh` renders that to `$ROBOTHOR_WORKSPACE`, so the first
path below is wherever you pointed the workspace:

```
/opt/robothor/                        # the workspace ($ROBOTHOR_WORKSPACE): brain/, docs/agents/, .robothor/
/etc/robothor/robothor.env            # unit environment; the install step above
                                      # sets it 640, nothing enforces that
/run/robothor/secrets.env             # tmpfs, 0600, written by robothor-secrets.service
/run/robothor/restart-requests/       # 0700; the filename is the authorization
/var/log/robothor/                    # logs
/var/lib/robothor/backup-state/       # last-good backup markers — must survive a reboot
/var/lib/robothor/slo-state/          # the daily watch's last-good marker
/var/lib/robothor/alert-spool/        # pages that could not be delivered yet
/usr/local/lib/robothor/              # the restart handler, root-owned and outside the checkout
```

`/var/lib/robothor` holds evidence that has to outlive a reboot, which is why
those three are not on tmpfs — a marker that vanishes at boot reads as an
outage that is not happening.
