"""file subcommand: file_untrack."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    check_working_copy_writable,
    CommandError,
    Status,
    _cli_fileset,
    _operation_args,
    _ui_path_formatter,
    _warn_unmatched_paths,
    _wc_commit,
    command,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

@command
def file_untrack(args: argparse.Namespace) -> int:
    """`jj file untrack <paths>`: stop tracking paths in the working copy.

    The files stay on disk. A path that is not ignored is added straight
    back by the snapshot that follows, and jj then writes nothing at all
    -- the binding does the whole thing in one operation so it can abort
    before either half lands.
    """
    paths = list(getattr(args, "paths", []) or [])
    if not paths:
        print("Error: Paths to untrack are required", file=sys.stderr)
        return 2
    with read_repo(args) as (settings, ws, repo):
        check_working_copy_writable(args)
        fileset = _cli_fileset(settings, ws, paths)
        wc = _wc_commit(repo, ws)
        new_repo, added_back, rebased = ws.untrack_paths(
            settings, wc.list_files(fileset), _operation_args())
        if added_back:
            first = _ui_path_formatter(ws)(added_back[0])
            others = len(added_back) - 1
            raise CommandError(
                f"'{first}' and {others} other files are not ignored." if others
                else f"'{first}' is not ignored.",
                hints=["Files that are not ignored will be added back by the next command.\n"
                       "Make sure they're ignored, then try again."])
        Status(new_repo, settings).rebased(rebased)
        _warn_unmatched_paths(ws, fileset, [wc])
    return 0
