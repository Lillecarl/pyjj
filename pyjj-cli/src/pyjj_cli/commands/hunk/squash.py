"""hunk subcommand: hunk_squash."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj.hunk as hunk_mod

from ..common import CommandError, _check_rewritable, _finish, _resolve_one, write_tx
from .helpers import _hunk_spec, _print_notes

if TYPE_CHECKING:
    import argparse


def hunk_squash(args: argparse.Namespace) -> int:
    """`pyjj hunk squash [-r REV | --from REV --into REV] <spec>` — move
    selected changes into another revision, the parent by default."""
    with write_tx(args) as (settings, ws, repo, tx):
        spec, _ = _hunk_spec(args, "hunk squash", require_message=False)
        into = getattr(args, "into", None)
        from_rev = getattr(args, "from_rev", None)
        if args.revision is not None and (into is not None or from_rev is not None):
            raise CommandError("hunk squash: -r moves into the parent; use --from with --into instead", exit_code=2)
        target = _resolve_one(repo, settings, args.revision or from_rev or "@")
        if into is not None:
            dest = _resolve_one(repo, settings, into)
        elif len(target.parent_ids) == 1:
            dest = repo.get_commit(target.parent_ids[0])
        else:
            raise CommandError(f"hunk squash: this revision has {len(target.parent_ids)} "
                               "parents; name the destination with --into")
        if dest.id == target.id:
            raise CommandError("hunk squash: the source and the destination are the same revision")
        _check_rewritable(tx, settings, [target, dest])
        selection = hunk_mod.select_changes(repo, target, spec)
        _print_notes(selection)
        if not selection.overrides:
            print("No changes selected.", file=sys.stderr)
            return 1
        builder = tx.squash_selected(
            [(target, hunk_mod.selected_tree(tx, target, selection))], dest)
        if builder is None:
            print("No changes selected.", file=sys.stderr)
            return 1
        builder.write(repo)
        _finish(tx, f"squash commit {target.id.hex()}", settings, ws, repo, trial=args)
        return 0
