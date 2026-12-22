"""git subcommand: git_export."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _finish,
    _may_update_working_copy,
    command,
    refuse_no_integrate,
    report_git_export,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_export(args: argparse.Namespace) -> int:
    """`jj git export` — update the underlying Git repo with changes from the repo."""
    refuse_no_integrate()
    with write_tx(args) as (settings, ws, repo, tx):
        if _may_update_working_copy() and ws.is_colocated():
            # Loading it exported already.
            print("No export needed in colocated workspaces.", file=sys.stderr)
            return 0
        stats = tx.git_export_refs()
        _finish(tx, "export git refs", settings, ws, repo)
        report_git_export(stats)
        return 0
