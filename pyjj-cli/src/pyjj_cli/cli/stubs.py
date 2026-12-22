from __future__ import annotations

import argparse
import sys

from pyjj_cli.cli import mcp_tags
from pyjj_cli.commands.help import KEYWORDS


def _stub(message: str):
    def _h(args: argparse.Namespace):
        print(f"Error: {message} is not yet supported", file=sys.stderr)
        return 2
    return _h


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_arrange = sub.add_parser("arrange", help="Interactively arrange the commit graph")
    p_arrange.add_argument("revisions", nargs="*", metavar="REVSETS",
                           help="The revisions to arrange (default: the "
                                "`revsets.arrange` setting)")
    p_arrange.add_argument("-r", "--revision", dest="revision_flags",
                           action="append", metavar="REVSETS",
                           help=argparse.SUPPRESS)
    p_arrange.set_defaults(_handler="pyjj_cli.commands.rewrite.arrange:arrange")
    mcp_tags.hide(p_arrange)
    p_gerrit = sub.add_parser("gerrit", help="Interact with Gerrit Code Review")
    p_gerrit.set_defaults(_handler="pyjj_cli.cli.stubs:_stub_gerrit")
    mcp_tags.hide(p_gerrit)
    p_help = sub.add_parser("help", help="Print this message or the help of the given subcommand(s)")
    p_help.add_argument("topic", nargs="*", metavar="COMMAND",
                        help="Command to describe")
    p_help.add_argument("-k", "--keyword", choices=list(KEYWORDS), metavar="KEYWORD",
                        help="Show help for a topic instead of a command: "
                             + "; ".join(f"{name} ({text})" for name, text in KEYWORDS.items()))
    p_help.set_defaults(_handler="pyjj_cli.commands.help:help_command")
    mcp_tags.hide(p_help)


def _stub_gerrit(args: argparse.Namespace):
    import sys
    print("Error: gerrit is not yet supported", file=sys.stderr)
    return 2
