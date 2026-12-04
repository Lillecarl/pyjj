from __future__ import annotations

from typing import TYPE_CHECKING

from ..flags import (
    add_context_flag,
    add_diff_tool_flag,
    add_git_flag,
    add_name_only_flag,
    add_stat_flag,
    add_summary_flag,
    add_types_flag,
    add_whitespace_flags,
)

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("interdiff",
                       help="Show differences between the diffs of two revsets")
    p.add_argument("-f", "--from", dest="from_", action="append", default=None,
                   metavar="REVSET",
                   help="The first revision(s) to compare (default: @)")
    p.add_argument("-t", "--to", dest="to", action="append", default=None,
                   metavar="REVSET",
                   help="The second revision(s) to compare (default: @)")
    p.add_argument("paths", nargs="*", metavar="FILESETS",
                   help="Restrict the diff to these paths")
    # `interdiff` takes jj's diff-format flags, and prints the same
    # formats `diff` does.
    add_summary_flag(p)
    add_stat_flag(p)
    add_name_only_flag(p)
    add_types_flag(p)
    add_git_flag(p)
    add_whitespace_flags(p)
    add_context_flag(p)
    add_diff_tool_flag(p)
    p.set_defaults(_handler="pyjj_cli.commands.operation.interdiff:interdiff")
