"""pyjj-cli rewrite command: absorb."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    Status,
    _cli_fileset,
    _commit_summary,
    _finish,
    _ignore_immutable,
    _resolve_one,
    _summary_lines,
    _ui_path_formatter,
    _warn_unmatched_paths,
    commit_tree,
    immutable_summary,
    is_interactive,
    select_changes,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

def absorb(args: argparse.Namespace) -> int:
    """`jj absorb --from X --into Y [FILESETS]` — move hunks into ancestors."""
    with write_tx(args) as (settings, ws, repo, tx):
        source = _resolve_one(repo, settings, args.from_)
        dest_expr = getattr(args, "into", None)
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None)) or None
        if paths:
            _warn_unmatched_paths(ws, paths, [source])
        selected = None
        if is_interactive(args):
            parents = tx.parent_tree(source)
            selected = select_changes(
                args, settings, ws, parents, commit_tree(repo, source), paths, f"""\
You are selecting changes from: {_commit_summary(repo, settings, source)} to be considered for
absorption into ancestors.

The left side of the diff shows the parent commit. The right side
initially shows the contents of the commit you're absorbing from.

Adjust the right side until the diff shows the changes you want to
absorb. Selected hunks will be considered for assignment to the
closest ancestor where the corresponding lines were last modified
(using annotation). Any hunks that cannot be absorbed unambiguously
remain in the source commit.
""")
            if selected == parents:
                raise CommandError("No changes selected")
        # The destinations are computed inside the binding, so the
        # immutability check has to happen there too.
        with immutable_summary(repo, settings):
            stats = tx.absorb(settings, source, destinations=dest_expr, paths=paths,
                              check_immutable=not _ignore_immutable(),
                              selected=selected)

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            if stats.destinations:
                status.line(f"Absorbed changes into {len(stats.destinations)} revisions:")
                status.commits(stats.destinations[::-1])
            status.rebased(stats.num_rebased + rebased)

        _finish(tx, f"absorb changes into {len(stats.destinations)} commits",
                settings, ws, repo, trial=args, report=report)
        # The source keeps what no ancestor could take, named paths or not.
        if stats.source is not None:
            now = ws.load_at_head()
            left = stats.source.diff_from_parents(now)
            if left:
                print("Remaining changes:", file=sys.stderr)
                for line in _summary_lines(left, _ui_path_formatter(ws)):
                    print(line, file=sys.stderr)
        return 0
