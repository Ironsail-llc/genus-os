"""Tenant management CLI — create, list, inspect, claim SSO domains, move accounts and workloads."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse


def _tenant_has_phi(tenant: dict[str, Any]) -> bool:
    settings = tenant.get("settings")
    if not isinstance(settings, dict):
        return False
    return bool(
        settings.get("contains_phi") is True
        or str(settings.get("data_classification") or "").strip().lower() == "phi"
    )


def _resolve_root_tenant_id(tenant: dict[str, Any], get_tenant_fn: Any) -> str:
    current_id = str(tenant["id"])
    parent_id = tenant.get("parentTenantId") or tenant.get("parent_tenant_id")
    seen = {current_id}
    depth = 0
    while parent_id and parent_id not in seen and depth < 32:
        seen.add(parent_id)
        current_id = str(parent_id)
        depth += 1
        parent_row = get_tenant_fn(current_id)
        if not isinstance(parent_row, dict):
            break
        parent_id = parent_row.get("parentTenantId") or parent_row.get("parent_tenant_id")
    return current_id


def cmd_tenant(args: argparse.Namespace) -> int:
    """Dispatch tenant subcommands."""
    subcmd = getattr(args, "tenant_command", None)
    if subcmd == "create":
        return _cmd_create(args)
    if subcmd == "list":
        return _cmd_list()
    if subcmd == "status":
        return _cmd_status(args)
    if subcmd == "set-domains":
        return _cmd_set_domains(args)
    if subcmd == "set-phi":
        return _cmd_set_phi(args)
    if subcmd == "move-account":
        return _cmd_move_account(args)
    if subcmd == "move-workload":
        return _cmd_move_workload(args)
    if subcmd == "grant-handoff":
        return _cmd_grant_handoff(args)
    if subcmd == "list-handoffs":
        return _cmd_list_handoffs(args)
    if subcmd == "revoke-handoff":
        return _cmd_revoke_handoff(args)

    print(
        "Usage: robothor tenant "
        "{create|list|status|set-domains|set-phi|move-account|move-workload|"
        "grant-handoff|list-handoffs|revoke-handoff}"
    )
    return 1


def _cmd_create(args: argparse.Namespace) -> int:
    """Create a new tenant with optional Telegram user binding."""
    from robothor.crm.dal import create_tenant_with_user, get_tenant
    from robothor.memory.blocks import seed_blocks_for_tenant

    tenant_id = args.id
    display_name = args.name or tenant_id
    telegram_user_id = getattr(args, "telegram_user_id", None)
    parent = getattr(args, "parent", None)

    # An existing tenant is finished, not refused, when a previous create was
    # interrupted after the row was written: seeding is idempotent, so a rerun
    # adds whatever blocks are missing and says so.
    existing = get_tenant(tenant_id)
    if existing:
        seeded = seed_blocks_for_tenant(tenant_id)
        if seeded:
            print(f"Tenant '{tenant_id}' already existed; seeded {seeded} missing memory blocks.")
            return 0
        print(f"Error: Tenant '{tenant_id}' already exists.", file=sys.stderr)
        return 1

    if telegram_user_id:
        create_tenant_with_user(
            tenant_id=tenant_id,
            display_name=display_name,
            parent_tenant_id=parent,
            telegram_user_id=telegram_user_id,
            user_display_name=display_name,
        )
    else:
        from robothor.crm.dal import create_tenant

        create_tenant(
            tenant_id=tenant_id,
            display_name=display_name,
            parent_tenant_id=parent,
        )
        seed_blocks_for_tenant(tenant_id)

    print(f"Tenant '{tenant_id}' created successfully.")
    if telegram_user_id:
        print(f"  Telegram user {telegram_user_id} linked.")
    print("  Memory blocks seeded.")
    return 0


def _cmd_list() -> int:
    """List all tenants."""
    from robothor.crm.dal import list_tenants

    tenants = list_tenants(active_only=False)
    if not tenants:
        print("No tenants found.")
        return 0

    print(f"{'ID':<25} {'Name':<30} {'Active':<8} {'PHI':<5} {'Parent'}")
    print("-" * 86)
    for t in tenants:
        # list_tenants returns the API shape (models.tenant_to_dict).
        active = "yes" if t.get("active", True) else "no"
        phi = "yes" if _tenant_has_phi(t) else "no"
        parent = t.get("parentTenantId") or "-"
        print(f"{t['id']:<25} {t.get('displayName') or '':<30} {active:<8} {phi:<5} {parent}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    """Show tenant details, memory stats, and recent run counts."""
    from robothor.crm.dal import get_tenant

    tenant_id = args.tenant_id
    tenant = get_tenant(tenant_id)
    if not tenant:
        print(f"Tenant '{tenant_id}' not found.", file=sys.stderr)
        return 1

    from robothor.crm.tenant_domains import sso_domains_of

    # get_tenant returns the API shape (camelCase keys).
    print(f"Tenant: {tenant['id']}")
    print(f"  Name:   {tenant.get('displayName') or '-'}")
    print(f"  Active: {tenant.get('active', True)}")
    print(f"  Parent: {tenant.get('parentTenantId') or '-'}")
    print(f"  Contains PHI: {'yes' if _tenant_has_phi(tenant) else 'no'}")
    print(f"  SSO domains: {', '.join(sso_domains_of(tenant)) or '-'}")

    # Read the tenant's rows in ITS scope. With RLS on, a root shell's own
    # binding sees none of a child's blocks or runs and would report zeros.
    from robothor.db.connection import tenant_scope

    with tenant_scope(tenant_id):
        _print_tenant_activity(tenant_id)
    return 0


def _print_tenant_activity(tenant_id: str) -> None:
    """Memory blocks and the last week's run count for one tenant."""
    try:
        from robothor.memory.blocks import list_blocks

        blocks = list_blocks(tenant_id=tenant_id)
        block_list = blocks.get("blocks", [])
        print(f"\n  Memory blocks: {len(block_list)}")
        for b in block_list:
            size = b.get("size", 0)
            written = b.get("last_written_at") or "never"
            print(f"    {b['name']:<25} {size:>5} chars  (last: {written})")
    except Exception as e:
        print(f"\n  Memory blocks: error ({e})")

    try:
        from robothor.db import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM agent_runs "
                "WHERE tenant_id = %s AND created_at > NOW() - interval '7 days'",
                (tenant_id,),
            )
            count = cur.fetchone()[0]
            print(f"\n  Runs (last 7d): {count}")
    except Exception as e:
        print(f"\n  Runs: error ({e})")


