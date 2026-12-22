"""file subcommand: file_annotate."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ...formatter import render_block
from ..common import (
    _cli_paths,
    _commit_context,
    _format_timestamp,
    _resolve_one,
    _resolve_template,
    _short_id_spans,
    read_repo,
    palette_for,
)

if TYPE_CHECKING:
    import argparse

def file_annotate(args: argparse.Namespace) -> int:
    """`jj file annotate` — which commit last touched each line.

    jj puts four columns before the text: the change id, the author's
    email up to the `@` in eight characters, the committer timestamp,
    and the line number. pyjj-cli printed a twelve-character commit id
    and nothing else, which named a commit the reader cannot address --
    a change id is what jj resolves.
    """
    with read_repo(args) as (settings, ws, repo):
        commit = _resolve_one(repo, settings, args.revision)
        found = report.current()
        rows = None if found is None else found.rows("lines")
        template = _resolve_template(settings, ws, args, "file_annotate")
        lines = commit.annotate(repo, _cli_paths(ws, [args.path])[0])
        commits: dict[str, pyjj.raw.Commit] = {}
        palette = palette_for(settings)
        last_key = None
        hunk_count = 0
        for number, ann in enumerate(lines, start=1):
            key = ann.commit_id.hex()
            # jj's `render_file_annotation`: a hunk is a run of lines
            # from one commit.
            first_line_in_hunk = key != last_key
            hunk_count += first_line_in_hunk
            last_key = key
            line = ann.line.removesuffix(b"\n")
            origin = commits.get(key)
            if origin is None:
                origin = commits[key] = repo.get_commit(ann.commit_id)
            if rows is not None or template is not None:
                # A template replaces the four columns, not just their
                # shape, so the commit's own variables come with the
                # line's -- the same names every other listing offers.
                context = _commit_context(repo, settings, origin, [])
                context["line_number"] = number
                context["first_line_in_hunk"] = first_line_in_hunk
                context["hunk_index"] = hunk_count - 1
                context["content"] = line.decode("utf-8", "surrogateescape")
                if rows is not None:
                    rows.add(context)
                elif template is not None:
                    print(template.render(context))
                continue
            local = (origin.author.email or "").split("@")[0][:8]
            stamp = _format_timestamp(origin.committer.timestamp)
            # jj's `templates.file_annotate`: four columns joined by a
            # space, then `: `, then the line. The padding a column
            # needs is written outside that column's own label, so a
            # short email is yellow only where the email is.
            spans = _short_id_spans(
                origin.change_id.reverse_hex(),
                repo.shortest_change_id_prefix_len(origin.change_id, settings),
                "change_id")
            spans = [(text, f"commit {labels}") for text, labels in spans]
            spans += [
                (" ", ""),
                (local, "commit author email local"),
                (" " * (8 - len(local)), ""),
                (" ", ""),
                (stamp, "commit committer timestamp local format"),
                (" ", ""),
                (" " * max(0, 4 - len(str(number))), ""),
                (str(number), "line_number"),
                (": ", ""),
                (line.decode("utf-8", "surrogateescape"), "content"),
            ]
            rendered = render_block([spans], (), palette)
            sys.stdout.flush()
            sys.stdout.buffer.write(
                rendered.encode("utf-8", "surrogateescape") + b"\n")
            sys.stdout.buffer.flush()
        return 0
