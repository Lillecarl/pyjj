"""git subcommand: git_colocation."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _finish,
    _start_transaction,
    command,
    read_repo,
)
from ..workspace.workspace_forget import report_unlinked

if TYPE_CHECKING:
    import argparse


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_colocation(args: argparse.Namespace) -> int:
    """`jj git colocation` — manage colocation status."""
    sub = getattr(args, "colocation_command", None)
    handler = {"status": _status, "enable": _enable,
               "disable": _disable}.get(sub or "")
    if handler is None:
        print("usage: pyjj git colocation {status,enable,disable}",
              file=sys.stderr)
        return 2
    with read_repo(args) as (settings, ws, repo):
        return handler(settings, ws, repo)


def _status(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> int:
    facts = pyjj.colocation.status(ws, repo)
    state = "currently" if facts.colocated else "currently not"
    print(f"Workspace '{ws.workspace_name}' is {state} colocated with Git.")
    head = ", ".join(h if h is not None else "(none)" for h in facts.git_head)
    print(f"Last imported/exported Git HEAD: {head}")
    if facts.colocated:
        print("Hint: To disable colocation, run: `jj git colocation disable`",
              file=sys.stderr)
    elif not facts.can_enable:
        print("Hint: Colocation cannot be enabled because the workspace is "
              "backed by an external Git repository.", file=sys.stderr)
    else:
        print("Hint: To enable colocation, run: `jj git colocation enable`",
              file=sys.stderr)
    return 0


def _enable(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> int:
    try:
        moved = pyjj.colocation.enable(ws, repo, settings)
    except pyjj.colocation.ColocationRefused as e:
        return _error(e.message, e.cause)
    except OSError as e:
        print("Error: Failed to write .jj/.gitignore file", file=sys.stderr)
        print(f"Caused by: {e}", file=sys.stderr)
        return 1
    if moved is None:
        print("Workspace is already colocated with Git.", file=sys.stderr)
        return 0
    tx = _start_transaction(moved.repo, settings)
    tx.git_reset_head(moved.workspace.workspace_name, str(moved.workspace.workspace_root))
    if tx.has_changes():
        _finish(tx, "set git head to working copy parent", settings, moved.workspace,
                moved.repo)
    print("Workspace successfully converted into a colocated Jujutsu/Git "
          "workspace.", file=sys.stderr)
    return 0


def _disable(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> int:
    try:
        moved = pyjj.colocation.disable(ws, settings)
    except pyjj.colocation.ColocationRefused as e:
        return _error(e.message, e.cause)
    if moved is None:
        print("Workspace is already not colocated with Git.", file=sys.stderr)
        return 0
    if moved.unlinked is not None:
        report_unlinked([moved.unlinked])
    tx = _start_transaction(moved.repo, settings)
    tx.clear_git_head(moved.workspace.workspace_name)
    if tx.has_changes():
        _finish(tx, "remove git head reference", settings, moved.workspace, moved.repo)
    print("Workspace successfully converted into a non-colocated Jujutsu/Git "
          "workspace.", file=sys.stderr)
    return 0


def _error(message: str, cause: OSError | None = None) -> int:
    print(f"Error: {message}", file=sys.stderr)
    if cause is not None:
        print(f"Caused by: {cause.strerror}", file=sys.stderr)
    return 1
