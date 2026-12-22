"""pyjj-cli rewrite command: absorb."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    Status,
    _summary_lines,
    _ui_path_formatter,
    _changed_files,
    _cli_fileset,
    _finish,
    _ignore_immutable,
    _resolve_one,
    _run_diff_tool,
    _split_changed,
    _warn_unmatched_paths,
    command,
    immutable_summary,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def absorb(args: argparse.Namespace) -> int:
    """`jj absorb --from X --into Y [FILESETS]` — move hunks into ancestors."""
    with write_tx(args) as (settings, ws, repo, tx):
        source = _resolve_one(repo, settings, args.from_)
        dest_expr = getattr(args, "into", None)
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None)) or None
        if paths:
            _warn_unmatched_paths(ws, paths, [source])
        selections = None
        tool = getattr(args, "tool", None)
        if tool:
            parent = repo.get_commit(source.parent_ids[0])
            before, after = _split_changed(
                _changed_files(repo, settings, parent, source))
            selections = _run_diff_tool(settings, tool, before, after)
        elif getattr(args, "interactive", False):
            print("Error: no diff editor specified; pass --tool",
                  file=sys.stderr)
            return 2
        # The destinations are computed inside the binding, so the
        # immutability check has to happen there too.
        with immutable_summary(repo, settings):
            stats = tx.absorb(settings, source, destinations=dest_expr, paths=paths,
                              check_immutable=not _ignore_immutable(),
                              selections=selections)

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
