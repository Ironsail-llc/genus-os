---
name: Platform Triage
version: "2026-12-24"
description: Intakes structured non-PHI platform defect reports via A2A, deduplicates by correlation_ref, and files engineering bug tickets
format: robothor-native/v1
department: engineering
---

# Platform Triage

A least-privilege A2A v1.0 receiver agent (`visibility: org`) exposing the
`file-platform-bug` skill. It accepts structured, non-PHI JSON defect payloads
(`component`, `severity`, `error_code`, `correlation_ref`, optional `surface`),
deduplicates against existing issues via `jira_search`, and files a new bug
ticket via `jira_create_issue` only when no matching ticket exists.

## Variables

- **jira_project**: target issue-tracker project key (default: `ENG`)
- **accepts_from**: allowlist of authorized `<tenant>:<agent>` A2A callers (default: `[]`)
- **timezone**: timezone for timestamps (default: `UTC`)
- **reports_to** / **escalates_to**: supervisor agent (default: `main`)

## Dependencies

- Issue-tracker credentials configured on the hub engine for `jira_search` and
  `jira_create_issue`
- Cross-tenant A2A handoff grant (`non_phi` with a closed JSON `input_schema`)
  when accepting reports from child tenants

See docs/A2A.md.