def _cmd_set_domains(args: argparse.Namespace) -> int:
    """Replace the email domains a tenant claims for SSO provisioning."""
    from robothor.crm import dal
    from robothor.crm.tenant_domains import (
        InvalidSsoDomainError,
        SsoDomainConflictError,
        normalize_sso_domains,
    )

    tenant = dal.get_tenant(args.tenant_id)
    if not tenant:
        print(f"Tenant '{args.tenant_id}' not found.", file=sys.stderr)
        return 1
    try:
        domains = normalize_sso_domains(list(args.domains))
        settings = {**(tenant.get("settings") or {}), "sso_domains": domains}
        ok = dal.update_tenant(args.tenant_id, settings=settings)
    except (InvalidSsoDomainError, SsoDomainConflictError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not ok:
        print(f"Error: could not update tenant '{args.tenant_id}'.", file=sys.stderr)
        return 1
    print(f"Tenant '{args.tenant_id}' SSO domains: {', '.join(domains) or '(none)'}")
    return 0


def _cmd_set_phi(args: argparse.Namespace) -> int:
    """Mark or unmark a tenant as holding regulated data (contains_phi)."""
    from robothor.crm import dal
    from robothor.tenancy.root_shell import root_shell_refusal

    raw = str(getattr(args, "contains_phi", "")).strip().lower()
    if raw not in {"true", "false"}:
        print(
            f"Error: --contains-phi must be 'true' or 'false' (got {args.contains_phi!r}).",
            file=sys.stderr,
        )
        return 1
    contains_phi = raw == "true"

    tenant = dal.get_tenant(args.tenant_id)
    if not tenant:
        print(f"Tenant '{args.tenant_id}' not found.", file=sys.stderr)
        return 1

    root_id = _resolve_root_tenant_id(tenant, dal.get_tenant)
    refusal = root_shell_refusal("genus tenant set-phi", {root_id})
    if refusal is not None:
        print(f"Error: {refusal}", file=sys.stderr)
        return 1

    settings = {**(tenant.get("settings") or {}), "contains_phi": contains_phi}
    ok = dal.update_tenant(args.tenant_id, settings=settings)
    if not ok:
        print(f"Error: could not update tenant '{args.tenant_id}'.", file=sys.stderr)
        return 1
    print(f"Tenant '{args.tenant_id}' contains_phi: {'yes' if contains_phi else 'no'}")
    return 0


def _cmd_move_account(args: argparse.Namespace) -> int:
    """Move one account, and every row linked to it, to another tenant."""
    from robothor.auth import accounts
    from robothor.cli import cli_actor

    found = accounts.accounts_for_email(args.email)
    if args.from_tenant:
        found = [a for a in found if a["tenant_id"] == args.from_tenant]
    if not found:
        where = f" in tenant '{args.from_tenant}'" if args.from_tenant else ""
        print(f"Error: no account for {args.email}{where}.", file=sys.stderr)
        return 1
    if len(found) > 1:
        tenants = ", ".join(str(a["tenant_id"]) for a in found)
        print(
            f"Error: {args.email} has an account in more than one tenant ({tenants}); "
            "choose one with --from <tenant>.",
            file=sys.stderr,
        )
        return 1

    try:
        report = accounts.move_account(
            str(found[0]["id"]),
            args.to,
            actor=cli_actor(),
            role=args.role,
            dry_run=args.dry_run,
            detach_person=getattr(args, "detach_person", False),
        )
    except accounts.AccountMoveError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0
    verb = "Would move" if report.dry_run else "Moved"
    print(f"{verb} {report.email} from '{report.from_tenant}' to '{report.to_tenant}'")
    if report.role_after != report.role_before:
        print(f"  Role: {report.role_before} -> {report.role_after}")
    for table, n in report.counts.items():
        print(f"  {table:<25} {n}")
    if report.company_unlinked:
        print(
            f"  Company unlinked: {report.company_unlinked} stays in '{report.from_tenant}'; "
            "the moved contact no longer points at it"
        )
    if report.left_behind:
        print(f"  Private chats and what goes with them stay in '{report.from_tenant}':")
        for table, n in report.left_behind.items():
            print(f"    {table:<23} {n}")
    if report.new_person_id:
        print(f"  New CRM contact: {report.new_person_id} (the old one stays in the source)")
    if not report.dry_run:
        print(f"  Sessions revoked: {report.sessions_revoked}")
    return 0


def _cmd_move_workload(args: argparse.Namespace) -> int:
    """Move the named agents' and workflows' history to another tenant."""
    from robothor.cli import cli_actor
    from robothor.tenancy import move_workload as mw

    try:
        report = mw.move_workload(
            from_tenant=args.from_tenant,
            to_tenant=args.to,
            agents=list(args.agent or []),
            workflows=list(args.workflow or []),
            actor=cli_actor(),
            dry_run=args.dry_run,
        )
    except mw.WorkloadMoveError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0
    if not any(report.counts.values()) and not report.links_cleared:
        print(
            f"Nothing to move: '{report.from_tenant}' holds no rows of this workload "
            f"(agents: {', '.join(report.agents) or '-'}; "
            f"workflows: {', '.join(report.workflows) or '-'}). Nothing was written."
        )
        return 0
    verb = "Would move" if report.dry_run else "Moved"
    print(f"{verb} workload from '{report.from_tenant}' to '{report.to_tenant}'")
    print(f"  Agents:    {', '.join(report.agents) or '-'}")
    print(f"  Workflows: {', '.join(report.workflows) or '-'}")
    print("  Rows re-tenanted:")
    for table, n in report.counts.items():
        print(f"    {table:<28} {n}")
    if report.followed:
        print("  Rows that follow their parent (no tenant column):")
        for table, n in report.followed.items():
            print(f"    {table:<28} {n}")
    if report.links_cleared:
        print("  Links cleared (they named a row that stays in another tenant):")
        for link, n in report.links_cleared.items():
            print(f"    {link:<28} {n}")
    if report.audit_id is not None:
        print(f"  Audit row: {report.audit_id}")
    return 0


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in str(raw).split(",") if item.strip()]


