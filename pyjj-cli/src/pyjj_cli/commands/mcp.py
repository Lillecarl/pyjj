"""mcp: pyjj's commands as MCP tools, through argparse2mcp."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import argparse

    from argparse2mcp import Config

# The everyday commands. All 150-odd tools cost a client about 160 KB of
# schema on every request, and most of them are debug or setup commands.
DEFAULT: Final = (
    "status", "log", "show", "diff", "evolog", "interdiff", "root",
    "file list", "file show", "file annotate", "file search",
    "describe", "new", "edit", "commit", "squash", "split", "absorb",
    "rebase", "abandon", "duplicate", "restore", "revert", "parallelize",
    "next", "prev", "resolve",
    "hunk *",
    "bookmark *", "tag list", "tag set",
    "git fetch", "git push", "git remote list",
    "op log", "op show", "op restore", "undo", "redo",
    "workspace list", "workspace add",
    "config get",
)
# Never a tool: a server inside a server, a TUI, or another interpreter.
ALWAYS_EXCLUDED: Final = ("mcp", "arrange", "python", "help")
# An editor cannot open under a tool call; this fails at once instead.
NO_EDITOR: Final = ('--config=ui.editor="false"',)


def config(args: argparse.Namespace) -> Config:
    from argparse2mcp import Config
    from argparse2mcp.server import NO_EDITOR as ENV_NO_EDITOR

    include: tuple[str, ...] = ()
    if not args.all_commands:
        include = tuple(args.include) or DEFAULT
    return Config(
        command=(sys.executable, "-m", "pyjj_cli"),
        prefix_args=NO_EDITOR,
        include=include,
        exclude=(*ALWAYS_EXCLUDED, *args.exclude),
        raw=args.raw,
        timeout=args.timeout,
        env={**ENV_NO_EDITOR, "JJ_EDITOR": "false"},
    )


def mcp(args: argparse.Namespace) -> int:
    try:
        import anyio
        from argparse2mcp import create
        from argparse2mcp.server import serve_stdio
    except ImportError as e:
        print(f"Error: `pyjj mcp` needs argparse2mcp ({e})", file=sys.stderr)
        return 1
    from pyjj_cli.__main__ import build_parser

    anyio.run(serve_stdio, create(build_parser([]), config(args)))
    return 0
