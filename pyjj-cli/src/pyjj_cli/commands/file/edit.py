"""file subcommand: edit."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    _check_rewritable,
    _cli_paths,
    _finish,
    _resolve_one,
    _run_editor_raw,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

def file_edit(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        rev = getattr(args, "revision", "@")
        commit = _resolve_one(repo, settings, rev)
        # The op description carries the repo-relative spelling.
        path = _cli_paths(ws, [args.path])[0]
        _check_rewritable(tx, settings, [commit])
        kind = commit.file_kind(path)
        if kind == "dir":
            raise CommandError(f"Path is a directory: {path}")
        if kind in ("symlink", "submodule"):
            raise CommandError(f"Path '{path}' is not a regular file")
        if kind == "other-conflict":
            raise CommandError(f"Path '{path}' has a non-file conflict and "
                               f"cannot be edited")
        if kind == "file-conflict":
            old = bytes(commit.materialize_conflict(settings, path))
        elif kind == "file":
            old = bytes(commit.read_file(path))
        else:  # absent: the editor starts empty, saving creates the file
            old = b""
        try:
            # Raw bytes through a text editor: decode for the round
            # trip, `surrogateescape` so undecodable bytes survive it.
            # No cleanup -- jj snapshots whatever the editor saved,
            # blank edges and all.
            new = _run_editor_raw(
                settings, old.decode("utf-8", "surrogateescape")).encode(
                    "utf-8", "surrogateescape")
        except subprocess.CalledProcessError as e:
            raise CommandError(f"editor exited with status {e.returncode}") from e
        if new == old and kind != "absent":
            # Untouched -- including untouched conflict markers, which
            # `resolve_conflict` would otherwise rewrite verbatim. An
            # absent path is exempt: saving the empty seed creates the
            # file, and jj records that as a change.
            print("Nothing changed.", file=sys.stderr)
            return 0
        if kind == "file-conflict":
            builder = tx.resolve_conflict(commit, path, new)
        else:
            builder = tx.edit_commit_tree(commit, {path: new})
        rewritten = builder.write(repo)
        if commit.id.hex() == repo.view().get(ws.workspace_name):
            tx.set_wc_commit(ws.workspace_name, rewritten.id)
        _finish(tx, f"edit file {path} in commit {commit.id.hex()}",
                settings, ws, repo,
                restore_descendants=getattr(args, "restore_descendants", False), trial=args)
        return 0