def _load_json_schema_arg(raw: str | None, flag_name: str) -> dict[str, object] | None:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.startswith("@"):
        from pathlib import Path

        path = Path(text[1:])
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            from robothor.a2a.grants import HandoffGrantError

            raise HandoffGrantError(f"could not read {flag_name} file {path}: {exc}") from None
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        from robothor.a2a.grants import HandoffGrantError

        raise HandoffGrantError(f"{flag_name} must be valid JSON: {exc}") from None
    if not isinstance(parsed, dict):
        from robothor.a2a.grants import HandoffGrantError

        raise HandoffGrantError(f"{flag_name} must be a JSON Schema object")
    return parsed


def _cmd_grant_handoff(args: argparse.Namespace) -> int:
    """Create or update a cross-tenant A2A handoff grant."""
    from robothor.a2a import grants
    from robothor.cli import cli_actor

    try:
        input_schema = _load_json_schema_arg(getattr(args, "input_schema", None), "--input-schema")
        reply_schema = _load_json_schema_arg(getattr(args, "reply_schema", None), "--reply-schema")
        grant = grants.upsert_handoff_grant(
            from_tenant_id=args.source_tenant,
            to_tenant_id=args.target_tenant,
            direction=args.direction,
            allowed_caller_agents=_split_csv(args.allowed_caller_agents),
            allowed_target_agents=_split_csv(args.allowed_target_agents),
            allowed_skills=_split_csv(getattr(args, "allowed_skills", "")),
            data_classification=getattr(args, "data_classification", "non_phi"),
            input_schema=input_schema,
            reply_schema=reply_schema,
            allow_input_required=bool(getattr(args, "allow_input_required", False)),
            required_attestations=_split_csv(getattr(args, "required_attestations", "")),
            allow_unattended=bool(getattr(args, "allow_unattended", False)),
            max_rpm=int(getattr(args, "max_rpm", 30)),
            created_by=cli_actor(),
        )
    except grants.HandoffGrantError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(grant.to_dict(), indent=2))
        return 0
    print(
        f"Granted {grant.direction} A2A handoff: '{grant.from_tenant_id}' -> '{grant.to_tenant_id}'"
    )
    print(f"  Grant ID:       {grant.id}")
    print(f"  Caller agents:  {', '.join(grant.allowed_caller_agents)}")
    print(f"  Target agents:  {', '.join(grant.allowed_target_agents)}")
    skills_label = (
        ", ".join(grant.allowed_skills)
        if grant.allowed_skills
        else (
            "(none: calls naming a skill are refused)"
            if grant.data_classification == "non_phi"
            else "(any)"
        )
    )
    print(f"  Skills:         {skills_label}")
    print(f"  Classification: {grant.data_classification}")
    print(f"  Unattended:     {'yes' if grant.allow_unattended else 'no'}")
    print(f"  Max RPM:        {grant.max_rpm}")
    return 0


