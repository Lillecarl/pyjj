"""workspace subcommand: workspace_update_stale."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj
from pyjj import workspaces

from ..common import (
    _operation_args,
    _workspace_path,
    command,
    report_recovery,
    settings_for,
)

if TYPE_CHECKING:
    import argparse


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_update_stale(args: argparse.Namespace) -> int:
    """`jj workspace update-stale`.

    Loads the workspace without the snapshot every other command takes
    first: that snapshot refuses a stale working copy, which is the very
    state this command exists to fix. The binding snapshots the stale
    files at the working copy's own operation, so uncommitted edits
    survive, then checks out the fresh working-copy commit.
    """
    settings = settings_for(args)
    ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    checked_out = workspaces.update_stale(ws, settings, _operation_args())
    report_recovery(checked_out)
    return 0
