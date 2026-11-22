"""hunk subcommand: hunk_split."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj.hunk as hunk_mod

from ..common import (
    _check_rewritable,
    _finish,
    _resolve_one,
    _rev,
    command,
    complete_newline,
    write_tx,
)
from .helpers import _hunk_spec, _print_notes

if TYPE_CHECKING:
    import argparse

@command(catch=(ValueError,))
def hunk_split(args: argparse.Namespace) -> int:
    """`pyjj hunk split [-r REV] <spec> -m <message>` — split with hunk/line spec."""
    with write_tx(args) as (settings, ws, repo, tx):
        resolved = _hunk_spec(args, "hunk split", require_message=True)
        if resolved is None:
            return 2
        spec, message = resolved
        if message is None:
            return 2
        target = _resolve_one(repo, settings, _rev(args, "revision"))
        _check_rewritable(tx, settings, [target])
        selection = hunk_mod.select_changes(repo, target, spec)
        _print_notes(selection)
        if not selection.overrides:
            print("No changes selected.", file=sys.stderr)
            return 1
        first_builder = tx.split_selected_edited(target, selection.overrides)
        first_builder.set_description(complete_newline(message))
        first = first_builder.write(repo)
        second = tx.split_remainder(target, first).write(repo)
        if target.id.hex() == repo.view().get(ws.workspace_name):
            tx.set_wc_commit(ws.workspace_name, second.id)
        _finish(tx, f"split commit {target.id.hex()}", settings, ws, repo, trial=args)
        return 0
