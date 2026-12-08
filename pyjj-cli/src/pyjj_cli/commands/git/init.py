"""git subcommand: git_init."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import _operation_args, apply_config_args
from .clone import report_created

if TYPE_CHECKING:
    import argparse


def git_init(args: argparse.Namespace) -> int:
    """`jj git init` — create a new jj repo backed by Git.

    jj puts the git repo at the workspace root by default, so git tools
    see it too. `git.colocate = false` turns that off, and
    `--no-colocate` turns it off for one repo; `--colocate` only matters
    when the config already turned it off.
    """
    settings = apply_config_args(pyjj.raw.UserSettings())
    if args.colocate and args.no_colocate:
        print("Error: --colocate cannot be used with --no-colocate", file=sys.stderr)
        return 2
    git_repo = getattr(args, "git_repo", None)
    if git_repo and args.colocate:
        print("Error: --colocate cannot be used with --git-repo", file=sys.stderr)
        return 2
    colocate = True if args.colocate else False if args.no_colocate else None
    try:
        created = pyjj.create.init(
            settings, args.destination, colocate=colocate, git_repo=git_repo or None,
            object_hash=getattr(args, "object_hash", None), args=_operation_args())
    except pyjj.create.CreateRefused as e:
        print(f"Error: {e.message}", file=sys.stderr)
        if e.hint:
            print(f"Hint: {e.hint}", file=sys.stderr)
        return 1
    except pyjj.WorkspaceInitError as e:
        print(f"Error: {e.message}", file=sys.stderr)
        return 1
    warning = None
    if created.in_worktree:
        warning = ("Warning: Initialized a new colocated jj repo inside a Git worktree.\n"
                   "Hint: To add a workspace to an existing repository, use "
                   "`jj workspace add` instead.")
    return report_created(
        created, f"Initialized repo in {created.workspace.workspace_root}", warning)
