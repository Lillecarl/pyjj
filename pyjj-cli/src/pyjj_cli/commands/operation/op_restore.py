"""operation subcommand: op_restore."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import (
    Status,
    _restore_view_command,
    _restore_what,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def op_restore(args: argparse.Namespace) -> int:
    """`jj op restore <OPERATION>`: make the view match a past operation."""
    with write_tx(args) as (settings, ws, repo, tx):
        target = repo.resolve_operation(args.operation)
        tx.restore_operation(target, _restore_what(args))
        Status(repo, settings).operation("Restored to operation: ", target)
        _restore_view_command(
            tx, f"restore to operation {target.id}", settings, ws, repo
        )
        return 0
