"""command: interdiff — compare two revisions' diffs, not their contents."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import (
    CommandError,
    _cli_fileset,
    _description_diff_bytes,
    _parent_commits,
    _print_diff,
    _warn_unmatched_paths,
    diff_record,
    read_repo,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


@dataclass(frozen=True, slots=True)
class _Side:
    commits: list[pyjj.raw.Commit]
    roots: list[pyjj.raw.Commit]
    heads: list[pyjj.raw.Commit]


def _resolve_side(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                  revsets: Sequence[str] | None) -> _Side:
    """`resolve_revset` in jj's `interdiff.rs`: the union, refused when
    it has gaps or is empty, plus its roots and heads."""
    args = list(revsets or ["@"])
    union = " | ".join(f"({r})" for r in args)
    gaps = repo.revset(settings, f"roots({union})..heads({union}) ~ ({union})")
    if gaps:
        raise CommandError("Cannot diff revsets with gaps in.\n"
                           f"Hint: Revision {gaps[0].id.hex()[:12]} would need "
                           "to be in the set.")
    commits = repo.revset(settings, union)
    if not commits:
        raise CommandError(
            f"Revset `{' | '.join(args)}` didn't resolve to any revisions")
    return _Side(commits, repo.revset(settings, f"roots({union})"),
                 repo.revset(settings, f"heads({union})"))


def interdiff(args: argparse.Namespace) -> int:
    """`jj interdiff --from A --to B`.

    Answers "how do the changes A makes differ from the changes B
    makes". A plain diff would also include everything that changed
    between the two commits' parents; this leaves that out, because the
    binding rebases A's tree onto B's parents first.
    """
    if getattr(args, "from_", None) is None and getattr(args, "to", None) is None:
        raise CommandError("--from or --to is required", exit_code=2)
    with read_repo(args) as (settings, ws, repo):
        source = _resolve_side(repo, settings, getattr(args, "from_", None))
        target = _resolve_side(repo, settings, getattr(args, "to", None))
        paths = _cli_fileset(settings, ws, getattr(args, "paths", None)) or None
        if paths:
            # The parents count, for a file either side deletes.
            _warn_unmatched_paths(ws, paths, [
                *(p for c in source.roots for p in _parent_commits(repo, c)),
                *source.heads,
                *(p for c in target.roots for p in _parent_commits(repo, c)),
                *target.heads])
        before, after = repo.interdiff_trees(source.roots, source.heads,
                                             target.roots, target.heads)

    found = report.current()
    if found is not None:
        found.update({
            "descriptions": {"from": [c.description for c in source.commits],
                             "to": [c.description for c in target.commits]},
            **diff_record(args, ws, settings, before, after, paths),
        })
        return 0
    # jj compares the descriptions too, and prints that block first.
    sys.stdout.flush()
    sys.stdout.buffer.write(
        _description_diff_bytes(settings, args,
                                "\n".join(c.description for c in source.commits),
                                "\n".join(c.description for c in target.commits))
    )
    sys.stdout.buffer.flush()
    _print_diff(args, ws, settings, before, after, paths)
    return 0
