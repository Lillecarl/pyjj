"""mcp: pyjj's commands as MCP tools, through argparse2mcp."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Final

from .common import CommandError

if TYPE_CHECKING:
    import argparse

    from argparse2mcp import Config

# An editor cannot open under a tool call; this fails at once instead.
NO_EDITOR: Final = ('--config=ui.editor="false"',)


def config(args: argparse.Namespace) -> Config:
    from argparse2mcp import Config
    from argparse2mcp.server import NO_EDITOR as ENV_NO_EDITOR

    # Commands an agent cannot use (editors, TUIs, setup and debug output)
    # carry a hide tag beside their parser (cli/mcp_tags.py).
    return Config(
        command=(sys.executable, "-m", "pyjj_cli"),
        prefix_args=NO_EDITOR,
        include=tuple(args.include),
        exclude=tuple(args.exclude),
        mode=args.mode,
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
        raise CommandError(f"`pyjj mcp` needs argparse2mcp ({e})") from e
    from pyjj_cli.__main__ import build_parser
    from pyjj_cli.cli.command_line import add_globals

    parser = build_parser()
    add_globals(parser, "repository")
    anyio.run(serve_stdio, create(parser, config(args)))
    return 0
