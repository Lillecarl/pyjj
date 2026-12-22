"""workspace subcommand: workspace_rename."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import check_working_copy_writable, read_repo

if TYPE_CHECKING:
    import argparse

def workspace_rename(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, repo):
        check_working_copy_writable(args)
        new_name = getattr(args, "new_name", "")
        renamed = ws.rename_workspace(settings, new_name)
        if (found := report.current()) is not None:
            if renamed.operation.id == repo.operation.id:
                found.nothing_changed()
            else:
                found.wrote(repo, renamed, settings)
        return 0
