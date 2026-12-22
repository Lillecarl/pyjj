from __future__ import annotations

from typing import TYPE_CHECKING

from ..flags import Flag, add_flags

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("commit",
                       help="Describe @ and create a new empty change on top")
    add_flags(p, [Flag.MESSAGE])
    p.add_argument("--editor", action="store_true",
                   help="Open an editor to edit the description")
    add_flags(p, [Flag.INTERACTIVE])
    p.add_argument("paths_pos", nargs="*", metavar="FILESETS",
                   help="Paths staying in the current commit")
    p.set_defaults(_handler="pyjj_cli.commands.rewrite.commit:commit")
