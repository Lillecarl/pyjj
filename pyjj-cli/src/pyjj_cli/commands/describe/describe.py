"""describe subcommand: describe."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    Status,
    _check_rewritable,
    _finish,
    _resolve_all,
    _run_bulk_editor,
    _run_editor,
    command,
    complete_newline,
    join_message_paragraphs,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


@command
def describe(args: argparse.Namespace) -> int:
    """`jj describe`: every revision gets the message, or its own section
    in one editor buffer."""
    with write_tx(args) as (settings, ws, repo, tx):
        revsets = [*(args.revisions_pos or []), *(args.revisions_opt or [])]
        targets = _resolve_all(repo, settings, revsets or ["@"])
        _check_rewritable(tx, settings, targets)
        if not targets:
            print("No revisions to describe.", file=sys.stderr)
            return 0

        shared = _shared_description(args)
        descriptions = {commit.id.hex(): commit.description if shared is None else shared
                        for commit in targets}
        if shared is None or args.editor:
            descriptions = _edit(settings, targets, descriptions)

        union = " | ".join(descriptions)
        outcome = pyjj.metaedit.describe(tx, settings, repo, descriptions,
                                         repo.revset(settings, f"descendants({union})"))

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            if len(outcome.modified) > 1:
                status.line(f"Updated {len(outcome.modified)} commits.")
            status.rebased(outcome.reparented + rebased)

        first = targets[0].id.hex()
        _finish(tx, f"describe commit {first}" if len(targets) == 1
                else f"describe commit {first} and {len(targets) - 1} more",
                settings, ws, repo, report=report)
        return 0


def _shared_description(args: argparse.Namespace) -> str | None:
    if args.stdin:
        return complete_newline(sys.stdin.read())
    return join_message_paragraphs(args.messages) if args.messages else None


def _edit(settings: pyjj.raw.UserSettings, targets: Sequence[pyjj.raw.Commit],
          descriptions: dict[str, str]) -> dict[str, str]:
    """`descriptions` as the user leaves them in the editor."""
    if len(targets) == 1:
        (key, text), = descriptions.items()
        return {key: _run_editor(settings, text)}
    # Parents first, each under its short id.
    keys = {key[:12]: key for key in reversed(descriptions)}
    edited = _run_bulk_editor(settings, [(short, None, descriptions[key])
                                         for short, key in keys.items()])
    return {keys[short]: text for short, text in edited.items()}
