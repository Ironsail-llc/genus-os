# Reading Guide

The instance workspace `brain/`, tunnel configuration, systemd units, and host
paths are deployment-specific data and may be absent from a clean checkout. Use
the in-repository platform references below when an instance document is not
present; do not treat an instance path as a shipped security control.

## System Map

| Path | Real Location | Purpose |
|------|--------------|---------|
| `brain/` | `${ROBOTHOR_WORKSPACE}/brain/` (instance data — absent from a clean checkout, and not a shipped control) | Optional private workspace: memory, instructions, scripts, and identity. What belongs there rather than in tracked code is `docs/PLATFORM_INSTANCE.md` |
| `robothor/engine/` | In-repo Python package | Python Agent Engine: LLM runner, tool registry, Telegram bot, scheduler, hooks, workflow engine |
| `app/` | In-repo Next.js application | The Helm dashboard/BFF; OIDC session boundary and read-only generated views |
| `robothor/health/` | In-repo Python package | Garmin health data sync (every 15 min → PostgreSQL → daily memory) |
| `templates/` | (real directory) | Bootstrap templates for new Genus OS instances |
| Cloudflare config | Operator-managed instance path | Optional tunnel/edge routing; not shipped authentication |
| `crm/` | In-repo directory | CRM stack: native PostgreSQL tables, Bridge, Docker Compose |
| `robothor/migrations/manifest.txt` | In-repo package data | Canonical ordered PostgreSQL migration chain |
| `helm/genus-os/` | In-repo Helm chart | Kubernetes workloads, secret classes, ServiceAccounts, readiness, and NetworkPolicy |

## What to Read First

