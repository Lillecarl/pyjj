"""history subcommand: log — backed by log_graph, drawn by jj's renderer.

The rows are labelled spans, so the palette decides the colours rather
than a table of one escape sequence per field. jj's colours compose
along the label stack -- a change id's prefix is one colour, and the
same field under the working copy is another, with the row bold -- and
a per-field table cannot say that.

pyjj-cli's own default row diverges from jj's on purpose: the author's
name instead of an email, and a timestamp without the century. It is
the same fields in the same shape otherwise, so `-T builtin_log_compact`
prints exactly what `jj log -T builtin_log_compact` prints.
"""

from __future__ import annotations

import datetime
import sys
from typing import TYPE_CHECKING

from pyjj.graph_dot import render_dot
from pyjj.graph_layout import reverse_graph

import pyjj

from ...formatter import Line, render_block, separate
from ..common import (
    CommandError,
    _cli_paths,
    _commit_body_spans,
    _commit_glyph,
    _commit_header_spans,
    _commit_kind,
    _commit_root_spans,
    _diff_base,
    _diff_bytes,
    _diff_formats_for_log,
    _dot_preamble,
    _immutable_ids,
    _is_empty,
    _pyjj_template,
    _render_or_error,
    _resolve_template,
    _short_id,
    _short_id_spans,
    command,
    conflicting_flags,
    dot_attribute,
    read_repo,
    remote_state,
    unpushed,
    use_color,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Mapping, Sequence

    from ..common import RemoteState

# jj's own builtin template names. `builtin_log_compact` builds its
# spans directly, because a Jinja render carries no labels and a label
# is what decides a colour. The other two still map to Jinja, so they
# print jj's fields in jj's order but without its colours.
_COMPACT = "builtin_log_compact"
_BUILTINS = {
    "builtin_log_compact_full_description":
        "{{ change_id_short }} {{ author_email }} {{ datetime_full }} "
        "{{ commit_id_short }}\n{{ description_full }}",
    "builtin_log_oneline": "{{ change_id_short }} {{ subject }}",
}


# What `jj log --count` refuses to be combined with: every flag that
# shapes a row, and `--count` prints no rows.
_COUNT_CONFLICTS = (
    "--patch", "--summary", "--stat", "--name-only", "--types", "--git",
    "--color-words", "--context", "--ignore-all-space",
    "--ignore-space-change", "--no-graph", "--reversed", "--template",
    "--dot",
)

# `--dot` prints the whole DAG as one graph, so a flag that shapes the
# drawing or the row order has nothing to act on. `--template` does:
# it decides the node labels.
_DOT_CONFLICTS = (
    "--no-graph", "--reversed", "--patch", "--summary", "--stat",
    "--name-only", "--types", "--git", "--color-words",
)

# What `--dot-fields` can name, in the order the attributes are
# written. Every name but `files` and `diff` comes from the same
# context a `-T` template sees, so the two flags share one vocabulary.
_DOT_CATALOGUE = (
    "change_id", "change_id_short", "commit_id", "commit_id_short",
    "author", "author_name", "author_email",
    "datetime", "datetime_full",
    "subject", "description", "description_full",
    "bookmarks", "remote_bookmarks", "unpushed_bookmarks",
    "is_wc", "is_current_wc", "is_root",
    "files", "diff",
)

# `files` and `diff` each cost a tree comparison per row, and a diff
# attribute can be larger than the rest of the graph, so neither is
# emitted until it is named.
_DOT_DEFAULT = ("change_id", "commit_id", "author", "datetime",
                "subject", "bookmarks", "unpushed_bookmarks")


def _log_revset(settings: pyjj.raw.UserSettings, revisions: str | None, paths: Sequence[str] | None) -> str:
    """Which commits `jj log` walks, given what was asked for.

    The configured `revsets.log` applies only when neither a revision
    nor a path is named. A path alone means every commit, narrowed to
    the ones that touch it -- jj adds that as a filter on the revset,
    not as a filter on the rows, so the graph elides what it leaves out
    instead of dropping it silently.
    """
    if revisions:
        expression = revisions
    elif paths:
        expression = "all()"
    else:
        expression = settings.get_string("revsets.log") or "all()"
    if not paths:
        return expression
    matching = " | ".join(f"files({_fileset_literal(path)})"
                          for path in paths)
    return f"({expression}) & ({matching})"


def _fileset_literal(path: str) -> str:
    """One path as a string literal in jj's fileset language.

    pyjj-cli reads a path argument as a path and not as a fileset
    expression -- every other command matches them by prefix -- so the
    text goes in quoted rather than parsed.
    """
    escaped = path.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _dot_keys(
    repo: pyjj.raw.ReadonlyRepo,
    items: Sequence[tuple[str, Sequence[tuple[str, str]]]],
    by_id: Mapping[str, pyjj.raw.GraphNode],
) -> dict[str, str]:
    """`{commit hex: change id}` for every node the graph names.

    A commit id is a content hash, so a rewrite replaces it, and the
    old one still *resolves* -- to the obsolete predecessor, silently.
    A change id survives the rewrite, which is what a graph meant to be
    read back after one has to be keyed on.

    An edge target outside the rows has no node of its own to read the
    change id from, so it costs a lookup.

    A divergent change names more than one commit, so it cannot key a
    node: DOT merges two nodes of the same name and one commit would
    vanish from the graph without a word. jj refuses to resolve such an
    id too (`Change ID ... is divergent`), so this refuses to write it.
    """
    keys: dict[str, str] = {}
    for hex_id, parents in items:
        keys[hex_id] = by_id[hex_id].commit.change_id.reverse_hex()
        for target, _edge_type in parents:
            if target not in keys and target not in by_id:
                keys[target] = repo.get_commit(
                    pyjj.raw.CommitId(target)).change_id.reverse_hex()

    by_change: dict[str, list[str]] = {}
    for hex_id, change in keys.items():
        by_change.setdefault(change, []).append(hex_id)
    divergent = {change: hexes for change, hexes in by_change.items()
                 if len(hexes) > 1}
    if divergent:
        change, hexes = sorted(divergent.items())[0]
        raise CommandError(
            f"change {change[:12]} is divergent: it names "
            f"{len(hexes)} commits ({', '.join(sorted(h[:12] for h in hexes))})"
            ", so it cannot name a node. Use --dot-key commit_id, or "
            "narrow the revset")
    return keys


def _rekey(
    items: Sequence[tuple[str, Sequence[tuple[str, str]]]],
    keys: Mapping[str, str],
) -> list[tuple[str, list[tuple[str, str]]]]:
    return [(keys[hex_id], [(keys[target], edge_type)
                            for target, edge_type in parents])
            for hex_id, parents in items]


def _dot_attributes(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, args: argparse.Namespace, ws: pyjj.raw.Workspace, commit: pyjj.raw.Commit, context: Mapping[str, object], fields: Iterable[str], paths: Sequence[str] | None,
                    names: Sequence[str], remotes: RemoteState):
    """One row's selected fields, as DOT node attributes.

    Four fields are not in the template context. `files` and `diff`
    each need the tree comparison a row does not otherwise do, so they
    are computed only when named; the diff is git format rather than
    jj's colour-words default, which exists for a terminal and not for
    a reader parsing attributes. The two bookmark fields need the
    remote refs, which a row never reads.
    """
    attributes: dict[str, str] = {}
    base = None
    for field in fields:
        if field == "remote_bookmarks":
            attributes[field] = dot_attribute(
                [f"{name}@{entry['remote']}" for name in names
                 for entry in remotes.get(name, [])
                 if entry["remote"] != "git"])
        elif field == "unpushed_bookmarks":
            attributes[field] = dot_attribute(
                [name for name in names if unpushed(remotes, name)])
        elif field == "files":
            base = base or _diff_base(repo, settings, commit)
            attributes[field] = dot_attribute(
                [entry.path for entry in base.diff(commit)])
        elif field == "diff":
            base = base or _diff_base(repo, settings, commit)
            attributes[field] = _diff_bytes(
                args, ws, settings, base, commit, paths, (None, "git"),
            ).decode("utf-8", "surrogateescape")
        else:
            attributes[field] = dot_attribute(context[field])
    return attributes


def _write(text: str) -> None:
    """One piece of output, through the byte stream.

    A row can carry a patch, and file content need not be text, so the
    spans hold it decoded with `surrogateescape` and this puts it back.
    """
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))


