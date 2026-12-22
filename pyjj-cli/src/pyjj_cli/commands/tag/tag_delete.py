"""tag subcommand: tag_delete."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import _finish, _select_refs, says, write_tx

if TYPE_CHECKING:
    import argparse

def tag_delete(args: argparse.Namespace) -> int:
    """`jj tag delete NAMES...`: names are string patterns, glob by default."""
    with write_tx(args) as (settings, ws, repo, tx):
        matched = _select_refs(args.names, (t.name for t in repo.tags()), "tag")
        if not matched:
            print("No tags to delete.", file=sys.stderr)
            return 0
        for name in matched:
            tx.delete_tag(name)
        _finish(tx, f"delete tag {', '.join(matched)}", settings, ws, repo,
                report=says(f"Deleted {len(matched)} tags."))
        return 0
