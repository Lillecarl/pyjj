"""git subcommand: git_import."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _finish,
    Status,
    command,
    report_fetched,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_import(args: argparse.Namespace) -> int:
    """`jj git import` — update repo with changes from the underlying Git repo."""
    with write_tx(args) as (settings, ws, repo, tx):
        if not args.ignore_working_copy and ws.is_colocated():
            # Loading it imported already.
            print("No import needed in colocated workspaces.", file=sys.stderr)
            return 0
        report_fetched(Status(tx, settings), tx.git_import_refs())
        _finish(tx, "import git refs", settings, ws, repo, fast_forward_only=False)
        return 0
