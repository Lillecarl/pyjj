"""pyjj-cli rewrite command: duplicate."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import (
    _commit_location,
    _finish,
    _resolve_all,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def duplicate(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        revsets = (list(args.revisions_pos)
                   + list(getattr(args, "revisions_opt", None) or [])) or ["@"]
        targets = _resolve_all(repo, settings, revsets)
        location = _commit_location(tx, repo, settings, args,
                                    "duplicated commits")
        copies = tx.duplicate(targets)
        if location is not None:
            # `tx.duplicate` always lands the copies beside their
            # originals; a placement flag then moves them where jj would
            # have put them in the first place.
            parents, children = location
            tx.move_commits(target_commit_ids=[c.id for c in copies], target_root_ids=[],
                            new_parent_ids=parents, new_child_ids=children)
        _finish(tx, "duplicate commit", settings, ws, repo, trial=args)
        return 0