def _local(timestamp: pyjj.raw.Timestamp, fmt: str) -> str:
    """A timestamp in the zone it was stamped in."""
    tz = datetime.timezone(
        datetime.timedelta(minutes=timestamp.tz_offset_minutes))
    return datetime.datetime.fromtimestamp(
        timestamp.millis_since_epoch / 1000, tz=tz).strftime(fmt)


def _spans_millennia(nodes: Iterable[pyjj.raw.GraphNode]) -> bool:
    """Whether two rows sit in different millennia.

    The default row prints a two-digit year, which reads as `26` for
    2026. That is only ambiguous when the rows straddle a millennium,
    and the root commit does not count: its epoch stamp is synthetic
    and would force four digits forever.
    """
    years = [_local(node.commit.author.timestamp, "%Y") for node in nodes
             if node.commit.parent_ids]
    if not years:
        return False
    return (min(years)[:1]) != (max(years)[:1])


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def log(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, repo):
        # Repo-relative: the revset binding reads a fileset from the root.
        paths = _cli_paths(ws, getattr(args, "filesets", None)) or None
        revset_expr = _log_revset(settings, getattr(args, "revisions", None),
                                  paths)

        limit = getattr(args, "limit", None)
        if limit == 0:
            limit = None

        pre = _dot_preamble(args, _DOT_CONFLICTS, _DOT_DEFAULT, _DOT_CATALOGUE)
        if pre is None:
            return 2
        dot, dot_fields = pre
        if not dot and getattr(args, "dot_key", "commit_id") != "commit_id":
            print("Error: --dot-key requires --dot", file=sys.stderr)
            return 2

        if getattr(args, "count", False):
            # jj makes `--count` exclusive with everything that shapes the
            # rows, since it prints no rows at all. clap says so in one
            # attribute; argparse cannot, so the check lives here.
            conflicting = conflicting_flags(args, _COUNT_CONFLICTS)
            if conflicting:
                print(f"Error: --count cannot be used with {conflicting[0]}",
                      file=sys.stderr)
                return 2
            try:
                found = repo.revset(settings, revset_expr)
            except pyjj.JjError as e:
                print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
                return 1
            print(len(found) if limit is None else min(len(found), limit))
            return 0

        try:
            nodes = repo.log_graph(settings, revset_expr, limit=limit)
        except pyjj.JjError as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1

        view = repo.view()
        # jj's `current_working_copy` asks about this workspace alone, which
        # is what makes a row bold. Another workspace's commit is named in
        # the row instead, and only when there is more than one.
        current_wc = view.get(ws.workspace_name)
        wc_ids: set[str] = {current_wc} if current_wc else set()
        all_wc_ids = set(view.values())
        names_by_hex = {hex_id: name for name, hex_id in view.items()}
        many_workspaces = len(view) > 1

        bookmarks_by_commit: dict[str, list[str]] = {}
        for bookmark in repo.bookmarks():
            for target in bookmark.target_ids:
                bookmarks_by_commit.setdefault(target.hex(), []).append(
                    bookmark.name)
        immutable = _immutable_ids(repo, settings,
                                  [node.commit for node in nodes])

        # `--reversed` walks the same DAG the other way: each commit's
        # parents become its children and the order flips, which is what
        # jj's own `reverse_graph` does. Reversing the drawn rows instead
        # would leave a merge's fork pointing the wrong way.
        by_id = {node.commit.id.hex(): node for node in nodes}
        items = [
            (node.commit.id.hex(),
             [(edge.target.hex(), edge.edge_type) for edge in node.edges])
            for node in nodes
        ]
        if getattr(args, "reversed", False):
            items = reverse_graph(items)

        no_graph = getattr(args, "no_graph", False)
        # `jj log` prints a row and nothing else unless a flag asks for a
        # diff, so this pair may name no format at all.
        formats = _diff_formats_for_log(args, getattr(args, "patch", False))
        with_diff = formats != (None, None)
        coloured = use_color(settings)

        given = (getattr(args, "template", None)
                 or _pyjj_template(settings, "log", cwd=ws.workspace_root))
        builtin = given == _COMPACT
        jinja_template = (None if builtin or not given
                          else _resolve_template(settings, ws, args, "log",
                                                 _BUILTINS))
        short_year = not _spans_millennia(nodes)

        renderer = None if (no_graph or dot) else pyjj.raw.GraphRenderer()
        dot_labels: dict[str, str] = {}
        dot_attrs: dict[str, dict[str, str]] = {}
        # One pass over the remote refs, not one per row.
        dot_remotes = (remote_state(repo) if {"remote_bookmarks",
                                              "unpushed_bookmarks"}
                       & set(dot_fields) else {})
        sys.stdout.flush()
        for hex_id, edges in items:
            commit = by_id[hex_id].commit
            root = not commit.parent_ids
            kind = _commit_kind(repo, commit, wc_ids, immutable)
            names = sorted(bookmarks_by_commit.get(hex_id, []))

            if dot_fields:
                dot_attrs[hex_id] = _dot_attributes(
                    repo, settings, args, ws, commit,
                    _context(repo, settings, commit, names, short_year,
                             hex_id in all_wc_ids, hex_id in wc_ids),
                    dot_fields, paths, names, dot_remotes)

            def emit(lines: Sequence[Line], indent: bool = True) -> None:
                """One row, buffered: renderdag takes a finished string.

                jj writes the patch into the same buffer as the row, so the
                graph column runs down beside the diff. File content is
                bytes and need not be text, so the row goes out through
                `stdout.buffer` once it carries a diff.
                """
                text = render_block(lines, "log commit", coloured and not dot)
                if dot:
                    dot_labels[hex_id] = text
                    return
                patch = ""
                if with_diff:
                    patch = _diff_bytes(
                        args, ws, settings, _diff_base(repo, settings, commit),
                        commit, paths, formats,
                    ).decode("utf-8", "surrogateescape")
                if no_graph or renderer is None:
                    head, _, rest = text.partition("\n")
                    out = head + "\n"
                    for line in rest.splitlines():
                        out += f"  {line}\n" if indent else f"{line}\n"
                    _write(out + patch)
                    return
                glyph = render_block([[(_commit_glyph(kind), kind)]],
                                     "log commit node", coloured)
                # renderdag drops a trailing newline, so the row reads the
                # same with a patch under it as jj's own buffer does.
                _write(renderer.next_row(hex_id, edges, glyph,
                                         f"{text}\n{patch}" if patch else text))

            if jinja_template is not None:
                rendered = _render_or_error(jinja_template, _context(
                    repo, settings, commit, names, short_year,
                    hex_id in all_wc_ids, hex_id in wc_ids))
                if rendered is None:
                    return 1
                # A template is the whole row, exactly like `jj log -T`:
                # no indent under `--no-graph` either, or a message read
                # back for `describe` gains two spaces per body line.
                emit([Line([(line, "")], kind)
                      for line in rendered.splitlines() or [""]], indent=False)
            elif builtin:
                # jj names another workspace's working copy in the row, and
                # only when the repository has more than one.
                workspaces: list[str] = ([f"{names_by_hex[hex_id]}@"]
                                         if many_workspaces and hex_id in all_wc_ids else [])
                if root:
                    emit([Line(_commit_root_spans(repo, settings, commit),
                               "immutable")], indent=False)
                else:
                    emit([Line(_commit_header_spans(repo, settings, commit,
                                                    bookmarks=names,
                                                    working_copies=workspaces),
                               kind),
                          Line(_commit_body_spans(repo, settings, commit), kind)],
                         indent=False)
            else:
                # pyjj-cli names the workspace on any working-copy row,
                # whether or not the repository has a second one.
                own = names + ([f"{names_by_hex[hex_id]}@"]
                               if hex_id in all_wc_ids else [])
                emit(_default_lines(repo, settings, commit, kind, sorted(own),
                                    root, short_year))

        if dot:
            if getattr(args, "dot_key", "commit_id") == "change_id":
                try:
                    keys = _dot_keys(repo, items, by_id)
                except CommandError as e:
                    sys.stdout.buffer.flush()
                    print(f"Error: {e}", file=sys.stderr)
                    return 1
                _write(render_dot(
                    _rekey(items, keys),
                    {keys[hex_id]: text for hex_id, text in dot_labels.items()},
                    attributes={keys[hex_id]: attrs
                                for hex_id, attrs in dot_attrs.items()}))
            else:
                _write(render_dot(items, dot_labels, attributes=dot_attrs))
        sys.stdout.buffer.flush()
        return 0


