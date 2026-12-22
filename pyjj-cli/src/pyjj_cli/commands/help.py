"""`help`: the page of the command line, of one command, or of a topic."""

from __future__ import annotations

import argparse
import sys
from importlib.resources import files
from typing import Final

from .common import CommandError

#: jj's documentation topics, in jj's order: `KEYWORDS` in
#: `cli/src/commands/help.rs`. `data/help/<name>.md` is the page, a copy
#: of jj's `docs/<name>.md`; a parity test compares each with what the
#: pinned jj prints.
KEYWORDS: Final[dict[str, str]] = {
    "bookmarks": "Named pointers to revisions (similar to Git's branches)",
    "config": "How and where to set configuration options",
    "filesets": "A functional language for selecting a set of files",
    "glossary": "Definitions of various terms",
    "revsets": "A functional language for selecting a set of revision",
    "templates": "A functional language to customize command output",
    "tutorial": "Show a tutorial to get started with jj",
}


def help_command(args: argparse.Namespace) -> int:
    if args.keyword is not None:
        sys.stdout.buffer.write(
            files("pyjj_cli").joinpath("data", "help", f"{args.keyword}.md").read_bytes())
        return 0
    from pyjj_cli.__main__ import build_parser
    from pyjj_cli.cli.command_line import add_globals

    parser = build_parser()
    for name in args.topic:
        found = _subparser(parser, name)
        if found is None:
            raise CommandError(f"Unknown command `{name}`", exit_code=2)
        parser = found
    add_globals(parser)
    parser.print_help()
    return 0


def _subparser(parser: argparse.ArgumentParser, name: str) -> argparse.ArgumentParser | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction) and name in action.choices:
            return action.choices[name]
    return None
