"""workspace subcommand: workspace_list."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ...formatter import render_block
from ..common import (
    _ago,
    _commit_context,
    _commit_summary_spans,
    _format_timestamp,
    _resolve_template,
    _summary_bookmarks,
    read_repo,
    palette_for,
)

if TYPE_CHECKING:
    import argparse

def _facts(status: pyjj.workspace_status.Status) -> dict[str, object]:
    """What a template and a JSON record have beside the commit's fields."""
    owner = status.owner
    return {
        "behind": status.behind,
        "changed": _format_timestamp(status.changed),
        "owner": None if owner is None else {
            "name": owner.name, "session": owner.session, "running": owner.running},
    }


def _note(status: pyjj.workspace_status.Status) -> str:
    """The end of a row, pyjj's own. Empty in a repository without a
    trunk, where nothing can be behind and the row is jj's."""
    if status.trunk is None:
        return ""
    parts = [f"changed {_ago(status.changed.millis_since_epoch)}"]
    if status.behind:
        parts.insert(0, f"{status.behind} behind {status.trunk}")
    if status.owner is not None:
        ended = " (ended)" if status.owner.running is False else ""
        parts.append(f"owner {status.owner.name}{ended}")
    return f" [{', '.join(parts)}]"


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
            status = pyjj.workspace_status.read(ws, repo, settings, name)
            if rows is not None:
                root = ws.workspace_path(name)
                rows.add({
                    **_commit_context(repo, settings, commit, refs),
                    "name": name,
                    "root": None if root is None else os.path.normpath(root),
                    "is_current": name == ws.workspace_name,
                    **_facts(status),
                })
                continue
            if template is not None:
                context = _commit_context(repo, settings, commit, refs)
                context["name"] = name
                context |= _facts(status)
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
            spans.append((_note(status), row))
            print(render_block([spans], "workspace_list",
                               palette_for(settings)))
        return 0
