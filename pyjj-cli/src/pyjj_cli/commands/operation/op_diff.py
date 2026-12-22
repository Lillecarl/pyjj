"""operation subcommand: op diff — what changed between two operations.

Mirrors `cli/src/commands/operation/diff.rs`. The whole comparison lives
in `ReadonlyRepo.operation_diff()`; this module only names the two
operations and prints the result.

The changed commits are drawn on their own graph, which comes with the
comparison: a commit may be in the index of only one of the operations.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ...formatter import Formatter, render_block
from ..common import (
    DiffFormat,
    Status,
    _commit_summary_spans,
    _description_diff_bytes,
    _diff_base,
    _diff_bytes,
    _diff_formats_for_log,
    _finish,
    _summary_bookmarks,
    _write_lines,
    op_summary_spans,
    read_repo,
    palette_for,
    write_tx,
)
from ..graph_log import GraphLog, LogWidth

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from typing import TextIO

    from ...formatter import Palette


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
            e.hints = [f"Use `--allow-cross-workspace` to {which} it anyway, or use "
                       f"`jj op revert` to revert a specific {target}"]
            raise

        def report(_rebased: int) -> None:
            status = Status(repo, settings)
            if which == "undo":
                status.operation("Undid operation: ", undone)
            status.operation("Restored to operation: ", restored_to)

        if which == "undo":
            if undone.description.startswith("remove workspace"):
                print("Warning: Undoing a workspace removal restores the "
                      "workspace, but does not restore the workspace directory.",
                      file=sys.stderr)
                print("Hint: Run `jj workspace forget` then `jj workspace add` "
                      "to recreate the directory.", file=sys.stderr)
        # The description names the target, for the next undo to find.
        _finish(tx, description, settings, ws, repo, rebase=False, report=report)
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
    bookmarks = _summary_bookmarks(repo).get(commit.id.hex(), [])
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
        name = pyjj.ref_names.symbol(change.name, change.remote or None)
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
                        change: pyjj.raw.ModifiedChange, formats: Sequence[DiffFormat],
                        width: int) -> bytes:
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
                           formats, width)
    commit = change.added[0]
    predecessors = change.removed[:1]
    before = predecessors[0].description if predecessors else ""
    base = repo.rebased_to_parents(predecessors, commit)
    return (_description_diff_bytes(settings, args, before, commit.description, formats)
            + _diff_bytes(args, ws, settings, base, commit, None, formats, width))


def _changed_commits(fmt: Formatter, out: TextIO, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                     result: pyjj.raw.OperationDiff, no_graph: bool, wc_id: str | None,
                     prefix: str, palette: Palette | None, width: LogWidth,
                     args: argparse.Namespace, ws: pyjj.raw.Workspace,
                     formats: Sequence[DiffFormat]) -> None:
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

    def patch(change: pyjj.raw.ModifiedChange, width: LogWidth) -> str:
        if not formats:
            return ""
        return _change_patch_bytes(args, ws, settings, repo, change, formats,
                                   width.columns).decode("utf-8", "surrogateescape")

    if no_graph:
        for change in result.changes:
            _write_lines(fmt, summary_lines(change))
            fmt.flush()
            out.write(patch(change, width))
        return

    fmt.flush()
    # The graph is over the changed commits alone, so its order is its
    # own -- topologically grouped -- rather than the flat order above.
    # renderdag takes a finished string, so each row renders into its
    # own buffer rather than through the stream above.
    by_id = {_change_key(change).hex(): change for change in result.changes}
    graph = GraphLog(settings, "op_diff commit node", palette=palette,
                     ascii_nodes=False)
    for node in result.graph:
        node_id = node.commit.id.hex()
        edges = [(edge.target.hex(), edge.edge_type) for edge in node.edges]
        change = by_id[node_id]
        beside = width.less(graph.width(node_id, edges))
        text = render_block(summary_lines(change), (), palette, beside.wrap)
        # The patch goes into the same buffer as the row, so the graph
        # column runs down beside it, as it does for `log` and `evolog`.
        body = patch(change, beside)
        out.write(graph.row(
            node_id, edges, "○", "", f"{text}\n{body}" if body else text))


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


def _operation_diff(args: argparse.Namespace, settings: pyjj.raw.UserSettings,
                    repo: pyjj.raw.ReadonlyRepo, from_ops: Sequence[pyjj.raw.Operation],
                    to_op: pyjj.raw.Operation,
                    ) -> tuple[pyjj.raw.ReadonlyRepo, pyjj.raw.OperationDiff]:
    """The repository at `to_op`, and what changed since `from_ops`."""
    # A merge operation has several parents. They fold into one
    # operation before a repo view can be loaded from them.
    from_repo = repo.load_at_operation(repo.merge_operations(from_ops))
    to_repo = repo.load_at_operation(to_op)
    return to_repo, to_repo.operation_diff(
        from_repo, settings, getattr(args, "show_changes_in", None))


def operation_changes(args: argparse.Namespace, settings: pyjj.raw.UserSettings,
                      repo: pyjj.raw.ReadonlyRepo, from_ops: Sequence[pyjj.raw.Operation],
                      to_op: pyjj.raw.Operation) -> dict[str, object]:
    """`print_operation_diff` for `--format json`."""
    if not from_ops:
        return {}
    return report.changed(_operation_diff(args, settings, repo, from_ops, to_op)[1])


def print_operation_diff(args: argparse.Namespace, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo,
                         from_ops: Sequence[pyjj.raw.Operation], to_op: pyjj.raw.Operation,
                         *, heading: bool = True,
                         prefix: str = "op_diff", out: TextIO | None = None,
                         width: LogWidth | None = None) -> int:
    """What changed between `from_ops` and `to_op`.

    `op diff` leads with the two operation summaries; `op show` has
    already printed the operation, so it asks for the body alone and
    passes its own label as `prefix`.

    `out` is where it goes. `op log --op-diff` writes each operation's
    diff into the buffer of its own row, so the graph column runs down
    beside it, and passes a buffer here rather than the terminal, and
    the `width` its row has.
    """
    out = sys.stdout if out is None else out
    width = width or LogWidth.read(settings)
    to_repo, result = _operation_diff(args, settings, repo, from_ops, to_op)

    # jj renders the summaries against the repository at the newer
    # operation, not the one the command is running at. That view
    # decides which commit is the working copy, and it also decides
    # whether a commit is hidden: one this operation had just created
    # was visible then, however it stands now.
    wc_id = to_repo.view().get(ws.workspace_name)
    palette = palette_for(settings)
    # `op diff` prints no patch unless a flag asks for one, the same
    # rule every log-like command follows.
    formats = _diff_formats_for_log(settings, args)
    if heading:
        # jj wraps the changes below these two lines, and not them.
        with Formatter(out, palette) as fmt:
            for op in from_ops:
                fmt.write("From operation: ")
                _write_lines(fmt, [op_summary_spans(op, prefix)])
            fmt.write("  To operation: ")
            _write_lines(fmt, [op_summary_spans(to_op, prefix)])
    with Formatter(out, palette, width.wrap) as fmt:
        if result.changes or any(
            _elided_count(e) for e in
            (result.elided_newly_visible, result.elided_newly_hidden)
        ):
            fmt.write("\n")
            fmt.write("Changed commits:\n")
            _changed_commits(fmt, out, to_repo, settings, result,
                             getattr(args, "no_graph", False), wc_id, prefix,
                             palette, width, args, ws, formats)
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
            fmt.write(f"{pyjj.ref_names.symbol(change.name)}@", "working_copies")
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
    with read_repo(args) as (settings, ws, repo):

        def named(name: str | None) -> pyjj.raw.Operation:
            return repo.resolve_operation("@" if name is None else name)

        if args.from_ is not None or args.to is not None:
            from_ops = [named(args.from_)]
            to_op = named(args.to)
        else:
            to_op = named(args.operation)
            from_ops = to_op.parents()

    found = report.current()
    if found is not None:
        found.set("operation", {
            "id": to_op.id,
            "from": [op.id for op in from_ops],
            **operation_changes(args, settings, repo, from_ops, to_op),
        })
        return 0
    return print_operation_diff(args, settings, ws, repo, from_ops, to_op)
