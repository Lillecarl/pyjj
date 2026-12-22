"""file subcommand: file_list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import (
    _cli_fileset,
    _resolve_one,
    _resolve_template,
    _ui_path_formatter,
    _warn_unmatched_paths,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

def file_list(args: argparse.Namespace) -> int:
    """`jj file list` — the paths a revision holds.

    jj renders each entry with `templates.file_list`, which prints the
    path and nothing else. `-T` replaces that; pyjj-cli's is a Jinja
    template, and `path` is what it has to work with.
    """
    with read_repo(args) as (settings, ws, repo):
        commit = _resolve_one(repo, settings, args.revision)
        template = _resolve_template(settings, ws, args, "file_list")
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None))
        _warn_unmatched_paths(ws, paths, [commit])
        found = report.current()
        if found is not None:
            rows = found.rows("files")
            for path in sorted(commit.list_files(paths or None)):
                rows.add({"path": path})
            return 0
        # jj prints each path relative to the current directory.
        ui_path = _ui_path_formatter(ws)
        for p in sorted(commit.list_files(paths or None)):
            shown = ui_path(p)
            print(template.render({"path": shown}) if template is not None else shown)
        return 0
