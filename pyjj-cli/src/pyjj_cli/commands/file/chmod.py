"""file subcommand: file_chmod."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import (
    _check_rewritable,
    _cli_fileset,
    _finish,
    _resolve_one,
    _warn_unmatched_paths,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command
def file_chmod(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        commit = target = _resolve_one(repo, settings, args.revision)
        mode = getattr(args, "mode", "x")
        executable = mode in ("x", "executable")
        _check_rewritable(tx, settings, [commit])
        fileset = _cli_fileset(settings, ws, getattr(args, "paths", []))
        _warn_unmatched_paths(ws, fileset, [commit])
        for path in commit.list_files(fileset) if fileset else []:
            # Each path builds on the last write: two rewrites of one
            # commit leave its change divergent.
            commit = tx.set_executable(commit, path, executable).write(repo)
        _finish(tx, f"make paths {'executable' if executable else 'non-executable'} "
                    f"in commit {target.id.hex()}", settings, ws, repo, trial=args)
        return 0
