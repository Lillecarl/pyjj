"""workspace subcommand: workspace_forget."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import workspaces

from ..common import (
    command,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_forget(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, repo):
        view = repo.view()
        names = getattr(args, "names", [])
        known = [name for name in names if name in view]
        for name in names:
            if name not in view:
                print(f"Warning: No such workspace: {name}", file=sys.stderr)
        if not known:
            if names:
                print("Nothing changed.", file=sys.stderr)
            else:
                # No names at all: the binding refuses an empty batch.
                ws.forget_workspaces(settings, names)
            return 0
        # The recorded path intentionally outlives the forget (undoing
        # it restores the workspace, which needs the directory), so
        # the entry is kept -- unlike `remove`, which drops it.
        report_unlinked(workspaces.forget(ws, settings, known))
        return 0


def report_unlinked(unlinked: list[workspaces.Unlinked]) -> None:
    """jj's words for each Git worktree a forget dropped or kept."""
    for u in unlinked:
        if u.error is not None:
            print(f"Warning: Failed to remove Git worktree for \"{u.path}\".",
                  file=sys.stderr)
            print(f"Error: {u.error}", file=sys.stderr)
        elif u.removed:
            print(f"Removed Git worktree for \"{u.path}\".")


def _unlink_worktree(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, name: str) -> None:
    unlinked = workspaces.unlink_worktree(ws, settings, name)
    report_unlinked([] if unlinked is None else [unlinked])