| Task | Read first |
|------|-----------|
| Deploying Genus OS for a company | `docs/enterprise/00-overview.md` — the eight-page guide: install, identity, channels, agents, secrets, backup and upgrade, operate |
| Installing an instance | `docs/quickstart.md` — the one install path, both substrates |
| What a release changed, and for whom | `docs/release-notes.md` (operators / admins / agent authors). `CHANGELOG.md` is the commit-level developer record |
| Writing the release note for a change you are shipping | `changelog.d/README.md` + `docs/DOC_MAINTENANCE.md` |
| Deploying (compose upgrade, systemd units, Helm) | `docs/deployment.md` |
| Diagnosing an instance | `genus doctor`; `docs/deployment.md` (Diagnostics) |
| Why a turn is slow, measuring it, the performance tunables | `docs/PERFORMANCE.md` |
| What a setting does | `docs/configuration.md` (the tour) + `docs/reference/configuration.md` (generated, every setting) |
| What a command does | `docs/reference/cli.md` (generated from the parser) |
| Runbooks for the first instance only | `docs/instance/README.md` |
| Working on vision | `robothor/vision/` + `docs/SYSTEM_ARCHITECTURE.md` (reference-appliance section) |
| Viewing the webcam | The deployment's own vision route, behind whatever it puts in front of it — instance configuration, not a shipped endpoint. `robothor/vision/` + `infra/tunnel/README.md` |
| Changing cron behavior | `docs/CRON_MAP.md` (instance-local, not shipped) + the deployment's agent manifests/scheduler configuration |
| Understanding memory/RAG | `docs/memory-system.md` + `robothor/memory/` |
| Sending emails or calendar | `robothor/engine/tools/handlers/gws.py` (gws native tools + gog CLI fallback) |
| Voice calling | instance-local, not shipped — no unit template or package ships for it |
| Cloudflare tunnel routes | `infra/tunnel/README.md` + `robothor/tunnel.py` |
| Adding new tunnel subdomain | `infra/tunnel/cloudflare.yml.template` + `genus tunnel generate` |
| Python Agent Engine | `robothor/engine/` package — runner, tools, session, config, Telegram, scheduler |
| Engine CLI | `genus engine {run,start,stop,status,list,history,workflow}` |
| Using deep reasoning | `robothor/engine/rlm_tool.py` |
| Engine API endpoints | `SERVICES.md` (Engine API Endpoints section) |
| Engine HTTP/WebSocket authorization | `robothor/engine/auth.py` + `robothor/engine/tests/test_engine_auth.py` |
| Agent scaffold | `genus agent scaffold <id> [--description "..."]` |
| Computer use / desktop control | instance-local, not shipped — the virtual-display units are `infra/systemd/robothor-xvfb.service` and `infra/systemd/robothor-vnc.service` |
| Instance identity / persona | instance-local, not shipped — `docs/PLATFORM_INSTANCE.md` says where it lives |
| Model selection | `docs/agents/*.yaml` `model:` blocks (instance-local, not shipped) + `robothor/engine/models.py` |
| Agent session startup | `docs/agents/INSTRUCTION_CONTRACT.md` + `robothor/engine/session.py` |
| Health data | `robothor/health/` |
| CRM / contacts / conversations | `crm/` directory + `docs/SYSTEM_ARCHITECTURE.md` (CRM stack section) |
| Bridge service / webhooks | `crm/bridge/bridge_service.py` |
| Contact resolution | `robothor/identity/resolvers.py` + `robothor/crm/dal.py` |
| Memory blocks | `robothor/memory/blocks.py` + `docs/memory-system.md` |
| Services & ports | `SERVICES.md` |
| Connecting an external API/MCP | `docs/CONNECTORS.md` (generic REST→MCP bridge for Claude Code + engine) |
| Hardware & infrastructure | `docs/SYSTEM_ARCHITECTURE.md` (reference appliance) + `docs/PLATFORM_INSTANCE.md` |
| Writing or running tests | `docs/TESTING.md` + `conftest.py` |
| Production go-live / hardening | `docs/PRODUCTION_HARDENING_TODO.md` |
| Security control scope and limitations | `docs/compliance/SECURITY_CONTROLS.md` |
| Dashboard OIDC/session boundary | `app/src/lib/auth.ts` + `app/src/proxy.ts` + `crm/bridge/routers/auth.py` |
| Read-only generated dashboards | `app/src/lib/dashboard/` + `app/src/components/canvas/srcdoc-renderer.tsx` + `robothor/engine/dashboards/completions.py` |
| Kubernetes deployment boundary | `helm/genus-os/README.md` + environment values |
| Database upgrades | `robothor/migrations/manifest.txt` + `robothor/db/migrate.py` + upgrade-safety integration test |
| Backup / restore | `docs/runbooks/SNAPSHOT_RESTORE.md` + `genus snapshot --help` |
| Shared workspaces (rooms): kinds, access, schedules, editions | `docs/WORKSPACES.md` + `robothor/rooms/` package |
| Private Assistant chats: who can read one, what is kept | `docs/ASSISTANT.md` + `robothor/assistant/` package |
| People's own sign-ins to other apps | `docs/CONNECTIONS.md` + `robothor/connections/` package |
| Interactive views: sources, actions, saved views | `docs/VIEWS.md` + `robothor/views/` package |
| Parent and child tenants, SSO domains, moving accounts | `docs/runbooks/TENANT_HIERARCHY.md` + `genus tenant --help` |
| Entity authority / treasury | `docs/ENTITY_KERNEL_TREASURY.md` |
| Customer or Genus payment data | `docs/compliance/PAYMENT_DATA.md` |
| Managing agents | `docs/AGENT_BUILDER.md` |
| Building a new agent | `genus agent scaffold <id>` + `docs/AGENT_BUILDER.md` (section 4) |
| Agent manifest schema | `docs/agents/schema.yaml` + `docs/AGENT_BUILDER.md` (section 4) |
| Instruction file contract | `docs/agents/INSTRUCTION_CONTRACT.md` |
| Rolling back an agent | Reviewed Git history for its manifest/instructions + `python scripts/validate_agents.py --agent <id>` |
| Agent validation | `python scripts/validate_agents.py` |
| Workflow engine | `docs/AGENT_BUILDER.md` (section 3) + `docs/workflows/*.yaml` + `robothor/engine/workflow.py` |
| Vault / credential storage | `robothor/vault/` + `genus vault --help` |
| Mail/calendar provider (Google or Microsoft 365) | `docs/workspace/microsoft365.md` + `robothor/workspace/` package |
| Federation / multi-instance | `docs/FEDERATION.md` + `robothor/federation/` package |
| Federation CLI | `genus federation {init,invite,connect,status,list,export,suspend,remove}` |
| NATS server (federation transport) | `docs/FEDERATION.md` + the deployment's NATS config/service definition |
| Updating documentation | `docs/DOC_MAINTENANCE.md` |
