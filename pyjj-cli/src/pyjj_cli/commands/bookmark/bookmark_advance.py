"""bookmark subcommand: bookmark_advance."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _commit_summary,
    _finish,
    _resolve_one,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


@command
def bookmark_advance(args: argparse.Namespace) -> int:
    """`jj bookmark advance [NAMES] --to <rev>`: move bookmarks forward.

    Named bookmarks are jj's string patterns. Without names, the
    bookmarks on `revsets.bookmark-advance-from` move; without `--to`,
    they move to `revsets.bookmark-advance-to`. A move backwards or
    sideways is refused. The rules live in `pyjj.bookmark_moves`.
    """
    try:
        with write_tx(args) as (settings, ws, repo, tx):
            to = args.to or settings.get_string("revsets.bookmark-advance-to") or "@"
            target = _resolve_one(repo, settings, to)
            names = list(args.names or []) or None
            moving, unmatched = pyjj.bookmark_moves.advancing(
                repo.bookmarks(), lambda s, e: [c.id.hex() for c in repo.revset(s, e)],
                settings, target.id.hex(), names)
            if unmatched:
                print("Warning: No matching bookmarks for names: " + ", ".join(unmatched),
                      file=sys.stderr)
            if not moving:
                print("No bookmarks to update.", file=sys.stderr)
                return 0
            if target.is_discardable(repo):
                print("Warning: Target revision is empty.", file=sys.stderr)
            for name in moving:
                tx.set_bookmark(name, target.id)
            print(f"Advanced {len(moving)} bookmarks to "
                  f"{_commit_summary(repo, settings, target)}", file=sys.stderr)
            if len(moving) > 1 and names is None:
                print("Hint: Specify bookmark by name to update just one of the bookmarks.",
                      file=sys.stderr)
            _finish(tx, pyjj.bookmark_moves.advance_description(moving, target.id.hex()),
                    settings, ws, repo)
            return 0
    except (pyjj.JjError, pyjj.PyjjError, CommandError) as e:
        print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
