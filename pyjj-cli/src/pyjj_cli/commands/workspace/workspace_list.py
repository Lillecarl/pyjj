"""workspace subcommand: workspace_list."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ...formatter import render_block
from ..common import (
    _commit_context,
    _commit_summary_spans,
    _resolve_template,
    _summary_bookmarks,
    read_repo,
    palette_for,
)

if TYPE_CHECKING:
    import argparse

def workspace_list(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, repo):
        view = repo.view()
        bookmarks = _summary_bookmarks(repo)
        found = report.current()
        rows = None if found is None else found.rows("workspaces")
        template = _resolve_template(settings, ws, args, "workspace_list")
        for name, commit_id in sorted(view.items()):
            commit = repo.get_commit(pyjj.raw.CommitId(commit_id))
            refs = bookmarks.get(commit_id, [])
            if rows is not None:
                root = ws.workspace_path(name)
                rows.add({
                    **_commit_context(repo, settings, commit, refs),
                    "name": name,
                    "root": None if root is None else os.path.normpath(root),
                    "is_current": name == ws.workspace_name,
                })
                continue
            if template is not None:
                context = _commit_context(repo, settings, commit, refs)
                context["name"] = name
                print(template.render(context))
                continue
            # Since jj 0.46 the template labels each row `workspace`,
            # with the name and root beneath it (`workspace name`,
            # `workspace root relative`) -- the debug golden carries the
            # whole stacks.
            # `label(if(current_workspace, "current_workspace"), ...)`
            # wraps the whole row of the workspace running the command.
            row = "workspace"
            if name == ws.workspace_name:
                row = "workspace current_workspace"
            under = f"{row} target"
            if commit_id == view.get(ws.workspace_name):
                under = f"{row} working_copy target"
            # jj prints the workspace's root path, relative to where
            # the command runs, between the name and the summary --
            # `if(root, root.relative())` in the default template. The
            # workspace running the command shows `.`.
            current = " (current)" if name == ws.workspace_name else ""
            spans = [(pyjj.ref_names.symbol(name), f"{row} name"), (f"{current}: ", row)]
            rel = ws.workspace_path(name)
            if rel is not None:
                # `workspace_path()` is already absolute; show it
                # relative to where the command runs.
                root = os.path.relpath(os.path.normpath(rel), os.getcwd())
                spans += [(root, f"{row} root relative"), (" ", row)]
            spans += [(text, f"{under} {labels}".strip()) for text, labels
                      in _commit_summary_spans(repo, settings, commit, refs)]
            print(render_block([spans], "workspace_list",
                               palette_for(settings)))
        return 0
