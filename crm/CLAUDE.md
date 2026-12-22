# crm/

- Name-only contact lookups prefer the operator: when `resolve_contact()` or `search_people()` matches the operator's first, last or nickname and no channel identifier disambiguates, the operator row wins even if other contacts share the name. The link is `tenant_users.person_id → crm_people.id` (migration 039, from `~/.robothor/owner.yaml`); see `get_owner_person()` in `robothor/crm/dal.py` and root rule 12.
- Tests: `pytest crm/tests/`; bridge unit tests `pytest crm/bridge/tests/ -m "not integration and not slow and not e2e"`; integration (Postgres + Redis) `pytest crm/ -m "integration and not llm" -v`.
