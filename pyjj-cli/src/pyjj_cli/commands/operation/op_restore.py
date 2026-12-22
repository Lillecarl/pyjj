"""operation subcommand: op_restore."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import Status, _finish, _restore_what, write_tx

if TYPE_CHECKING:
    import argparse

def op_restore(args: argparse.Namespace) -> int:
    """`jj op restore <OPERATION>`: make the view match a past operation."""
    with write_tx(args) as (settings, ws, repo, tx):
        target = repo.resolve_operation(args.operation)
        tx.restore_operation(target, _restore_what(args))
        _finish(tx, f"restore to operation {target.id}", settings, ws, repo, rebase=False,
                report=lambda _rebased: Status(repo, settings).operation(
                    "Restored to operation: ", target))
        return 0
