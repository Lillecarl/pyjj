"""git subcommand: git_init."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import refuse_ignored_working_copy, refuse_past_operation, refuse_no_integrate, command, _operation_args, apply_config_args, print_error
from .clone import report_created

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
    except pyjj.WorkspaceInitError as e:
        print_error(e)
        return 1
    warning = None
    if created.in_worktree:
        warning = ("Warning: Initialized a new colocated jj repo inside a Git worktree.\n"
                   "Hint: To add a workspace to an existing repository, use "
                   "`jj workspace add` instead.")
    return report_created(
        created, f"Initialized repo in {created.workspace.workspace_root}", warning)
