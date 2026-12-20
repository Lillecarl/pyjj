from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser(
        "mcp",
        help="Serve pyjj's commands as MCP tools over stdio",
        description="Serve pyjj's commands as MCP tools over stdio. Each "
        "call runs `pyjj` with an argv that pyjj's own parser has read back "
        "and matched against the tool arguments.",
    )
    p.add_argument(
        "--include", action="append", default=[], metavar="GLOB",
        help="Serve the commands whose path matches, such as 'git *' "
             "(repeatable; replaces the default set)")
    p.add_argument(
        "--exclude", action="append", default=[], metavar="GLOB",
        help="Leave out the commands whose path matches (repeatable)")
    p.add_argument(
        "--all", dest="all_commands", action="store_true",
        help="Serve every command (over 150 tools)")
    p.add_argument(
        "--raw", action="store_true",
        help="Also serve a `pyjj_raw` tool that takes argv unchecked, for "
             "global options such as --at-op")
    p.add_argument(
        "--timeout", type=float, default=300.0, metavar="SECONDS",
        help="Kill a call that runs longer (default: %(default)s)")
    p.set_defaults(_handler="pyjj_cli.commands.mcp:mcp")
