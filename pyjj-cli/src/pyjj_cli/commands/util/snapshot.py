"""util subcommand: snapshot — take a snapshot if the working copy moved.

Mirrors `cli/src/commands/util/snapshot.rs`. Every workspace command
already snapshots on load, so this only reports whether that snapshot
found anything.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import _load, last_snapshot

if TYPE_CHECKING:
    import argparse


def util_snapshot(args: argparse.Namespace) -> int:
    _load(args)
    stats = last_snapshot()
    print("Snapshot complete." if stats is not None and stats.changed else "No snapshot needed.",
          file=sys.stderr)
    return 0
