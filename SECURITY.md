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

CI audits the Python runtime set (`pip-audit`) and the release tooling
(`npm audit`, high and critical only) on every pull request and before every
release.

- A change that adds a dependency version with a known advisory fails at once.
- An advisory newly published for a version already on `main` does not block
  unrelated work. CI warns, and blocks every change and release once the
  deadline passes: 3 days for critical, 7 for high, 30 for moderate and low,
  counted from the advisory's review date. An unknown severity gets 3 days, and
  an advisory that cannot be looked up blocks.

Dependabot raises an alert and, when a fixed version exists, opens the upgrade
pull request. If an advisory cannot be fixed by its deadline, its temporary,
time-bounded disposition must be documented here and approved through security
review, with an expiry date; an entry past its expiry date must be removed or
renewed through the same review, never left in place.

Current temporary dispositions:

| Package | Advisories | Why it cannot be fixed now | Expires |
|---------|-----------|----------------------------|---------|
| `pillow` 13.0.0 | CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9) | Medium severity, published 2026-12-22 with no fixed release: the newest `pillow` (13.0.0) is still affected. The crash needs an integer divide or modulo through `PIL.ImageMath`; nothing in this repository or in the locked runtime set imports that module, and images are only opened, resized and re-encoded. The fix is merged upstream and due in 13.1.0 (milestone 2027-01-02); the expiry leaves time for a late release. The gate ignores only this id. Raise the floor and delete this row as soon as a fixed release exists. | 2027-01-29 |

The gate itself fails from the day after a disposition's expiry date, whether or
not the entry was removed.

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
