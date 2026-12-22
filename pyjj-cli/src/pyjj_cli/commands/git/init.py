"""git subcommand: git_init."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    PROG,
    _operation_args,
    _relative_path,
    apply_config_args,
    command,
    print_error,
    refuse_ignored_working_copy,
    refuse_no_integrate,
    refuse_past_operation,
    report_git_export,
    report_git_import,
    report_snapshot,
)
from .clone import gitignore_failed, report_checked_out, report_trunk

if TYPE_CHECKING:
    import argparse


@command
def git_init(args: argparse.Namespace) -> int:
    """`jj git init` — create a new jj repo backed by Git.

    jj puts the git repo at the workspace root by default, so git tools
    see it too. `git.colocate = false` turns that off, and
    `--no-colocate` turns it off for one repo; `--colocate` only matters
    when the config already turned it off.
    """
    refuse_no_integrate()
    refuse_ignored_working_copy(args)
    refuse_past_operation(args)
    settings = apply_config_args(pyjj.raw.UserSettings())
    git_repo = getattr(args, "git_repo", None)
    colocate = True if args.colocate else False if args.no_colocate else None
    try:
        created = pyjj.create.init(
            settings, args.destination, colocate=colocate, git_repo=git_repo or None,
            object_hash=getattr(args, "object_hash", None), args=_operation_args())
    except pyjj.create.CreateRefused as e:
        print_error(e)
        if e.hint:
            print(f"Hint: {e.hint}", file=sys.stderr)
        return 1
    if gitignore_failed(created):
        return 1
    _report_backing_repo(settings, created)
    where = _relative_path(Path.cwd(), Path(created.workspace.workspace_root))
    print(f'Initialized repo in "{where}"', file=sys.stderr)
    return 0


def _report_backing_repo(settings: pyjj.raw.UserSettings,
                         created: pyjj.create.Created) -> None:
    """What the existing Git repository brought in, in jj's order."""
    if created.imported is not None:
        report_git_import(created.imported)
    if created.exported is not None:
        report_git_export(created.exported)
    if created.import_recorded:
        print("Done importing changes from the underlying Git repo.", file=sys.stderr)
    if created.snapshot is not None:
        report_snapshot(created.snapshot, created.repo)
    report_trunk(created)
    report_checked_out(settings, created)
    _report_untracked(created.repo)
    if created.in_worktree:
        print("Warning: Initialized a new colocated jj repo inside a Git worktree.\n"
              "Hint: To add a workspace to an existing repository, use "
              f"`{PROG} workspace add` instead.", file=sys.stderr)


def _report_untracked(repo: pyjj.raw.ReadonlyRepo) -> None:
    """jj's `print_trackable_remote_bookmarks`."""
    local = {bookmark.name for bookmark in repo.bookmarks()}
    symbols = [pyjj.ref_names.symbol(ref.name, ref.remote)
               for ref in repo.remote_bookmarks()
               if ref.name in local and not ref.tracked]
    if not symbols:
        return
    print("Hint: The following remote bookmarks aren't associated with the existing "
          "local bookmarks:", file=sys.stderr)
    for symbol in symbols:
        print(f"  {symbol}", file=sys.stderr)
    print("Hint: Run the following command to keep local bookmarks updated on future "
          f"pulls:\n  {PROG} bookmark track {shlex.join(symbols)}", file=sys.stderr)
