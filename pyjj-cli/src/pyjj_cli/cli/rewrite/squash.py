from __future__ import annotations

from typing import TYPE_CHECKING

from ..flags import Flag, add_flags, add_onto_flag

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("squash", help="Move changes from a revision into another")
    p.add_argument("-r", "--revision", dest="revision", default=None,
                   metavar="REVSET",
                   help="Revision to squash into its parent (default: @)")
    p.add_argument("-f", "--from", dest="from_", action="append", default=None,
                   metavar="REVSETS", help="Revision(s) to squash from (default: @)")
    add_onto_flag(p, help="(Experimental) Parent(s) for the new commit")
    p.add_argument("-k", "--keep-emptied", dest="keep_emptied",
                   action="store_true", default=False,
                   help="Leave the source revision behind when it ends up empty")
    add_flags(p, [Flag.INTO, Flag.USE_DEST_MESSAGE, Flag.MESSAGE, Flag.EDITOR,
                  Flag.INTERACTIVE, Flag.INSERT_AFTER, Flag.INSERT_BEFORE,
                  Flag.FILESETS, Flag.TRIAL])
    p.set_defaults(_handler="pyjj_cli.commands.rewrite.squash:squash")
