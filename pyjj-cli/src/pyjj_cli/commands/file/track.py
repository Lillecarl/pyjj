"""file subcommand: file_track."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ..common import (
    check_working_copy_writable,
    _operation_args,
    command,
    read_repo,
)

if TYPE_CHECKING:
    import argparse


@command
def file_track(args: argparse.Namespace) -> int:
    """`jj file track <filesets>`: start tracking paths the snapshot left
    out -- ones `snapshot.auto-track` does not name, and with
    `--include-ignored` ones `.gitignore` excludes."""
    with read_repo(args) as (settings, ws, _repo):
        check_working_copy_writable(args)
        ws.track_paths(settings, list(args.paths),
                       include_ignored=getattr(args, "include_ignored", False),
                       cwd=os.getcwd(), args=_operation_args())
    return 0
