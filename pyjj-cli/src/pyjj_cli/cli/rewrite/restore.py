from __future__ import annotations

from typing import TYPE_CHECKING

from ..flags import Flag, add_flags, add_from_flag, add_into_flag

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("restore", help="Restore paths from another revision")
    # Neither side has a default here. jj reads them together: naming
    # one defaults the other to `@`, and naming neither restores `@`
    # from the merge of its own parents.
    add_from_flag(p, help="Revision to restore from (source)")
    add_into_flag(p, help="Revision to restore into (destination)")
    p.add_argument("-c", "--changes-in", dest="changes_in", default=None,
                   metavar="REVSET",
                   help="Undo the changes in a revision, as compared to the "
                        "merge of its parents, by rewriting that revision "
                        "in place (for a new undo commit instead, use "
                        "revert)")
    p.add_argument("--restore-descendants", dest="restore_descendants",
                   action="store_true", default=False,
                   help="Preserve the content (not the diff) when rebasing "
                        "descendants")
    add_flags(p, [Flag.INTERACTIVE, Flag.TRIAL])
    p.add_argument("paths_pos", nargs="*", metavar="FILESETS",
                   help="Paths to restore (default: all)")
    p.set_defaults(_handler="pyjj_cli.commands.rewrite.restore:restore")