def _default_lines(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, kind: str, names: Sequence[str], root: bool,
                   short_year: bool) -> list[Line]:
    """pyjj-cli's own row: the author's name, and a two-digit year.

    The fields are jj's, so the labels are jj's too and the palette
    colours them the same way. The order is this project's: the two ids
    together, then who and when.
    """
    change = _short_id_spans(
        commit.change_id.reverse_hex(),
        repo.shortest_change_id_prefix_len(commit.change_id, settings),
        "change_id")
    ids = _short_id_spans(
        commit.id.hex(),
        repo.shortest_commit_id_prefix_len(commit.id, settings),
        "commit_id")
    refs = [[(name, "bookmarks name")] for name in names]
    if root:
        # The root commit has no author and no timestamp worth
        # printing: the epoch reads as a 1970 commit nobody made.
        return [Line(separate([change, [("root()", "root")], ids, *refs]),
                     "immutable")]

    author = commit.author.name or commit.author.email or ""
    stamp = _local(commit.author.timestamp,
                   "%y-%m-%d %H:%M" if short_year else "%Y-%m-%d %H:%M")
    first_line = (commit.description.splitlines()[0]
                  if commit.description else "")
    # What `jj log` prints after a conflicted row, under the palette's
    # own `conflict` style: without it a `grep -i conflict` over `log`
    # output finds nothing on conflicted commits.
    marker = [[("conflict", "conflict")]] if commit.has_conflict else []
    return [
        Line(separate([change, ids, *refs, [(author, "author")],
                       [(stamp, "author timestamp local format")],
                       *marker]), kind),
        Line([(first_line, "description first_line")] if first_line
             else [("(no description set)", "description placeholder")],
             kind),
    ]


