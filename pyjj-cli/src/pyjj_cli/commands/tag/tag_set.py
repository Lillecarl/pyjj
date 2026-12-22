"""tag subcommand: tag_set."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    Status,
    _is_empty,
    _finish,
    _resolve_one,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def tag_set(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        target = _resolve_one(repo, settings, args.revision)
        # jj refuses to move a tag that already exists unless asked --
        # a tag is meant to stay put, unlike a bookmark.
        created = moved = 0
        for name in args.names:
            existing = repo.get_tag(name)
            if existing is None:
                created += 1
            elif not args.allow_move:
                raise CommandError(
                    f"Refusing to move tag: {pyjj.ref_names.symbol(name)}",
                    hints=["Use --allow-move to update existing tags."])
            elif list(existing.target_ids) != [target.id]:
                moved += 1
        if _is_empty(repo, target) and not target.description:
            print("Warning: Target revision is empty.", file=sys.stderr)
        for name in args.names:
            tx.set_tag(name, target.id)

        def report(_rebased: int) -> None:
            status = Status(tx, settings)
            if created:
                status.commit(f"Created {created} tags pointing to ", target)
            if moved:
                status.commit(f"Moved {moved} tags to ", target)

        _finish(tx, f"set tag {pyjj.ref_names.symbols(args.names)} to commit {target.id.hex()}",
                settings, ws, repo, report=report)
        return 0
