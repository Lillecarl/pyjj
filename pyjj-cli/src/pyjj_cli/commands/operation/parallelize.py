"""command: parallelize — make a chain of revisions siblings."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import parallelize as _parallelize

from ..common import (
    _check_rewritable,
    _finish,
    _resolve_all,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


@command
def parallelize(args: argparse.Namespace) -> int:
    """`jj parallelize [REVSETS]`: turn a chain into siblings, by the
    rule in `pyjj.parallelize.plan`."""
    with write_tx(args) as (settings, ws, repo, tx):
        revisions = (list(getattr(args, "revisions", None) or [])
                     + list(getattr(args, "revisions_pos", None) or []))
        found = _resolve_all(repo, settings, revisions or ["@"])
        union = "|".join(c.id.hex() for c in found) or "none()"
        # One evaluation orders them children first, as jj reads them.
        targets = repo.revset(settings, union)
        followers = repo.revset(settings, f"children({union}) ~ ({union})")
        moves = _parallelize.plan(
            [(c.id.hex(), [p.hex() for p in c.parent_ids]) for c in targets],
            [(c.id.hex(), [p.hex() for p in c.parent_ids]) for c in followers])
        by_id = {c.id.hex(): c for c in [*targets, *followers]}
        _check_rewritable(tx, settings, [by_id[i] for i in moves.needs_rewrite])

        written: dict[str, pyjj.raw.Commit] = {}
        # Parents first, so each one's new id is known when it is needed.
        for commit in reversed(repo.revset(settings, "|".join(by_id) or "none()")):
            old = [p.hex() for p in commit.parent_ids]
            new = moves.parents.get(commit.id.hex(), tuple(old))
            if list(new) == old and not any(p in written for p in old):
                continue
            written[commit.id.hex()] = tx.rebase(commit, [
                written[p].id if p in written else pyjj.raw.CommitId(p) for p in new])
        if not written:
            print("Nothing changed.", file=sys.stderr)
            return 0
        _finish(tx, f"parallelize {len(targets)} commits", settings, ws, repo)
        return 0