def _context(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, names: Sequence[str], short_year: bool, is_wc: bool,
             is_current_wc: bool) -> dict[str, object]:
    """What a user's own Jinja template can name.

    `templates set` validates against this set of names, so a name that
    goes away here breaks a template a user already saved. The
    `_display` names once carried escape sequences of their own; the
    formatter colours a row now, so they are the plain text.
    """
    change = _short_id(
        commit.change_id.reverse_hex(),
        repo.shortest_change_id_prefix_len(commit.change_id, settings))
    commit_id = _short_id(
        commit.id.hex(),
        repo.shortest_commit_id_prefix_len(commit.id, settings))
    first_line = (commit.description.splitlines()[0]
                  if commit.description else "")
    fmt = "%y-%m-%d %H:%M" if short_year else "%Y-%m-%d %H:%M"
    return {
        "commit": commit,
        "change_id": commit.change_id.reverse_hex(),
        "commit_id": commit.id.hex(),
        "change_id_short": change,
        "commit_id_short": commit_id,
        "change_id_short_raw": commit.change_id.reverse_hex()[:8],
        "commit_id_short_raw": commit.id.hex()[:8],
        "author": commit.author.name or commit.author.email or "",
        "author_name": commit.author.name or "",
        "author_email": commit.author.email or "",
        "author_display": commit.author.name or commit.author.email or "",
        "description": commit.description,
        "subject": first_line or "(no description set)",
        "description_full": commit.description.strip() or "(no description set)",
        "description_display": first_line or "(no description set)",
        "bookmarks": names,
        "bookmarks_str": " ".join(names),
        "bookmarks_display": " ".join(names),
        "datetime": _local(commit.author.timestamp, fmt),
        "datetime_display": _local(commit.author.timestamp, fmt),
        "datetime_full": _local(commit.committer.timestamp,
                                "%Y-%m-%d %H:%M:%S"),
        "is_wc": is_wc,
        "is_current_wc": is_current_wc,
        "is_root": not commit.parent_ids,
        "conflict": commit.has_conflict,
        "empty": _is_empty(repo, commit),
    }
