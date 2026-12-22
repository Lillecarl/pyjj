"""workspace subcommand: workspace_add."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj
from pyjj import workspaces, wscopy

from ..common import (
    check_working_copy_writable,
    CommandError,
    _hook_args,
    _report_working_copy,
    _resolve_some,
    _run_hooks,
    _wc_commit,
    command,
    join_message_paragraphs,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_add(args: argparse.Namespace) -> int:
    """`jj workspace add DESTINATION` — a second working copy on one repo."""
    check_working_copy_writable(args, past_operation=True)
    with read_repo(args) as (settings, ws, repo):
        dest = Path(args.destination).resolve()
        revs = getattr(args, "revisions", None)
        revision_ids = [c.id for c in _resolve_some(repo, settings, revs)] if revs else None
        paragraphs = getattr(args, "messages", None)
        colocate = (True if getattr(args, "colocate", False)
                    else False if getattr(args, "no_colocate", False) else None)
        try:
            added = workspaces.add(
                ws, repo, settings, dest, name=getattr(args, "name", None),
                revision_ids=revision_ids,
                description=join_message_paragraphs(paragraphs) if paragraphs else None,
                sparse=getattr(args, "sparse_patterns", "copy"), colocate=colocate,
                copy_files=not getattr(args, "no_wscopy", False))
        except workspaces.NoDefaultParents as e:
            raise CommandError(str(e), hints=[
                "Use `--revision` to specify parent revisions."]) from e
        new_ws = added.workspace
        if added.colocated:
            print("Created Git worktree for the new workspace.", file=sys.stderr)
        print(f"Created workspace in \"{os.path.relpath(dest, os.getcwd())}\"",
              file=sys.stderr)
        if os.sep not in args.destination:
            print(f"Warning: Workspace created inside current directory. "
                  f"If this was unintentional, delete the "
                  f"\"{args.destination}\" directory and run "
                  f"`jj workspace forget {new_ws.workspace_name}` to "
                  f"remove it.", file=sys.stderr)
        if added.moved_off_wc_parents:
            print("Created working copy on top of `revsets.workspace-add` "
                  "instead of the current working copy's parents.", file=sys.stderr)
            print("Hint: Use `-r @-` to create it on top of the current "
                  "working copy's parents instead.", file=sys.stderr)
        checked_out = _wc_commit(added.repo, new_ws)
        _report_working_copy(settings, new_ws, added.repo, checked_out, added.checkout)
        code = 0
        if added.gitignore_error is not None:
            print("Error: Failed to write .jj/.gitignore file", file=sys.stderr)
            print(f"Caused by: {added.gitignore_error}", file=sys.stderr)
            code = 1
        if added.copied:
            print(f"Copied from {wscopy.FILE}: {', '.join(added.copied)}", file=sys.stderr)
        if pyjj.extensions.has_hooks(pyjj.HookPoint.WORKSPACE_ADDED, settings):
            _run_hooks(pyjj.HookPoint.WORKSPACE_ADDED, pyjj.WorkspaceAddedContext(
                settings, new_ws, _hook_args(), source_root=Path(ws.workspace_root)),
                written=True)
        return code