def _cmd_list_handoffs(args: argparse.Namespace) -> int:
    """List cross-tenant A2A handoff grants."""
    from robothor.a2a import grants

    rows = grants.list_handoff_grants(
        from_tenant_id=getattr(args, "source_tenant", None),
        to_tenant_id=getattr(args, "target_tenant", None),
        direction=getattr(args, "direction", None),
        active_only=not bool(getattr(args, "include_revoked", False)),
    )
    if getattr(args, "json", False):
        print(json.dumps([g.to_dict() for g in rows], indent=2))
        return 0
    if not rows:
        print("No handoff grants found.")
        return 0

    print(
        f"{'FROM':<18} {'TO':<18} {'DIRECTION':<16} {'CLASS':<10} "
        f"{'UNATT':<6} {'RPM':<5} {'CALLERS -> TARGETS'}"
    )
    print("-" * 96)
    for g in rows:
        unatt = "yes" if g.allow_unattended else "no"
        callers = ",".join(g.allowed_caller_agents)
        targets = ",".join(g.allowed_target_agents)
        print(
            f"{g.from_tenant_id:<18} {g.to_tenant_id:<18} {g.direction:<16} "
            f"{g.data_classification:<10} {unatt:<6} {g.max_rpm:<5} {callers} -> {targets}"
        )
    return 0


def _cmd_revoke_handoff(args: argparse.Namespace) -> int:
    """Revoke an active cross-tenant A2A handoff grant."""
    from robothor.a2a import grants
    from robothor.cli import cli_actor

    try:
        revoked = grants.revoke_handoff_grant(
            from_tenant_id=args.source_tenant,
            to_tenant_id=args.target_tenant,
            direction=args.direction,
            actor=cli_actor(),
        )
    except grants.HandoffGrantError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "revoked": revoked,
                    "from_tenant_id": args.source_tenant,
                    "to_tenant_id": args.target_tenant,
                    "direction": args.direction,
                },
                indent=2,
            )
        )
        return 0 if revoked else 1

    if not revoked:
        print(
            f"Error: No active {args.direction} handoff grant found from "
            f"'{args.source_tenant}' to '{args.target_tenant}'.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Revoked {args.direction} A2A handoff grant: "
        f"'{args.source_tenant}' -> '{args.target_tenant}'."
    )
    return 0
