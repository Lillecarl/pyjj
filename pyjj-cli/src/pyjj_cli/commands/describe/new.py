"""describe subcommand: new."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import (
    Status,
    _commit_location,
    _finish,
    _insert_between,
    _wc_commit,
    complete_newline,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

def new(args: argparse.Namespace) -> int:
    """`jj new [REVSETS]`: create an empty change.

    `-A`/`-B` insert the change into the graph rather than appending it:
    the commits that would have followed the insertion point are rebased
    onto the new change. `--no-edit` creates it without moving `@`.
    """
    with write_tx(args) as (settings, ws, repo, tx):
        # `-o` and `-r` name parents too, so the two lists are one list.
        parents_given = (list(args.parents_pos)
                         + list(getattr(args, "parents_opt", None) or []))
        parents, children = _commit_location(
            tx, repo, settings, args, "new commit", onto=parents_given,
        ) or ([_wc_commit(repo, ws).id], [])
        builder = tx.new_commit(settings, parents)
        if args.message:
            builder = builder.set_description(complete_newline(args.message))
        child = builder.write(repo)
        moved = 0
        if children:
            # The commits that followed the insertion point move onto the
            # new change, together with their own descendants.
            moved = _insert_between(tx, repo, parents, children, child.id)
        if not getattr(args, "no_edit", False):
            # `edit`, not `set_wc_commit`: jj abandons the commit the
            # working copy leaves behind when it is empty, undescribed
            # and nothing else points at it. Moving forward onto a
            # child never triggers that -- the child already made the
            # old commit a non-head -- so this only differs when `new`
            # names a revision somewhere else.
            tx.edit(ws.workspace_name, child)

        if len(parents) == 1 and not (args.insert_afters or args.insert_befores):
            tx.advance_bookmarks(settings, repo.get_commit(parents[0]).parent_ids, parents[0])

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            if args.no_edit:
                status.commit("Created new commit ", child)
            status.rebased(moved + rebased)

        _finish(tx, "new empty commit", settings, ws, repo, trial=args, report=report)
        return 0


