"""``genus connector``: the apps people may connect their own account to."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse


def cmd_connector(args: argparse.Namespace) -> int:
    from robothor.connections import catalog
    from robothor.constants import DEFAULT_TENANT

    command = getattr(args, "connector_command", None)
    tenant = getattr(args, "tenant", None) or DEFAULT_TENANT
    if command == "list":
        confidential = catalog.confidential(tenant)
        for connector in catalog.offered(tenant):
            kind = "client secret set" if connector.id in confidential else "no client secret"
            roles = ", ".join(connector.roles or ["everyone"])
            print(
                f"{connector.id}  {connector.name}  {connector.mcp_url}  {kind}  "
                f"roles: {roles}  blocked tools: {len(connector.blocked_tools)}"
            )
        return 0
    if command == "remove":
        if not catalog.remove(tenant, args.id):
            print(f"Error: '{args.id}' is not offered in tenant '{tenant}'.", file=sys.stderr)
            return 1
        print(f"'{args.id}' is no longer offered. Nobody's connection to it can be used.")
        return 0
    if command == "set":
        return _set(tenant, args.file)
    if command == "secret":
        return _secret(tenant, args.id, from_env=args.from_env, clear=args.clear)
    print("Usage: genus connector {set|secret|list|remove}")
    return 1


def _set(tenant: str, file: str) -> int:
    import yaml
    from pydantic import ValidationError

    from robothor.connections import catalog

    try:
        connector = catalog.Connector.model_validate(yaml.safe_load(Path(file).read_text()))
    except OSError as exc:
        print(f"Error: cannot read {file}: {exc.strerror}", file=sys.stderr)
        return 1
    except yaml.YAMLError:
        print(f"Error: {file} is not valid YAML.", file=sys.stderr)
        return 1
    except ValidationError as exc:
        for problem in exc.errors(include_input=False, include_url=False):
            where = ".".join(str(part) for part in problem["loc"]) or "file"
            print(f"Error: {where}: {problem['msg']}", file=sys.stderr)
        return 1
    was_confidential = connector.id in catalog.confidential(tenant)
    catalog.put(tenant, connector)
    print(f"'{connector.id}' is offered in tenant '{tenant}'.")
    if was_confidential and connector.id not in catalog.confidential(tenant):
        print(
            "Its client secret was for another client or sign-in server and is gone. "
            f"Set it again with: genus connector secret {connector.id}"
        )
    return 0


def _secret(tenant: str, connector_id: str, *, from_env: str | None, clear: bool) -> int:
    """Set or clear an app's client secret. Never prints it."""
    import getpass
    import os

    from robothor.connections import catalog
    from robothor.connections.errors import ConnectionsError

    secret: str | None = None
    if not clear:
        if from_env:
            secret = os.environ.get(from_env, "")
        elif sys.stdin.isatty():
            secret = getpass.getpass("Client secret: ")
        else:
            secret = sys.stdin.read()
        secret = secret.rstrip("\r\n")
        if not secret or not secret.isprintable() or len(secret) > 4096:
            source = f"the environment variable {from_env}" if from_env else "the input"
            print(f"Error: {source} holds no secret on one line.", file=sys.stderr)
            return 1
    try:
        catalog.set_client_secret(tenant, connector_id, secret)
    except ConnectionsError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        return 1
    print(f"The client secret of '{connector_id}' is {'cleared' if clear else 'set'}.")
    return 0
