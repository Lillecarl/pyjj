from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse


def register(git_sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = git_sub.add_parser(
        "mirror", help="Make the mirrors of a remote hold what it holds",
        description="Make the mirrors of a remote hold its branches and tags. `git push` does "
                    "this by itself for a remote with mirrors; run it to fill a new mirror, or "
                    "to bring over what others pushed. Config: pyjj.mirrors.REMOTE = URL, or a "
                    "list of them.")
    p.add_argument("--remote", dest="remotes", action="append", default=None, metavar="REMOTE",
                   help="Remote whose mirrors to update (repeatable, a pattern; default: every "
                        "remote that has one)")
    p.add_argument("--force", action="store_true",
                   help="Also overwrite branches and tags that moved on the mirror on their own")
    p.add_argument("--dry-run", action="store_true", help="Show what would move, and push nothing")
    p.set_defaults(_handler="pyjj_cli.commands.git.mirror:git_mirror")
