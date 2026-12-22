"""workspace subcommand: workspace_rename."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import check_working_copy_writable, read_repo

if TYPE_CHECKING:
    import argparse

def workspace_rename(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, _repo):
        check_working_copy_writable(args)
        new_name = getattr(args, "new_name", "")
        ws.rename_workspace(settings, new_name)
        return 0
