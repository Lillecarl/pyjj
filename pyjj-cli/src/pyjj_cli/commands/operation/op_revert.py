"""operation subcommand: op_revert."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import _finish, _resolve_operation, _restore_what, command, write_tx

if TYPE_CHECKING:
    import argparse


@command
def op_revert(args: argparse.Namespace) -> int:
    """`jj op revert [OPERATION]`: undo one operation, keep the rest.

    Not the same as `op restore`, which makes the view *be* a past view
    and discards everything after it. Reverting merges the named
    operation back out, so only its own changes disappear.
    """
    with write_tx(args) as (settings, ws, repo, tx):
        target = _resolve_operation(repo, getattr(args, "operation", None))
        description = tx.revert_operation(target, _restore_what(args))
        # Not `_restore_view_command`: merging an operation out records
        # rewrites, and `Transaction.commit` asserts they have been
        # rebased. Restoring a view records none, which is why that
        # helper can skip the step.
        _finish(tx, description, settings, ws, repo)
        return 0
