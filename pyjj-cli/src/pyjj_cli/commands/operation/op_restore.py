"""operation subcommand: op_restore."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj

from ..common import Status, _finish, _restore_what, write_tx

if TYPE_CHECKING:
    import argparse

def op_restore(args: argparse.Namespace) -> int:
    """`jj op restore <OPERATION>`: make the view match a past operation."""
    with write_tx(args) as (settings, ws, repo, tx):
        target = repo.resolve_operation(args.operation)
        what = _restore_what(args)
        if (what is None or "repo" in what) and not args.allow_cross_workspace:
            try:
                pyjj.neighbours.check_restore(repo, target, ws.workspace_name)
            except pyjj.CrossWorkspaceError as e:
                e.hints = ["Use `jj op revert` to take back one operation and keep the rest, "
                           "or `--allow-cross-workspace` to restore it anyway"]
                raise
        tx.restore_operation(target, what)
        _finish(tx, f"restore to operation {target.id}", settings, ws, repo, rebase=False,
                report=lambda _rebased: Status(repo, settings).operation(
                    "Restored to operation: ", target))
        return 0
