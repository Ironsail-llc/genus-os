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
        for connector in catalog.offered(tenant):
            print(f"{connector.id}  {connector.name}  {connector.mcp_url}")
        return 0
    if command == "remove":
        if not catalog.remove(tenant, args.id):
            print(f"Error: '{args.id}' is not offered in tenant '{tenant}'.", file=sys.stderr)
            return 1
        print(f"'{args.id}' is no longer offered. Nobody's connection to it can be used.")
        return 0
    if command == "set":
        return _set(tenant, args.file)
    print("Usage: genus connector {set|list|remove}")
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
    catalog.put(tenant, connector)
    print(f"'{connector.id}' is offered in tenant '{tenant}'.")
    return 0
