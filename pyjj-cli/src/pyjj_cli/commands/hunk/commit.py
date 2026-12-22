"""hunk subcommand: hunk_commit."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj.hunk as hunk_mod

from ..common import _finish, _wc_commit, complete_newline, write_tx
from .helpers import _hunk_spec, _print_notes

if TYPE_CHECKING:
    import argparse

def hunk_commit(args: argparse.Namespace) -> int:
    """`pyjj hunk commit <spec> -m <message>` — commit selected hunks from working copy."""
    with write_tx(args) as (settings, ws, repo, tx):
        spec, message = _hunk_spec(args, "hunk commit", require_message=True)
        target = _wc_commit(repo, ws)
        selection = hunk_mod.select_changes(repo, target, spec)
        _print_notes(selection)
        if not selection.overrides:
            print("No changes selected.", file=sys.stderr)
            return 1
        first_builder = tx.rewrite_commit(settings, target).set_tree(
            hunk_mod.selected_tree(tx, target, selection))
        first_builder.set_description(complete_newline(message))
        first = first_builder.write(repo)
        second = tx.split_remainder(target, first).write(repo)
        tx.set_wc_commit(ws.workspace_name, second.id)
        _finish(tx, f"commit {target.id.hex()}", settings, ws, repo, trial=args)
        return 0
