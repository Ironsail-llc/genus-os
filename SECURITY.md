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

An advisory whose flawed code is deleted from the image is not a temporary
disposition: the flaw is not shipped, so the entry needs no expiry date. The
build must fail if the deleted code is still there.

Current temporary dispositions: none.

Flawed code deleted from the image:

| Package | Advisory | What is deleted |
|---------|----------|-----------------|
| `pillow` 13.0.0 | CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9) | `PIL.ImageMath` and its C module, the only code the flaw is in, removed in `Dockerfile.python`. Nothing in this repository, the locked runtime set or the rest of Pillow imports it. No Pillow release has the fix yet, and `pip-audit` judges by version, so CI ignores this one id. An install without the image still has the module, unused. Once a fixed release is locked, delete the removal step, the ignored id and this row. |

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
