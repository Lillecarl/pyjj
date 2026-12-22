#!/usr/bin/env python3
"""pyjj-cli — Python CLI for Jujutsu VCS, backed by the pyjj Rust bindings.

Command and argument shapes mirror the real `jj` CLI so that the parity
suite (pyjj/tests/parity) can run the same argv through both tools.

This module is deliberately thin: it only builds the argparse tree via
`pyjj_cli.cli.*` (each small, no heavy imports) and lazy-loads the
actual handler via `importlib` only after parsing, so `--help` and
`<TAB>` completion stay fast.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from typing import TYPE_CHECKING, Final

from pyjj_cli.cli.command_line import (
    RecursiveAliasError,
    add_globals,
    needs_expansion,
    scan,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyjj_cli.cli.command_line import CommandLine


def build_parser() -> argparse.ArgumentParser:
    """Every command, without the global options: `scan` reads those."""
    parser = argparse.ArgumentParser(
        prog="pyjj",
        description="Jujutsu VCS — Python CLI (pyjj bindings)",
    )
    # Not argparse's `version` action: its text is fixed when the parser
    # is built, and naming the bindings' version imports `pyjj`, which
    # every <TAB> would then pay for.
    parser.add_argument(
        "-V", "--version", dest="show_version", action="store_true",
        help="Print version",
    )
    sub = parser.add_subparsers(dest="command")

    # Each cli.* module registers its own top-level command(s) onto `sub`.
    # Imported here (not at top-level) so `import pyjj_cli.__main__` doesn't
    # pull them until `build_parser()` is actually called — and none of them
    # import `pyjj`/`pyjj.hunk`/`pydantic` themselves.
    from pyjj_cli.cli import (
        bisect,
        bookmark,
        config,
        conflicts,
        converge,
        debug,
        describe,
        file,
        git,
        graph,
        history,
        hunk,
        mcp,
        operation,
        python_cli,
        rewrite,
        run,
        skill,
        sparse,
        stubs,
        tag,
        templates,
        util,
        workflow,
        workspace,
    )

    git.add_parsers(sub)
    history.add_parsers(sub)
    file.add_parsers(sub)
    describe.add_parsers(sub)
    bookmark.add_parsers(sub)
    rewrite.add_parsers(sub)
    hunk.add_parsers(sub)
    graph.add_parsers(sub)
    python_cli.add_parsers(sub)
    sparse.add_parsers(sub)
    skill.add_parsers(sub)
    workspace.add_parsers(sub)
    tag.add_parsers(sub)
    config.add_parsers(sub)
    operation.add_parsers(sub)
    templates.add_parsers(sub)
    bisect.add_parsers(sub)
    util.add_parsers(sub)
    run.add_parsers(sub)
    converge.add_parsers(sub)
    debug.add_parsers(sub)
    stubs.add_parsers(sub)
    mcp.add_parsers(sub)
    workflow.add_parsers(sub)
    conflicts.declare(parser)
    return parser


#: The command `-V` stands for.
_VERSION: Final = "pyjj_cli.commands.crypto.version:version"


def _load_handler(dotted: str):
    mod_name, func_name = dotted.rsplit(":", 1)
    mod = importlib.import_module(mod_name)
    return getattr(mod, func_name)


def _enter(parser: argparse.ArgumentParser, argv: Sequence[str]) -> CommandLine:
    """`argv` taken apart, with the user's workflows declared when it runs
    one. Finding those means importing the user's files, so no other
    command line pays for it."""
    from pyjj_cli.cli import workflow

    line = scan(parser, argv)
    if line.path[:1] == [workflow.NAME] and workflow.declare(line):
        line = scan(parser, argv)
    return line


def _usage_error(parser: argparse.ArgumentParser, error: str) -> int:
    print(f"error: {error}\n\nFor more information, try '{parser.prog} --help'.",
          file=sys.stderr)
    return 2


#: jj's exit status when the reader of its output goes away.
_BROKEN_PIPE_EXIT_CODE = 3


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if os.environ.get("_ARGCOMPLETE"):
        # Completion runs the CLI itself on every <TAB>, and exits here.
        # argcomplete is dozens of modules, so only a completion loads it.
        from pyjj_cli.cli.completion import complete

        complete(parser, _enter)
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if needs_expansion(parser, argv):
            from pyjj_cli.commands import aliases

            argv = aliases.expand(parser, argv)
        line = _enter(parser, argv)
    except RecursiveAliasError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if line.error is not None:
        return _usage_error(parser, line.error)
    # For the help of the commands on this line; `scan` took the options.
    if "-h" in line.words or "--help" in line.words:
        for entered in line.parsers:
            add_globals(entered)
    args = parser.parse_args(line.words)
    args.repository = line.repository
    args.at_operation = line.found.get("at_operation")
    # Loading the repo at a past operation implies not touching the
    # working copy. `@` is not a past one.
    args.ignore_working_copy = bool(
        line.found.get("ignore_working_copy") or args.at_operation not in (None, "@")
    )
    # Leaf parsers set `_handler` (dotted "module:func").
    handler_ref = (_VERSION if args.show_version
                   else getattr(args, "_handler", None))
    if handler_ref is None:
        line.parsers[-1].print_help(sys.stderr)
        return 2

    # Imported here, not at module scope: it pulls in `pyjj`, which
    # `--help` does without.
    from pyjj_cli import report
    from pyjj_cli.commands import common
    as_json = line.found.get("format") == report.JSON
    if as_json and (refusal := report.refusal(args, line.path)) is not None:
        return _usage_error(parser, refusal)
    common.set_ignore_working_copy(args.ignore_working_copy)
    common.set_integrate_operation("no_integrate_operation" not in line.found)
    common.set_ignore_immutable("ignore_immutable" in line.found)
    common.set_allow_nonff("allow_nonff" in line.found)
    common.set_config_args(line.config_args)
    common.set_operation_args(argv)
    colour = line.found.get("color")
    common.set_color_choice(colour if isinstance(colour, str) else None)
    handler = _load_handler(handler_ref)
    try:
        if as_json:
            return report.run(args, line.path, lambda: common.run_command(handler, args))
        return common.run_command(handler, args)
    except BrokenPipeError:
        # jj's `BROKEN_PIPE_EXIT_CODE`: the reader left (`| head`), which
        # is a reason to stop, not an error. Point stdout at /dev/null so
        # the interpreter's own flush at exit cannot raise again.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return _BROKEN_PIPE_EXIT_CODE


if __name__ == "__main__":
    sys.exit(main())
