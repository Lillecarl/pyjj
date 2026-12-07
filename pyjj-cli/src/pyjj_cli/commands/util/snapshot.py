"""util subcommand: snapshot — take a snapshot if the working copy moved.

Mirrors `cli/src/commands/util/snapshot.rs`. Every workspace command
already snapshots on load, so this only reports whether that snapshot
found anything.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ...commands.common import (
    CommandError,
    _operation_args,
    _workspace_path,
    report_git_head,
    report_refused,
    settings_for,
)

if TYPE_CHECKING:
    import argparse


def util_snapshot(args: argparse.Namespace) -> int:
    try:
        # Not `UserSettings()`: the snapshot honours settings the repo
        # layer can carry, `snapshot.max-new-file-size` among them, and
        # without that layer a file the limit forbids went in silently.
        settings = settings_for(args)
        ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
        _repo, stats = ws.snapshot(settings, _operation_args())
    except (pyjj.JjError, pyjj.WorkspaceLoadError, pyjj.RepoLoadError,
            CommandError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1
    report_git_head(stats)
    report_refused(stats)
    print("Snapshot complete." if stats.changed else "No snapshot needed.")
    return 0
