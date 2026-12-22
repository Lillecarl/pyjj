"""pyjj-cli rewrite command: revert."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    Status,
    _finish,
    _insert_between,
    _commit_location,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

    import pyjj

@command
def revert(args: argparse.Namespace) -> int:
    """`jj revert -r REV --onto REV` — apply reverse of revisions."""
    with write_tx(args) as (settings, ws, repo, tx):
        expressions = args.revisions or []
        if not expressions:
            raise CommandError("--revision is required", exit_code=2)
        # Children first, the order the reverts stack up in.
        targets = repo.revset(settings, " | ".join(f"({e})" for e in expressions))
        if not targets:
            print("No revisions to revert.", file=sys.stderr)
            return 0
        location = _commit_location(tx, repo, settings, args, "reverted commits")
        if location is None:
            raise CommandError("--onto, --insert-after or --insert-before is required",
                               exit_code=2)
        parents, children = location
        reverted: list[pyjj.raw.Commit] = []
        for commit in targets:
            first_line = commit.description.split("\n", 1)[0]
            onto = [reverted[-1].id] if reverted else parents
            reverted.append(
                tx.revert_commit(commit, onto)
                .set_description(f'Revert "{first_line}"\n\nThis reverts commit '
                                 f"{commit.id.hex()}.\n")
                .write(repo))
        # The reverts form a chain, so the children hang from its head.
        moved = _insert_between(tx, repo, parents, children, reverted[-1].id)

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            status.line(f"Reverted {len(reverted)} commits as follows:")
            status.commits(reverted)
            status.rebased(moved + rebased)

        first = targets[0].id.hex()
        _finish(tx, f"revert commit {first}" if len(targets) == 1
                else f"revert commit {first} and {len(targets) - 1} more",
                settings, ws, repo, trial=args, report=report)
        return 0
