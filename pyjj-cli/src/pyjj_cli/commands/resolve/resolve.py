"""resolve subcommand: resolve."""

from __future__ import annotations

import sys
from functools import partial
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ...formatter import Formatter
from ..common import (
    CommandError,
    _check_rewritable,
    _cli_fileset,
    _conflict_spans,
    _finish,
    _formatter,
    _resolve_one,
    _ui_path_formatter,
    _warn_unmatched_paths,
    _write_lines,
    conflict_records,
    edit_file,
    palette_for,
    write_tx,
)

if TYPE_CHECKING:
    import argparse


def resolve(args: argparse.Namespace) -> int:
    """`jj resolve [-r REV] [--tool NAME] [FILESETS]`: run a 3-way merge
    tool per conflicted file. A file the tool fails on, or leaves empty or
    unchanged, stops the run: the first one with nothing written, a later
    one once the files resolved so far are."""
    with write_tx(args) as (settings, ws, repo, tx):
        commit = _resolve_one(repo, settings, args.revision)

        paths = _cli_fileset(settings, ws, args.paths_pos)
        _warn_unmatched_paths(ws, paths, [commit])
        candidates = commit.list_files(paths or None)
        conflicts = []
        for p in candidates:
            try:
                commit.read_file(p)
            except pyjj.JjError:
                conflicts.append(p)
        conflicts.sort()
        if not conflicts:
            where = "the given path(s)" if paths else "this revision"
            raise CommandError(f"No conflicts found at {where}", exit_code=2)

        if args.list_:
            if (found := report.current()) is not None:
                found.set("conflicts", conflict_records(commit, only=set(conflicts)))
                return 0
            fmt = _formatter(settings)
            _write_lines(fmt, _conflict_spans(
                commit, _ui_path_formatter(ws), only=set(conflicts)))
            return 0

        _check_rewritable(tx, settings, [commit])
        editor = pyjj.raw.MergeEditor(settings, args.tool)
        to_ui_path = _ui_path_formatter(ws)

        def starting(path: str) -> None:
            print(f"Resolving conflicts in: {to_ui_path(path)}", file=sys.stderr)

        tree, failure = editor.edit_files(
            commit, conflicts, starting, partial(edit_file, settings))
        resolved = tx.rewrite_commit(settings, commit).set_tree(tree).write(repo)
        in_wc = commit.id.hex() == repo.view().get(ws.workspace_name)
        if in_wc:
            tx.set_wc_commit(ws.workspace_name, resolved.id)
        _finish(tx, f"Resolve conflicts in commit {commit.id.hex()}",
                settings, ws, repo)
        # `_finish` lists the conflicts left in the working copy.
        if not in_wc and resolved.has_conflict:
            print("Warning: After this operation, some files at this revision still "
                  "have conflicts:", file=sys.stderr)
            with Formatter(sys.stderr, palette_for(settings)) as fmt:
                _write_lines(fmt, _conflict_spans(resolved, _ui_path_formatter(ws)))
        if failure is not None:
            raise CommandError(failure)
        return 0
