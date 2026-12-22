"""resolve subcommand: resolve."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ...formatter import Formatter
from ..common import (
    CommandError,
    _check_rewritable,
    _cli_fileset,
    _conflict_spans,
    _finish,
    _formatter,
    _resolve_one,
    _run_merge_tool,
    _ui_path_formatter,
    _warn_unmatched_paths,
    _write_lines,
    command,
    use_color,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from ..common import UiPath

_EMPTY_OR_UNCHANGED = (
    "The output file is either unchanged or empty after the editor quit "
    "(run with --debug to see the exact invocation).")


@command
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
            if paths:
                print("Error: No conflicts found at the given path(s)",
                      file=sys.stderr)
            else:
                print("Error: No conflicts found at this revision",
                      file=sys.stderr)
            # jj's cli_error: a usage-class failure, exit 2.
            return 2

        if args.list_:
            fmt = _formatter(settings)
            _write_lines(fmt, _conflict_spans(
                commit, _ui_path_formatter(ws), only=set(conflicts)))
            return 0

        if not args.tool:
            print("Error: no merge tool specified; pass --tool",
                  file=sys.stderr)
            return 2

        _check_rewritable(tx, settings, [commit])
        failure = None
        if args.tool in (":ours", ":theirs"):
            # jj picks a side itself: no external process.
            side = 0 if args.tool == ":ours" else 1
            builder = tx.pick_conflict_sides(commit, conflicts, side)
        else:
            resolutions, failure = _run_tool(settings, args.tool, commit, conflicts,
                                             _ui_path_formatter(ws))
            builder = tx.resolve_conflicts(commit, resolutions)
        resolved = builder.write(repo)
        in_wc = commit.id.hex() == repo.view().get(ws.workspace_name)
        if in_wc:
            tx.set_wc_commit(ws.workspace_name, resolved.id)
        _finish(tx, f"Resolve conflicts in commit {commit.id.hex()}",
                settings, ws, repo)
        # `_finish` lists the conflicts left in the working copy.
        if not in_wc and resolved.has_conflict:
            print("Warning: After this operation, some files at this revision still "
                  "have conflicts:", file=sys.stderr)
            with Formatter(sys.stderr, use_color(settings)) as fmt:
                _write_lines(fmt, _conflict_spans(resolved, _ui_path_formatter(ws)))
        if failure is not None:
            raise failure
        return 0


def _run_tool(settings: pyjj.raw.UserSettings, tool: str, commit: pyjj.raw.Commit,
              conflicts: Sequence[str], to_ui_path: UiPath,
              ) -> tuple[dict[str, bytes], CommandError | None]:
    """The merge tool's output for each file, one at a time.

    A failure on the first file raises. A later one ends the run, and
    comes back with the files resolved so far, which jj still writes."""
    edits_markers = settings.get_bool(
        f"merge-tools.{tool}.merge-tool-edits-conflict-markers") or False
    resolutions: dict[str, bytes] = {}
    for path in conflicts:
        print(f"Resolving conflicts in: {to_ui_path(path)}", file=sys.stderr)
        try:
            markers = commit.materialize_conflict(settings, path)
            out = _run_merge_tool(settings, tool, dict(commit.conflict_sides(path)), path,
                                  edits_markers, markers)
            if not out or (edits_markers and out == markers):
                raise CommandError(_EMPTY_OR_UNCHANGED)
        except (CommandError, pyjj.JjError) as e:
            cause = f"Caused by: {e.message}"
            if not resolutions:
                raise CommandError(f"Failed to resolve conflicts\n{cause}") from e
            return resolutions, CommandError(
                f"Stopped due to error after resolving {len(resolutions)} conflicts\n{cause}")
        resolutions[path] = out
    return resolutions, None
