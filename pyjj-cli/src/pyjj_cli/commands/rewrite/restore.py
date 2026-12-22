"""pyjj-cli rewrite command: restore."""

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
    select_changes,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


def restore(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        # Naming either side defaults the other to `@`. Naming neither
        # restores `@` -- or `--changes-in`'s revision -- from the merge
        # of its own parents, which is what makes a bare `jj restore`
        # undo the working copy.
        if args.from_ or args.into:
            dst = _resolve_one(repo, settings, _rev(args, "into"))
            sources = [_resolve_one(repo, settings, _rev(args, "from_"))]
        else:
            dst = _resolve_one(repo, settings, args.changes_in or "@")
            sources = _parent_commits(repo, dst)
        _check_rewritable(tx, settings, [dst])
        paths = _cli_fileset(settings, ws, args.paths_pos)
        current = commit_tree(repo, dst)
        summary = partial(_commit_summary, repo, settings)
        origins = ("\n" + " " * 32).join(map(summary, sources))
        # jj puts the destination on the left and the source on the
        # right, so the editor opens with everything already restored.
        restored = select_changes(args, settings, ws, current,
                                  pyjj.raw.MergedTree(repo, sources), paths, f"""\
You are restoring changes from: {origins}
to commit: {summary(dst)}

The diff initially shows all changes restored. Adjust the right side until it
shows the contents you want for the destination commit.
""")
        if paths:
            _warn_unmatched_paths(ws, paths, [dst, *sources])
        if restored == current:
            print("Nothing changed.", file=sys.stderr)
            return 0
        written = tx.rewrite_commit(settings, dst).set_tree(restored).write(repo)
        if dst.id.hex() == repo.view().get(ws.workspace_name):
            tx.set_wc_commit(ws.workspace_name, written.id)
        _finish(tx, f"restore into commit {dst.id.hex()}", settings, ws, repo,
                restore_descendants=args.restore_descendants, trial=args)
    return 0
