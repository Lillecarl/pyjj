"""pyjj-cli rewrite command: commit."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    _cli_fileset,
    _commit_summary,
    _finish,
    _run_editor,
    _wc_commit,
    commit_tree,
    complete_newline,
    select_changes,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

    import pyjj

def commit(args: argparse.Namespace) -> int:
    """`jj commit`: describe @, then put the selected changes (or all of
    them) into it and create a new working-copy child on top."""
    with write_tx(args) as (settings, ws, repo, tx):
        paths = _cli_fileset(settings, ws, args.paths_pos)
        wc = _wc_commit(repo, ws)
        base = tx.parent_tree(wc)
        tree = commit_tree(repo, wc)
        kept_tree = select_changes(args, settings, ws, base, tree, paths, f"""\
You are splitting the working-copy commit: {_commit_summary(repo, settings, wc)}

The diff initially shows all changes. Adjust the right side until it shows the
contents you want for the first commit. The remainder will be included in the
new working-copy commit.
""")
        if args.paths_pos and kept_tree == base:
            print("Warning: The given paths do not match any file: "
                  + " ".join(args.paths_pos), file=sys.stderr)
        kept = (tx.rewrite_commit(settings, wc).set_tree(kept_tree)
                .set_description(_description(args, settings, wc)).write(repo))
        child = tx.new_commit(settings, [kept.id]).set_tree(tree).write(repo)
        tx.advance_bookmarks(settings, wc.parent_ids, kept.id)
        # Every workspace on the commit follows, not only this one.
        for name, at in repo.view().items():
            if at == wc.id.hex():
                tx.set_wc_commit(name, child.id)
        _finish(tx, f"commit {wc.id.hex()}", settings, ws, repo)
    return 0


def _description(args: argparse.Namespace, settings: pyjj.raw.UserSettings, wc: pyjj.raw.Commit) -> str:
    """`-m` alone means no editor. `--editor` opens one anyway, seeded
    with whatever `-m` gave, and no `-m` at all opens one seeded with
    the commit's own description."""
    if args.message is None:
        return _run_editor(settings, wc.description)
    text = complete_newline(args.message)
    if getattr(args, "editor", False):
        return _run_editor(settings, text)
    return text
