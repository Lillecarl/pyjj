"""resolve subcommand: diffedit."""

from __future__ import annotations

import sys
from functools import partial
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _check_rewritable,
    _cli_fileset,
    _commit_summary,
    _finish,
    _parent_commits,
    _resolve_one,
    _rev,
    _warn_unmatched_paths,
    commit_tree,
    run_diff_editor,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


def diffedit(args: argparse.Namespace) -> int:
    """`jj diffedit`: edit a revision's own changes, or the diff between
    two revisions. Either way the edit lands on the destination side."""
    with write_tx(args) as (settings, ws, repo, tx):
        summary = partial(_commit_summary, repo, settings)
        if args.from_ or args.into:
            target = _resolve_one(repo, settings, _rev(args, "into"))
            bases = [_resolve_one(repo, settings, _rev(args, "from_"))]
            shown = ("The diff initially shows the commit's changes relative to:\n"
                     + summary(bases[0]))
        else:
            # `-r` edits the revision's own changes, which are its diff
            # against the merge of its parents.
            target = _resolve_one(repo, settings, _rev(args, "revision"))
            bases = _parent_commits(repo, target)
            shown = "The diff initially shows the commit's changes."
        _check_rewritable(tx, settings, [target])
        paths = _cli_fileset(settings, ws, args.paths_pos)
        tree = commit_tree(repo, target)
        edited = run_diff_editor(
            args, settings, ws, pyjj.raw.MergedTree(repo, bases), tree, paths, f"""\
You are editing changes in: {summary(target)}

{shown}

Adjust the right side until it shows the contents you want. If you
don't make any changes, then the operation will be aborted.""")
        if paths:
            _warn_unmatched_paths(ws, paths, [*bases, target])
        if edited == tree:
            print("Nothing changed.", file=sys.stderr)
            return 0
        written = tx.rewrite_commit(settings, target).set_tree(edited).write(repo)
        if target.id.hex() == repo.view().get(ws.workspace_name):
            tx.set_wc_commit(ws.workspace_name, written.id)
        _finish(tx, f"edit commit {target.id.hex()}", settings, ws, repo,
                restore_descendants=args.restore_descendants, trial=args)
    return 0
