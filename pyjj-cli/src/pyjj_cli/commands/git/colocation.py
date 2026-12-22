"""git subcommand: git_colocation."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import CommandError, _finish, _start_transaction, read_repo
from ..workspace.workspace_forget import report_unlinked

if TYPE_CHECKING:
    import argparse


def git_colocation(args: argparse.Namespace) -> int:
    """`jj git colocation` — manage colocation status."""
    handler = {"status": _status, "enable": _enable,
               "disable": _disable}[args.colocation_command]
    with read_repo(args) as (settings, ws, repo):
        return handler(settings, ws, repo)


def _status(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> int:
    facts = pyjj.colocation.status(ws, repo)
    if (found := report.current()) is not None:
        found.update({"workspace": ws.workspace_name, "colocated": facts.colocated,
                      "git_head": list(facts.git_head)})
        return 0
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
    pyjj.lifecycle.refuse_read_only(settings)
    try:
        moved = pyjj.colocation.enable(ws, repo, settings)
    except OSError as e:
        raise CommandError("Failed to write .jj/.gitignore file", causes=[str(e)]) from e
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
    pyjj.lifecycle.refuse_read_only(settings)
    moved = pyjj.colocation.disable(ws, settings)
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
