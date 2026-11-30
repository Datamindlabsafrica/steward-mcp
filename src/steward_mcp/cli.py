"""Command-line entrypoint for steward-mcp.

Usage:
  steward-mcp                          # start stdio MCP server (default)
  steward-mcp serve [--state-dir DIR] [--project ID]
  steward-mcp init  [--state-dir DIR] [--project ID]
  steward-mcp status
  steward-mcp anchor
  steward-mcp verify
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .engine import StewardEngine
from .handoff import freeze_anchor
from .server import StewardMCPServer


def _default_state_dir() -> str:
    return os.environ.get("STEWARD_STATE_DIR") or ".steward"


def _default_project() -> str:
    return os.environ.get("STEWARD_PROJECT") or "default"


def _add_common_args(p: argparse.ArgumentParser, *, default_suppress: bool = False) -> None:
    p.add_argument(
        "--state-dir",
        default=argparse.SUPPRESS if default_suppress else _default_state_dir(),
        help="Directory holding project ledgers (default: $STEWARD_STATE_DIR or ./.steward).",
    )
    p.add_argument(
        "--project",
        default=argparse.SUPPRESS if default_suppress else _default_project(),
        help="Project ID (default: $STEWARD_PROJECT or 'default').",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="steward-mcp",
        description="Local-first, fail-closed state engine and MCP server for AI coding environments.",
    )
    parser.add_argument("--version", action="version", version=f"steward-mcp {__version__}")
    _add_common_args(parser, default_suppress=False)

    sub = parser.add_subparsers(dest="command")
    for name, help_text in [
        ("serve", "Run the stdio MCP server (default if no subcommand is given)."),
        ("init", "Initialize a project ledger and write initial ANCHOR.md."),
        ("status", "Print lightweight JSON status for the project."),
        ("anchor", "Regenerate ANCHOR.md from live ledger state."),
        ("verify", "Verify the audit hash chain and spent gate tokens."),
    ]:
        sp = sub.add_parser(name, help=help_text)
        _add_common_args(sp, default_suppress=True)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "serve"

    if cmd == "serve":
        server = StewardMCPServer(state_dir=Path(args.state_dir), default_project=args.project)
        return server.serve_stdio()

    engine = StewardEngine(state_dir=Path(args.state_dir), project_id=args.project)

    if cmd == "init":
        res = freeze_anchor(engine)
        print(json.dumps({"initialized": True, "project_id": engine.project_id, "state_dir": str(engine.project_dir), "anchor_path": res["anchor_path"]}, indent=2))
        return 0

    if cmd == "status":
        print(json.dumps(engine.status(), indent=2, ensure_ascii=False))
        return 0

    if cmd == "anchor":
        res = freeze_anchor(engine)
        print(f"Wrote {res['anchor_path']} ({res['bytes']} bytes)")
        return 0

    if cmd == "verify":
        res = engine.verify()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
