"""pyjj-cli rewrite command: abandon."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from pyjj.ref_names import symbol

from ..common import (
    PRESERVED,
    PROG,
    Status,
    _check_rewritable,
    _finish,
    _resolve_all,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def abandon(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        revsets = (list(args.revisions_pos or [])
                   + list(getattr(args, "revision_flags", None) or [])) or ["@"]
        targets = _resolve_all(repo, settings, revsets)
        visible = [commit for commit in targets if not commit.is_hidden(repo)]
        base = Status(repo, settings)
        if len(visible) < len(targets):
            base.line(f"Skipping {len(targets) - len(visible)} revisions that are already hidden.")
        if not visible:
            base.line("No revisions to abandon.")
            return 0
        # jj deletes bookmarks pointing at the abandoned commits by
        # default; --retain-bookmarks moves them to the parent instead.
        delete_bookmarks = not args.retain_bookmarks
        _check_rewritable(tx, settings, visible)
        preserved = 0
        if args.restore_descendants:
            # The descendants must keep their trees verbatim, so they are
            # reparented rather than rebased -- one call that abandons and
            # moves together, because the choice lives per commit.
            preserved = tx.abandon_restoring_descendants(
                [c.id for c in visible], delete_abandoned_bookmarks=delete_bookmarks)
        else:
            for commit in visible:
                tx.abandon_commit(commit)
        deleted: list[str] = []

        def report(rebased: int) -> None:
            kept = {bookmark.name for bookmark in tx.bookmarks()}
            deleted.extend(bookmark.name for bookmark in repo.bookmarks()
                           if bookmark.name not in kept)
            base.line(f"Abandoned {len(visible)} commits:")
            base.commits(visible)
            if deleted:
                base.line(f"Deleted bookmarks: {', '.join(map(symbol, deleted))}")
            base.rebased(preserved + rebased, (PRESERVED if args.restore_descendants else "")
                         + " onto parents of abandoned commits")

        first = visible[0].id.hex()
        _finish(tx, f"abandon commit {first}" if len(visible) == 1
                else f"abandon commit {first} and {len(visible) - 1} more",
                settings, ws, repo, delete_abandoned_bookmarks=delete_bookmarks,
                trial=args, report=report)
        if any(remote.tracked and remote.remote != "git" and remote.name in deleted
               for remote in repo.remote_bookmarks()):
            print("Hint: Deleted bookmarks can be pushed by name or all at once with "
                  f"`{PROG} git push --deleted`.", file=sys.stderr)
        return 0
