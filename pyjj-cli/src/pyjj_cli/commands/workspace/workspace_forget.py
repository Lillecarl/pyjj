"""workspace subcommand: workspace_forget."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import workspaces
from pyjj.ref_names import symbol

from ..common import (
    _finish,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_forget(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        view = repo.view()
        names = getattr(args, "names", None) or [ws.workspace_name]
        known = [name for name in names if name in view]
        for name in names:
            if name not in view:
                print(f"Warning: No such workspace: {symbol(name)}", file=sys.stderr)
        if not known:
            print("Nothing changed.", file=sys.stderr)
            return 0
        # The recorded path intentionally outlives the forget (undoing
        # it restores the workspace, which needs the directory), so
        # the entry is kept -- unlike `remove`, which drops it.
        for name in known:
            tx.remove_workspace(name)
        _finish(tx, f"forget workspace{'s' if len(known) > 1 else ''} "
                    f"{', '.join(map(symbol, known))}", settings, ws, repo)
        for name in known:
            _unlink_worktree(settings, ws, name)
        return 0


def report_unlinked(unlinked: list[workspaces.Unlinked]) -> None:
    """jj's words for each Git worktree a forget dropped or kept."""
    for u in unlinked:
        if u.error is not None:
            print(f"Warning: Failed to remove Git worktree for \"{u.path}\".",
                  file=sys.stderr)
            print(f"Error: {u.error}", file=sys.stderr)
        elif u.removed:
            print(f"Removed Git worktree for \"{u.path}\".", file=sys.stderr)


def _unlink_worktree(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, name: str) -> None:
    unlinked = workspaces.unlink_worktree(ws, settings, name)
    report_unlinked([] if unlinked is None else [unlinked])
