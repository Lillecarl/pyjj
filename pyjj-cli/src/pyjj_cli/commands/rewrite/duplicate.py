"""pyjj-cli rewrite command: duplicate."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    Status,
    _commit_location,
    _finish,
    _resolve_all,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    import pyjj

@command
def duplicate(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        revsets = (list(args.revisions_pos)
                   + list(getattr(args, "revisions_opt", None) or [])) or ["@"]
        targets = _resolve_all(repo, settings, revsets)
        if not targets:
            print("No revisions to duplicate.", file=sys.stderr)
            return 0
        if any(not commit.parent_ids for commit in targets):
            raise CommandError("Cannot duplicate the root commit")
        location = _commit_location(tx, repo, settings, args,
                                    "duplicated commits")
        if location is not None:
            _warn_of_relatives(repo, settings, targets, *location)
        copies = tx.duplicate(targets)
        rebased_onto = 0
        if location is not None:
            # `tx.duplicate` always lands the copies beside their
            # originals; a placement flag then moves them where jj would
            # have put them in the first place.
            parents, children = location
            stats = tx.move_commits(
                target_commit_ids=[c.id for c in copies], target_root_ids=[],
                new_parent_ids=parents, new_child_ids=children)
            rebased_onto = stats.num_rebased_descendants
            # A moved copy keeps its change id, and only that.
            copies = [repo.get_commit(tx.revset(settings, copy.change_id.reverse_hex())[0])
                      for copy in copies]

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            for original, copy in reversed(list(zip(targets, copies, strict=True))):
                status.commit(f"Duplicated {original.id.hex()[:12]} as ", copy)
            if rebased_onto + rebased:
                status.line(f"Rebased {rebased_onto + rebased} commits onto duplicated commits.")

        _finish(tx, f"duplicate {len(targets)} commit(s)", settings, ws, repo,
                trial=args, report=report)
        return 0


def _warn_of_relatives(
        repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
        targets: Sequence[pyjj.raw.Commit], parents: Sequence[pyjj.raw.CommitId],
        children: Sequence[pyjj.raw.CommitId]) -> None:
    """Warn when a copy lands above or below its own original."""
    def related(commit: pyjj.raw.Commit, expression: str) -> bool:
        return bool(repo.revset(settings, f"{commit.id.hex()} & ({expression})"))

    above = " | ".join(f"::{parent.hex()}" for parent in parents) or "none()"
    below = " | ".join(f"{child.hex()}::" for child in children) or "none()"
    for commit in targets:
        if related(commit, above):
            print(f"Warning: Duplicating commit {commit.id.hex()[:12]} as a "
                  "descendant of itself.", file=sys.stderr)
    for commit in targets:
        if related(commit, below):
            print(f"Warning: Duplicating commit {commit.id.hex()[:12]} as an "
                  "ancestor of itself.", file=sys.stderr)
