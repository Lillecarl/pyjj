"""rewrite command: simplify-parents — drop redundant parent edges."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj

from ..common import Status, _check_rewritable, _finish, _resolve_all, write_tx

if TYPE_CHECKING:
    import argparse


def simplify_parents(args: argparse.Namespace) -> int:
    """`jj simplify-parents`: remove parents reachable through another parent.

    Where a revision has both B and C as parents and C is already an
    ancestor of B, the edge to C says nothing the edge to B does not.
    Dropping it changes no revision's content, only the shape of the
    graph. The rules live in `pyjj.simplify`.
    """
    with write_tx(args) as (settings, ws, repo, tx):
        sources = list(getattr(args, "sources", None) or [])
        revisions = list(getattr(args, "revisions", None) or [])
        revisions += [f"descendants({source})" for source in sources]
        if not revisions:
            revisions = [settings.get_string("revsets.simplify-parents")
                         or "reachable(@, mutable())"]
        targets = _resolve_all(repo, settings, revisions)
        # jj checks the whole target set, not only the commits that turn
        # out to have a redundant edge.
        _check_rewritable(tx, settings, targets)
        kept = pyjj.simplify.plan(targets, lambda e: repo.revset(settings, e))
        walk = (repo.revset(settings, f"descendants({' | '.join(c.id.hex() for c in targets)})")
                if targets else [])
        outcome = pyjj.simplify.reparent(tx, settings, repo, walk, kept)

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            if outcome.simplified:
                status.line(f"Removed {outcome.edges} edges from {outcome.simplified} out of "
                            f"{len(targets)} commits.")
            status.rebased(len(outcome.written) - outcome.simplified + rebased)

        _finish(tx, pyjj.simplify.description(len(targets)), settings, ws, repo, trial=args,
                report=report)
        return 0
