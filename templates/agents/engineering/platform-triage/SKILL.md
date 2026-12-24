---
name: Platform Triage
version: "2026-12-24"
description: Intakes structured non-PHI platform defect reports via A2A, keeps one open bug per error_code + component (commenting new correlation references), and checks bug status
format: robothor-native/v1
department: engineering
---

# Platform Triage

A least-privilege A2A v1.0 receiver agent (`visibility: org`) exposing the
`file-platform-bug` and `check-platform-bug` skills. It accepts structured,
non-PHI JSON defect payloads (`component`, `severity`, `error_code`,
`correlation_ref`, optional `surface`), keeps one open bug per `error_code` +
`component` via `jira_search` / `jira_create_issue` / `jira_add_comment`, and
returns structured non-PHI bug status via `jira_get_issue`.

## Variables

- **jira_project**: target issue-tracker project key (default: `ENG`)
- **accepts_from**: allowlist of authorized `<tenant>:<agent>` A2A callers (default: `[]`)
- **timezone**: timezone for timestamps (default: `UTC`)
- **reports_to** / **escalates_to**: supervisor agent (default: `main`)

## Dependencies

- Issue-tracker credentials configured on the engine for `jira_search`,
  `jira_get_issue`, `jira_create_issue`, and `jira_add_comment`
- Cross-tenant A2A handoff grant (`non_phi` with a closed JSON `input_schema`)
  when accepting reports from child tenants

See docs/A2A.md.
