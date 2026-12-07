"""operation subcommand: evolog — how a change evolved across rewrites."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from pyjj.graph_dot import render_dot
from pyjj.graph_layout import reverse_graph

import pyjj

from ...formatter import Line, render_block, separate
from ..common import (
    CommandError,
    _bookmarks_by_commit,
    _commit_body_spans,
    _commit_glyph,
    _commit_header_spans,
    _commit_kind,
    _description_diff_bytes,
    _diff_files_bytes,
    _diff_formats_for_log,
    _dot_preamble,
    _format_timestamp,
    _immutable_ids,
    _is_empty,
    _pyjj_template,
    _render_or_error,
    _resolve_all,
    _resolve_template,
    _short_id,
    dot_attribute,
    read_repo,
    use_color,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

# Same list as `log`'s: a flag that shapes a row or its order has
# nothing to act on in a DOT graph.
_DOT_CONFLICTS = (
    "--no-graph", "--reversed", "--patch", "--summary", "--stat",
    "--name-only", "--types", "--git", "--color-words",
)

# The names a `-T` template already has for a version, so the two flags
# share one vocabulary. `diff` is the interdiff against the version
# this one was rewritten from -- the thing `evolog --patch` prints --
# and it stays out of the default set for the same reason `log`'s does.
_DOT_CATALOGUE = (
    "change_id", "change_id_short", "commit_id", "commit_id_short",
    "author", "author_name", "author_email",
    "datetime", "datetime_full",
    "subject", "description", "description_full",
    "hidden", "empty", "operation_id", "operation_description",
    "diff",
)
_DOT_DEFAULT = ("change_id", "commit_id", "author", "datetime",
                "subject", "hidden", "operation_id",
                "operation_description")


def _operation_spans(operation: pyjj.raw.Operation):
    """jj's evolog operation line: `-- operation <id> <what it did>`."""
    first_line = (operation.description.splitlines()[0]
                  if operation.description else "")
    return separate([
        [("--", "separator")],
        [("operation", "")],
        [(operation.id[:12], "operation id short")],
        [(first_line, "operation description first_line")],
    ])


def evolog(args: argparse.Namespace) -> int:
    pre = _dot_preamble(args, _DOT_CONFLICTS, _DOT_DEFAULT, _DOT_CATALOGUE)
    if pre is None:
        return 2
    dot, dot_fields = pre

    try:
        with read_repo(args) as (settings, ws, repo):
            revisions = getattr(args, "revisions", None) or ["@"]
            if isinstance(revisions, str):
                revisions = [revisions]
            commits = _resolve_all(repo, settings, revisions)
            if not commits:
                print("No revisions to show")
                return 0

            limit = getattr(args, "limit", None)
            if limit == 0:
                limit = None
            no_graph = getattr(args, "no_graph", False)
            # A squash gives a commit two predecessors, so an evolution log
            # is a graph. jj groups the rows before drawing them and takes
            # the limit afterwards; without the graph it keeps the raw walk
            # order instead.
            start = [c.id for c in commits]
            entries = (
                repo.evolution_log(start, limit=limit)
                if no_graph
                else repo.evolution_graph(start, limit=limit)
            )
    except (pyjj.JjError, CommandError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1

    # `jj evolog` compares a version with the one it was rewritten
    # from, not with its parent, so `--patch` asks for an interdiff.
    # The pair may name no format at all.
    formats = _diff_formats_for_log(args, getattr(args, "patch", False))
    with_diff = formats != (None, None)

    # jj takes the limit first and reverses what is left. Without the
    # graph that is the plain order; with it, each version's
    # predecessors become its successors, which is what `reverse_graph`
    # does.
    items = [(entry.commit.id.hex(),
              [(edge.target.hex(), edge.edge_type) for edge in entry.edges])
             for entry in entries]
    if getattr(args, "reversed", False):
        items = (list(reversed(items)) if no_graph
                 else reverse_graph(items))
    by_id = {entry.commit.id.hex(): entry for entry in entries}

    # `builtin_evolog_compact` means the same thing on both sides, so
    # pyjj-cli builds its spans itself rather than resolving it to a
    # Jinja string: a Jinja render carries no labels, and a label is
    # what decides a colour. The default below differs from jj on
    # purpose -- a name instead of an email, and a shorter stamp -- but
    # it is the same fields in the same order, so it shares the code.
    given = getattr(args, "template", None) or _pyjj_template(
        settings, "evolog", cwd=ws.workspace_root)
    builtin = given == "builtin_evolog_compact"
    jinja_template = (None if builtin or not given
                      else _resolve_template(settings, ws, args, "evolog"))

    # The graph is drawn by jj's own renderer, which takes a row's whole
    # text at once. Rows arrive in order and it is stateful, so every
    # row goes through it, including the ones a template renders.
    renderer = None if (no_graph or dot) else pyjj.raw.GraphRenderer()
    dot_labels: dict[str, str] = {}
    dot_attrs: dict[str, dict[str, str]] = {}
    coloured = use_color(settings)
    # jj's `current_working_copy` asks about this workspace alone,
    # which is what makes a row bold and its glyph an `@`.
    current_wc = repo.view().get(ws.workspace_name)
    wc_hexes = {current_wc} if current_wc else set()
    # A version that still carries a bookmark says so, exactly as a
    # `log` row does.
    bookmarks_by_commit = _bookmarks_by_commit(repo)
    immutable = _immutable_ids(repo, settings,
                               [entry.commit for entry in entries])
    sys.stdout.flush()
    for hex_id, edges in items:
        entry = by_id[hex_id]
        commit = entry.commit
        kind = _commit_kind(repo, commit, wc_hexes, immutable)
        operation = entry.operation

        if dot_fields:
            context = _context(repo, settings, commit, operation)
            dot_attrs[hex_id] = {
                field: (_patch_bytes(args, ws, settings, repo, entry,
                                     (None, "git")
                                     ).decode("utf-8", "surrogateescape")
                        if field == "diff"
                        else dot_attribute(context[field]))
                for field in dot_fields
            }

        def emit(lines: Sequence[Line | list[tuple[str, str]]]) -> None:
            """One row, buffered: renderdag takes a finished string.

            The patch goes into the same buffer as the row, so the
            graph column runs down beside it, exactly as `log` does.
            """
            text = render_block(lines, "evolog", coloured and not dot)
            if dot:
                dot_labels[hex_id] = text
                return
            patch = "" if not with_diff else _patch_bytes(
                args, ws, settings, repo, entry, formats,
            ).decode("utf-8", "surrogateescape")
            if no_graph or renderer is None:
                _write(text + "\n" + patch)
                return
            glyph = render_block([[(_commit_glyph(kind), kind)]],
                                 "evolog commit node", coloured)
            # renderdag drops a trailing newline, so a row with a patch
            # under it reads the same as jj's own buffer.
            _write(renderer.next_row(hex_id, edges, glyph,
                                     f"{text}\n{patch}" if patch else text))

        if jinja_template is not None:
            rendered = _render_or_error(
                jinja_template,
                _context(repo, settings, commit, operation))
            if rendered is None:
                return 1
            # A template is the whole entry, as it is for `log`.
            emit([[(line, "")] for line in rendered.splitlines() or [""]])
            continue

        names = sorted(bookmarks_by_commit.get(hex_id, []))
        if builtin:
            header = _commit_header_spans(repo, settings, commit, kw="commit",
                                          bookmarks=names)
        else:
            header = _commit_header_spans(
                repo, settings, commit, kw="commit", bookmarks=names,
                author=commit.author.name or commit.author.email or "",
                timestamp=_format_timestamp(commit.committer.timestamp,
                                            century=False))
        lines = [Line(header, kind),
                 Line(_commit_body_spans(repo, settings, commit,
                                         kw="commit"), kind)]
        if operation is not None:
            lines.append(Line(_operation_spans(operation)))
        emit(lines)

    if dot:
        _write(render_dot(items, dot_labels, name="evolog",
                          attributes=dot_attrs))
    sys.stdout.buffer.flush()
    return 0


def _write(text: str) -> None:
    """One piece of output, through the byte stream.

    A row can carry a patch, and file content need not be text, so the
    spans hold it decoded with `surrogateescape` and this puts it back.
    """
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))


