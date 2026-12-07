"""operation subcommand: op diff — what changed between two operations.

Mirrors `cli/src/commands/operation/diff.rs`. The whole comparison lives
in `ReadonlyRepo.operation_diff()`; this module only names the two
operations and prints the result.

The changed commits are drawn on their own graph, which is why
`ReadonlyRepo.commits_graph()` exists: some of them are hidden, and no
revset expression reaches those. The `--patch` diff bodies are not
drawn yet.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ...formatter import Formatter, render_block, separate
from ..common import (
    CommandError,
    _bookmarks_by_commit,
    _commit_summary_spans,
    _description_diff_bytes,
    _diff_base,
    _diff_bytes,
    _diff_files_bytes,
    _diff_formats_for_log,
    _format_timestamp,
    _resolve_operation,
    _restore_view_command,
    _write_lines,
    read_repo,
    use_color,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from typing import TextIO


def _op_summary_spans(op: pyjj.raw.Operation, prefix: str):
    """jj's `templates.op_summary`, in labelled pieces.

    The id, when the operation ended, and what it did. The root
    operation says `root()` where a time would go.
    """
    base = f"{prefix} operation"
    id_short = [(op.id[:12], f"{base} id short")]
    if not op.parent_ids:
        return separate([id_short, [("root()", f"{base} root")]], labels=base)
    when = [("(", base),
            (_format_timestamp(op.end_time), f"{base} time end local format"),
            (")", base)]
    first_line = op.description.splitlines()[0] if op.description else ""
    return separate(
        [id_short, when, [(first_line, f"{base} description first_line")]],
        labels=base,
    )


def _restore_command(args: argparse.Namespace, which: str) -> int:
    """Shared `jj undo`/`jj redo` body.

    `which` is `"undo"`/`"redo"` (the `Transaction` method). Undo prints
    both the undone operation and the restore target, and warns when the
    undone operation removed a workspace (the record comes back, the
    directory does not); redo prints only the restore target.
    """
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            undone, restored_to, description = getattr(tx, which)(
                ws.workspace_name,
                allow_cross_workspace=getattr(args, "allow_cross_workspace", False))
        except pyjj.CrossWorkspaceError as e:
            target = "operation" if which == "undo" else "undo operation"
            print(f"Error: {e.message}\nHint: Use `--allow-cross-workspace` to "
                  f"{which} it anyway, or use `jj op revert` to revert a specific "
                  f"{target}", file=sys.stderr)
            return 1
        coloured = use_color(settings)
        if which == "undo":
            if undone.description.startswith("remove workspace"):
                print("Warning: Undoing a workspace removal restores the "
                      "workspace, but does not restore the workspace directory.",
                      file=sys.stderr)
                print("Hint: Run `jj workspace forget` then `jj workspace add` "
                      "to recreate the directory.", file=sys.stderr)
            print(render_block(
                [[("Undid operation: ", ""), *_op_summary_spans(undone, "")]],
                (), coloured))
        print(render_block(
            [[("Restored to operation: ", ""),
              *_op_summary_spans(restored_to, "")]],
            (), coloured))
        _restore_view_command(tx, description, settings, ws, repo)
        return 0


def _summary_spans(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit,
                   wc_id: str | None, prefix: str):
    """A commit as `op diff` prints it, bookmarks and all.

    jj renders these with its `commit_summary` template, which names the
    bookmarks on a commit -- `movruppx 1a949896 main | one`. Dropping
    them would lose the one part of the line that says which branch an
    operation moved.

    The template labels the whole summary `working_copy` when the
    commit is the one the workspace sits on, which is why `wc_id` comes
    down here rather than being read off the repository: `op diff`
    asks against the repository at the newer operation, not the one
    the command is running at.
    """
    base = f"{prefix} commit"
    if wc_id is not None and commit.id.hex() == wc_id:
        base += " working_copy"
    bookmarks = _bookmarks_by_commit(repo).get(commit.id.hex(), [])
    return [(text, f"{base} {labels}".strip()) for text, labels
            in _commit_summary_spans(repo, settings, commit, bookmarks)]


def _target_lines(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                  summary: pyjj.raw.RefTargetSummary, added: bool, wc_id: str | None, prefix: str):
    """One side of a changed ref, `+` for the new state, `-` for the old.

    The sign is labelled `diff added` or `diff removed` on its own,
    outside the command's label, which is how jj writes it.
    """
    sign = [("+" if added else "-", "diff added" if added else "diff removed"),
            (" ", "")]
    state = [(f"{summary.state} ", "")] if summary.state else []

    def head(marker: str = ""):
        return sign + state + ([(marker, "")] if marker else [])

    if summary.absent:
        return [head() + [("(absent)", "")]]
    if summary.conflict:
        return (
            [head("(added) ")
             + _summary_spans(repo, settings, commit, wc_id, prefix)
             for commit in summary.commits]
            + [head("(removed) ")
               + _summary_spans(repo, settings, commit, wc_id, prefix)
               for commit in summary.removed_commits]
        )
    return [head() + _summary_spans(repo, settings, commit, wc_id, prefix)
            for commit in summary.commits]


def _ref_section(fmt: Formatter, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, heading: str,
                 changes: Sequence[pyjj.raw.RefChange], wc_id: str | None,
                 prefix: str) -> None:
    if not changes:
        return
    fmt.write("\n")
    fmt.write(f"{heading}\n")
    for change in changes:
        name = change.name
        if change.remote:
            name = f"{name}@{change.remote}"
        fmt.write(f"{name}:\n")
        _write_lines(fmt, _target_lines(repo, settings, change.after, True,
                                        wc_id, prefix))
        _write_lines(fmt, _target_lines(repo, settings, change.before, False,
                                        wc_id, prefix))


def _change_key(change: pyjj.raw.ModifiedChange):
    """The commit id jj keys a modified change by.

    A change that still exists is keyed by its new commit; one that was
    abandoned is keyed by the commit that went away.
    """
    commits = change.added or change.removed
    return commits[0].id


def _change_patch_bytes(args: argparse.Namespace, ws: pyjj.raw.Workspace, settings: pyjj.raw.UserSettings, repo: pyjj.raw.ReadonlyRepo,
                        change: pyjj.raw.ModifiedChange, formats: tuple[str | None, str | None]) -> bytes:
    """What `--patch` prints under one changed commit.

    A change that still exists is compared with the version it was
    rewritten from, rebased onto the new version's parents, so an
    unrelated change to those parents stays out of it. jj takes the
    first predecessor only: the diff of a partial squash against all of
    them would not read.

    An abandoned change has no new version to compare against, so what
    prints is the commit's own diff against its parent.
    """
    if not change.added:
        commit = change.removed[0]
        return _diff_bytes(args, ws, settings,
                           _diff_base(repo, settings, commit), commit, None,
                           formats)
    commit = change.added[0]
    predecessors = change.removed[:1]
    before = predecessors[0].description if predecessors else ""
    files = repo.interdiff_files(predecessors, commit, settings, None)
    return (_description_diff_bytes(args, before, commit.description,
                                    use_color(settings), formats)
            + _diff_files_bytes(args, ws, files, settings, formats))


def _changed_commits(fmt: Formatter, out: TextIO, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                     changes: Sequence[pyjj.raw.ModifiedChange], no_graph: bool, wc_id: str | None,
                     prefix: str, coloured: bool, args: argparse.Namespace | None = None, ws: pyjj.raw.Workspace | None = None,
                     formats: tuple[str | None, str | None] = (None, None)) -> None:
    """The `Changed commits:` block, with or without its graph."""
    def summary_lines(change: pyjj.raw.ModifiedChange):
        def sign(added: bool) -> list[tuple[str, str]]:
            return [("+" if added else "-",
                     "diff added" if added else "diff removed"),
                    (" ", "")]

        return (
            [sign(True) + _summary_spans(repo, settings, commit, wc_id, prefix)
             for commit in change.added]
            + [sign(False)
               + _summary_spans(repo, settings, commit, wc_id, prefix)
               for commit in change.removed]
        )

    def patch(change: pyjj.raw.ModifiedChange) -> str:
        if formats == (None, None) or args is None or ws is None:
            return ""
        return _change_patch_bytes(args, ws, settings, repo, change,
                                   formats).decode("utf-8", "surrogateescape")

    if no_graph:
        for change in changes:
            _write_lines(fmt, summary_lines(change))
            out.write(patch(change))
        return

    # The graph is over the changed commits alone, so its order is its
    # own -- topologically grouped -- rather than the flat order above.
    # renderdag takes a finished string, so each row renders into its
    # own buffer rather than through the stream above.
    by_id = {_change_key(change).hex(): change for change in changes}
    renderer = pyjj.raw.GraphRenderer()
    for node in repo.commits_graph([_change_key(change) for change in changes]):
        node_id = node.commit.id.hex()
        edges = [(edge.target.hex(), edge.edge_type) for edge in node.edges]
        change = by_id[node_id]
        text = render_block(summary_lines(change), (), coloured)
        # The patch goes into the same buffer as the row, so the graph
        # column runs down beside it, as it does for `log` and `evolog`.
        body = patch(change)
        out.write(renderer.next_row(
            node_id, edges, "○", f"{text}\n{body}" if body else text))


def _elided_count(estimate: tuple[int, int | None]) -> str | None:
    """`(lower, upper)` as jj words it: a number, `N+`, or `some`."""
    lower, upper = estimate
    if lower == 0 and upper == 0:
        return None
    if lower == 0:
        return "some"
    if upper == lower:
        return str(lower)
    return f"{lower}+"


def print_operation_diff(args: argparse.Namespace, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo,
                         from_ops: Sequence[pyjj.raw.Operation], to_op: pyjj.raw.Operation,
                         *, heading: bool = True,
                         prefix: str = "op_diff", out: TextIO | None = None) -> int:
    """What changed between `from_ops` and `to_op`.

    `op diff` leads with the two operation summaries; `op show` has
    already printed the operation, so it asks for the body alone and
    passes its own label as `prefix`.

    `out` is where it goes. `op log --op-diff` writes each operation's
    diff into the buffer of its own row, so the graph column runs down
    beside it, and passes a buffer here rather than the terminal.
    """
    out = sys.stdout if out is None else out
    try:
        # A merge operation has several parents. They fold into one
        # operation before a repo view can be loaded from them.
        merged_from_op = repo.merge_operations(from_ops)
        from_repo = repo.load_at_operation(merged_from_op)
        to_repo = repo.load_at_operation(to_op)
        result = to_repo.operation_diff(
            from_repo, settings, getattr(args, "show_changes_in", None)
        )
    except (pyjj.JjError, pyjj.RepoLoadError, CommandError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1

    # jj renders the summaries against the repository at the newer
    # operation, not the one the command is running at. That view
    # decides which commit is the working copy, and it also decides
    # whether a commit is hidden: one this operation had just created
    # was visible then, however it stands now.
    wc_id = to_repo.view().get(ws.workspace_name)
    coloured = use_color(settings)
    # `op diff` prints no patch unless a flag asks for one, the same
    # rule every log-like command follows.
    formats = _diff_formats_for_log(args, getattr(args, "patch", False))
    with Formatter(out, coloured) as fmt:
        if heading:
            for op in from_ops:
                fmt.write("From operation: ")
                _write_lines(fmt, [_op_summary_spans(op, prefix)])
            fmt.write("  To operation: ")
            _write_lines(fmt, [_op_summary_spans(to_op, prefix)])

        if result.changes or any(
            _elided_count(e) for e in
            (result.elided_newly_visible, result.elided_newly_hidden)
        ):
            fmt.write("\n")
            fmt.write("Changed commits:\n")
            _changed_commits(fmt, out, to_repo, settings, result.changes,
                             getattr(args, "no_graph", False), wc_id, prefix,
                             coloured, args, ws, formats)
            parts = [
                f"{count} newly {label}"
                for count, label in (
                    (_elided_count(result.elided_newly_visible), "added"),
                    (_elided_count(result.elided_newly_hidden), "removed"),
                )
                if count
            ]
            if parts:
                fmt.write(f"   (Elided {' and '.join(parts)} revisions)\n")

        for change in result.changed_working_copies:
            fmt.write("\n")
            fmt.write("Changed working copy ")
            fmt.write(f"{change.name}@", "working_copies")
            fmt.write(":\n")
            _write_lines(fmt, _target_lines(to_repo, settings,
                                            change.after, True,
                                            wc_id, prefix))
            _write_lines(fmt, _target_lines(to_repo, settings,
                                            change.before, False,
                                            wc_id, prefix))

        _ref_section(fmt, to_repo, settings, "Changed local bookmarks:",
                     result.changed_local_bookmarks, wc_id, prefix)
        _ref_section(fmt, to_repo, settings, "Changed local tags:",
                     result.changed_local_tags, wc_id, prefix)
        _ref_section(fmt, to_repo, settings, "Changed remote bookmarks:",
                     result.changed_remote_bookmarks, wc_id, prefix)
        _ref_section(fmt, to_repo, settings, "Changed remote tags:",
                     result.changed_remote_tags, wc_id, prefix)
    return 0


def op_diff(args: argparse.Namespace) -> int:
    try:
        with read_repo(args) as (settings, ws, repo):

            from_arg = getattr(args, "from_", None)
            to_arg = getattr(args, "to", None)
            if from_arg is not None or to_arg is not None:
                from_ops = [_resolve_operation(repo, from_arg or "@")]
                to_op = _resolve_operation(repo, to_arg or "@")
            else:
                to_op = _resolve_operation(repo, getattr(args, "operation", None))
                from_ops = to_op.parents()
    except (pyjj.JjError, pyjj.WorkspaceLoadError, pyjj.RepoLoadError,
            CommandError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1

    return print_operation_diff(args, settings, ws, repo, from_ops, to_op)
