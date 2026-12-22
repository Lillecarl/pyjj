"""command: metaedit — change a revision's metadata, not its content."""

from __future__ import annotations

import sys
from datetime import datetime
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _check_rewritable,
    Status,
    _finish,
    _resolve_all,
    join_message_paragraphs,
    print_error,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


def metaedit(args: argparse.Namespace) -> int:
    """`jj metaedit`: rewrite metadata, leaving every tree untouched.

    Author name and email move together, and separately from the author
    timestamp: `--author` and `--update-author` keep the existing date,
    `--update-author-timestamp` keeps the existing name. The rules live
    in `pyjj.metaedit`.
    """
    try:
        edit = pyjj.metaedit.Edit(
            author=None if args.author is None else _parse_author(args.author),
            update_author=args.update_author,
            author_timestamp=(None if args.author_timestamp is None
                              else _parse_timestamp(args.author_timestamp)),
            update_author_timestamp=args.update_author_timestamp,
            description=(None if args.message is None
                         else join_message_paragraphs(args.message)),
            update_change_id=args.update_change_id,
            force_rewrite=args.force_rewrite)
        with write_tx(args) as (settings, ws, repo, tx):
            revisions = list(args.revisions_pos or []) + list(args.revisions or [])
            targets = _resolve_all(repo, settings, revisions or ["@"])
            if not targets:
                print("No revisions to modify.", file=sys.stderr)
                return 0
            _check_rewritable(tx, settings, targets)
            union = " | ".join(c.id.hex() for c in targets)
            walk = repo.revset(settings, f"descendants({union})")
            outcome = pyjj.metaedit.rewrite(tx, settings, repo, targets, walk, edit)

            def report(rebased: int) -> None:
                status = Status(tx, settings)
                if outcome.modified:
                    status.line(f"Modified {len(outcome.modified)} commits:")
                    status.commits(list(outcome.modified.values()))
                status.rebased(outcome.reparented + rebased)

            _finish(tx, pyjj.metaedit.description([c.id.hex() for c in targets]),
                    settings, ws, repo, report=report)
            return 0
    except (pyjj.JjError, CommandError) as e:
        print_error(e)
        return 1


def _parse_author(text: str) -> tuple[str, str]:
    """`"Name <email>"` -> `("Name", "email")`."""
    name, sep, rest = text.partition("<")
    if not sep or not rest.endswith(">"):
        raise CommandError(f'Invalid author "{text}"; expected "Name <email>"')
    return name.strip(), rest[:-1].strip()


def _parse_timestamp(text: str) -> pyjj.raw.Timestamp:
    """An ISO-8601 date, as jj's `--author-timestamp` takes it."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as e:
        raise CommandError(f'Invalid timestamp "{text}": {e}') from e
    offset = moment.utcoffset()
    if offset is None:
        raise CommandError(f'Timestamp "{text}" has no UTC offset')
    offset_minutes = int(offset.total_seconds() // 60)
    return pyjj.raw.Timestamp(int(moment.timestamp() * 1000), offset_minutes)
