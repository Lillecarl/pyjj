"""tag subcommand: tag_delete."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    _finish,
    _match_names,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def tag_delete(args: argparse.Namespace) -> int:
    """`jj tag delete NAMES...`: names are string patterns, glob by default."""
    with write_tx(args) as (settings, ws, repo, tx):
        matched, unmatched = _match_names(
            getattr(args, "names", []), (t.name for t in repo.tags()))
        if unmatched:
            print("Warning: No matching tags for names: " + ", ".join(unmatched),
                  file=sys.stderr)
        if not matched:
            print("No tags to delete.", file=sys.stderr)
            return 0
        for name in matched:
            tx.delete_tag(name)
        print(f"Deleted {len(matched)} tags.", file=sys.stderr)
        _finish(tx, f"delete tag {', '.join(matched)}", settings, ws, repo)
        return 0