def _patch_bytes(args: argparse.Namespace, ws: pyjj.raw.Workspace, settings: pyjj.raw.UserSettings, repo: pyjj.raw.ReadonlyRepo,
                 entry: pyjj.raw.EvolutionEntry, formats: tuple[str | None, str | None]) -> bytes:
    """What `jj evolog --patch` prints under one version.

    jj compares the version with the ones it was rewritten from, and
    rebases those onto its parents first so an unrelated change to the
    parents stays out of the diff. A squash gives a version more than
    one predecessor, and the first version has none: its description
    and its files then read as added.
    """
    predecessors = [repo.get_commit(pid) for pid in entry.predecessor_ids]
    # jj merges the predecessors' descriptions the way it merges their
    # trees: the descriptions as the sides, an empty string between
    # each pair as the base. One predecessor is the common case and
    # merges to itself; none leaves an empty description, so the whole
    # of this version's description reads as added. Two rarely resolve,
    # and the diff then starts from the conflict itself.
    descriptions = [p.description for p in predecessors]
    if not descriptions:
        before = ""
    elif len(descriptions) == 1:
        before = descriptions[0]
    else:
        before = repo.materialize_merge(
            [b""] * (len(descriptions) - 1),
            [d.encode("utf-8", "surrogateescape") for d in descriptions],
            settings,
        ).decode("utf-8", "surrogateescape")
    files = repo.interdiff_files(predecessors, entry.commit, settings, None)
    return (_description_diff_bytes(args, before, entry.commit.description,
                                    use_color(settings), formats)
            + _diff_files_bytes(args, ws, files, settings, formats))


def _context(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit,
             operation: pyjj.raw.Operation | None) -> dict[str, Any]:
    """What a user's own Jinja template can name."""
    change = _short_id(
        commit.change_id.reverse_hex(),
        repo.shortest_change_id_prefix_len(commit.change_id, settings),
    )
    hidden = commit.is_hidden(repo)
    if hidden:
        offset = commit.change_offset(repo)
        if offset is not None:
            change = f"{change}/{offset}"
    empty_marker = "(empty) " if _is_empty(repo, commit) else ""
    description = commit.description.splitlines()[0] if commit.description else ""
    return {
        "commit": commit,
        "change_id": commit.change_id.reverse_hex(),
        "change_id_short": change,
        "commit_id": commit.id.hex(),
        "commit_id_short": _short_id(
            commit.id.hex(),
            repo.shortest_commit_id_prefix_len(commit.id, settings)),
        "author": commit.author.name or commit.author.email or "",
        "author_name": commit.author.name or "",
        "author_email": commit.author.email or "",
        "datetime": _format_timestamp(commit.committer.timestamp,
                                      century=False),
        "datetime_full": _format_timestamp(commit.committer.timestamp),
        "description": commit.description,
        "subject": description or "(no description set)",
        "description_full": commit.description.strip() or "(no description set)",
        "hidden": hidden,
        "hidden_marker": " (hidden)" if hidden else "",
        "empty": bool(empty_marker),
        "empty_marker": empty_marker,
        "conflict": commit.has_conflict,
        "operation_id": operation.id[:12] if operation is not None else "",
        "operation_description": (operation.description
                                  if operation is not None else ""),
    }
