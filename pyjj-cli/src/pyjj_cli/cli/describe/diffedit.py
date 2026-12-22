from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

from ..flags import Flag, add_flags, add_from_flag, add_to_flag

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("diffedit",
                       help="Edit the diff between two revisions in a diff editor")
    mcp_tags.hide(p)
    # `-r` edits a revision against the merge of its parents; `--from`
    # and `--to` edit the diff between two revisions. Naming one of the
    # latter defaults the other to `@`, and naming none of the three is
    # `-r @`.
    p.add_argument("-r", "--revision", dest="revision", default=None,
                   metavar="REVSET", help="The revision to touch up (default: @)")
    add_from_flag(p, help="Show changes from this revision")
    add_to_flag(p, dest="into", help="Edit changes in this revision")
    p.add_argument("--restore-descendants", dest="restore_descendants",
                   action="store_true", default=False,
                   help="Preserve the content (not the diff) when rebasing "
                        "descendants")
    add_flags(p, [Flag.TOOL, Flag.TRIAL])
    p.add_argument("paths_pos", nargs="*", metavar="FILESETS",
                   help="Edit only these paths")
    p.set_defaults(_handler="pyjj_cli.commands.resolve.diffedit:diffedit")
