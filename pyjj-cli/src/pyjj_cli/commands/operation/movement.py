"""`jj next` and `jj prev`. Where they go is `pyjj.movement`'s."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import _check_rewritable, _commit_summary, _finish, _wc_commit, write_tx

if TYPE_CHECKING:
    import argparse


def move(args: argparse.Namespace, direction: pyjj.movement.Direction) -> int:
    """Move the working copy `direction`: onto the target with
    `--edit`, else onto a new commit on top of it."""
    if args.conflict and args.amount is not None:
        print("Error: --conflict cannot be used with [OFFSET]", file=sys.stderr)
        return 2
    offset = args.amount if args.amount is not None else 1
    with write_tx(args) as (settings, ws, repo, tx):
        edit = args.edit
        if edit is None:
            edit = settings.get_bool("ui.movement.edit") or False
        wc = _wc_commit(repo, ws)
        wc_hex = wc.id.hex()
        if not edit and repo.revset(settings, f"children({wc_hex})"):
            print("Error: The working copy must not have any children", file=sys.stderr)
            print("Hint: Create a new commit on top of this one or use `--edit`",
                  file=sys.stderr)
            return 1
        targets = repo.revset(settings, pyjj.movement.target(
            direction, wc_hex, offset=offset, edit=edit, conflict=args.conflict))
        if not targets:
            print("Error: " + pyjj.movement.not_found(
                direction, offset=offset, edit=edit, conflict=args.conflict), file=sys.stderr)
            label = "Working copy" if edit else "Working copy parent"
            for commit in repo.revset(settings, pyjj.movement.start(wc_hex, edit=edit)):
                print(f"Hint: {label}: {_commit_summary(repo, settings, commit)}",
                      file=sys.stderr)
            return 1
        if len(targets) > 1:
            # jj prompts for a choice here; without a terminal it fails.
            print(f"ambiguous {direction} commit, choose one to target:", file=sys.stderr)
            for i, commit in enumerate(targets, 1):
                print(f"{i}: {_commit_summary(repo, settings, commit)}", file=sys.stderr)
            print("Error: Cannot prompt for input since the output is not connected "
                  "to a terminal", file=sys.stderr)
            return 1
        (target,) = targets
        if edit:
            _check_rewritable(tx, settings, [target])
            tx.edit(ws.workspace_name, target)
        else:
            child = tx.new_commit(settings, [target.id]).write(repo)
            tx.edit(ws.workspace_name, child)
        _finish(tx, pyjj.movement.description(direction, wc_hex, target.id.hex(), edit=edit),
                settings, ws, repo)
        return 0
