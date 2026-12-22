"""file subcommand: file_untrack."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    check_working_copy_writable,
    CommandError,
    _cli_fileset,
    _warn_unmatched_paths,
    _wc_commit,
    print_error,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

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
    try:
        with read_repo(args) as (settings, ws, repo):
            check_working_copy_writable(args)
            fileset = _cli_fileset(settings, ws, paths)
            wc = _wc_commit(repo, ws)
            _warn_unmatched_paths(ws, fileset, [wc])
            _repo, added_back = ws.untrack_paths(settings, wc.list_files(fileset))
    except (pyjj.JjError, CommandError) as e:
        print_error(e)
        return 1
    if added_back:
        print(f"Error: '{added_back[0]}' is not ignored.", file=sys.stderr)
        print("Hint: Files that are not ignored will be added back by the "
              "next command.", file=sys.stderr)
        return 1
    return 0
