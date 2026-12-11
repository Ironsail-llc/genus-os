# Security Policy

## Reporting a Vulnerability

**Please do not open a public issue for security vulnerabilities.**

Report vulnerabilities privately via [GitHub Security Advisories](https://github.com/Ironsail-llc/genus-os/security/advisories/new). You will receive a response within 48 hours acknowledging your report, and we will work with you on a fix before any public disclosure.

## Supported Versions

| Version | Supported |
|---------|-----------|
| Latest `main` | Yes |
| Older releases | Best effort |

## Security Measures

Genus OS employs defense-in-depth security across secrets management, agent execution, and access control. For detailed inventories and compliance mappings, see:

- **[Security Controls Inventory](https://github.com/Ironsail-llc/genus-os/blob/main/docs/compliance/SECURITY_CONTROLS.md)** — 20+ controls across 6 categories
- **[SOC 2 Mapping](https://github.com/Ironsail-llc/genus-os/blob/main/docs/compliance/SOC2_MAPPING.md)** — controls mapped to Trust Service Criteria
- **[HIPAA Mapping](https://github.com/Ironsail-llc/genus-os/blob/main/docs/compliance/HIPAA_MAPPING.md)** — generic platform safeguards for healthcare deployments

### Audit API

Programmatic audit access is available via the Bridge API:
- `GET /api/audit/events` — query audit log with time/type/actor filters
- `GET /api/audit/guardrails` — query guardrail events (blocked/warned/allowed)
- `GET /api/audit/stats` — aggregated statistics for rolling time windows

### Summary of Repository Controls

- **Secrets boundaries**: Helm supports per-workload Vault projections, while
  systemd deployments can use SOPS, age, and tmpfs. Provisioning, rotation,
  revocation, and evidence remain deployment responsibilities.
- **Security gates**: CI scans repository history with Gitleaks, audits Python
  dependencies without standing exceptions, and blocks critical image findings
  in the release workflow.
- **Access control**: Dashboard OIDC, signed service tokens, route-specific
  scopes, tenant binding, and Engine tool-dispatch authorization are enforced
  by repository code. IdP configuration and repository rulesets are external.
- **Agent containment**: Manifest allowlists, execution guardrails, lifecycle
  hooks, budget limits, and optional per-run container isolation reduce the
  agent execution boundary; operators must configure least privilege.
- **Credential files are never read by agents**: `read_file` refuses `.env`
  and `*.env` files, SOPS `*.enc.*`, key material (`*.pem`, `*.key`, SSH keys),
  `.netrc`/`.pgpass`, cloud credential files and anything under `.ssh`, `.aws`,
  `.kube`, `/run/robothor` or `/etc/robothor` before opening them
  (`robothor/engine/secret_paths.py`), and `exec` refuses a command that would
  print one (`cat`, `grep`, `head`, `sed` on the file, or a bare `printenv`)
  while still allowing the file to be sourced for an authenticated command.
  Tool output is still scanned and redacted, and every credential warning is
  recorded in `agent_guardrail_events`.
- **Recovery and payment minimization**: Encrypted, checksummed snapshots and
  token-only client/operational payment contracts are implemented mechanisms,
  not evidence of a deployed recovery objective or PCI compliance.

See the controls inventory for exact implementation evidence, limitations, and
required operator actions. Repository mechanisms alone do not prove that a
control is operating in a deployed environment.

## Dependency Advisory Policy

The Python dependency gate runs `pip-audit` without standing advisory
exceptions. Dependency floors are raised when a fix is available, and any new
advisory fails CI and release builds until it is remediated. If an advisory
cannot be fixed immediately, its temporary, time-bounded disposition must be
documented here and approved through security review, with an expiry date; an
entry past its expiry date must be removed or renewed through the same review,
never left in place.

Current exceptions:

| Advisories | Package | Recorded | Expires |
|------------|---------|----------|---------|
| PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405, PYSEC-2026-4406 | orjson | 2026-12-11 | 2027-01-11 |

**orjson.** Published 2026-12-08 and 2026-12-10: a hash-collision key
substitution and a use-after-free on a released `memoryview` in `loads()`, and
two heap buffer overflows in `dumps()`. Every published release through 3.13.0
(the newest) is affected and none lists a fixed version, so no dependency floor
can clear them. orjson stays a declared dependency because some litellm
releases import it from their completion path without declaring it (see the
comment in `pyproject.toml`). In the locked set (litellm 1.100.4), orjson is
imported only by the litellm proxy server, which this project never runs, and
by FastAPI's `ORJSONResponse`, which this project never uses; the platform's
own code does not import it. Removal condition: when orjson publishes a release
outside all four advisories, raise the floor in `pyproject.toml` to it, update
`uv.lock`, and drop the four `--ignore-vuln` flags from the `security` job in
`.github/workflows/ci.yml`. If no fixed release exists by the expiry date, this
entry is renewed or the dependency removed through security review.

## Scope

The following are in scope for security reports:

- The `robothor` Python package and its dependencies
- The Agent Engine and its tool registry
- The CRM Bridge API
- The Helm dashboard
- Authentication and authorization mechanisms
- Secret handling and storage

Out of scope:

- Third-party services (Twilio, Google APIs, etc.) — report to those providers directly
- Social engineering attacks
- Denial of service attacks
