"""git subcommand: git_clone."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import refuse_past_operation, refuse_no_integrate, command, apply_config_args, print_error

if TYPE_CHECKING:
    import argparse


def report_created(created: pyjj.create.Created, headline: str, warning: str | None = None) -> int:
    """Print what `git init` or `git clone` made, as jj does. Returns
    the exit code."""
    if created.trunk is not None:
        print(f"Setting the revset alias `trunk()` to `{created.trunk}`.", file=sys.stderr)
    if warning is not None:
        print(warning, file=sys.stderr)
    if created.gitignore_error is not None:
        print("Error: Failed to write .jj/.gitignore file", file=sys.stderr)
        print(f"Caused by: {created.gitignore_error}", file=sys.stderr)
        return 1
    print(headline)
    for ws_name, commit_id in created.repo.view().items():
        print(f"Working copy ({ws_name}) now at: {commit_id[:12]}")
    return 0


@command
def git_clone(args: argparse.Namespace) -> int:
    """`jj git clone <source> [destination]` — clone a Git repo."""
    refuse_no_integrate()
    refuse_past_operation(args)
    settings = apply_config_args(pyjj.raw.UserSettings())
    requested_hash = getattr(args, "object_hash", None)
    try:
        created = pyjj.create.clone(
            settings, args.source, args.destination or None,
            remote=getattr(args, "remote_name", None) or "origin",
            colocate=getattr(args, "colocate", True),
            branches=getattr(args, "branches", None),
            tags=getattr(args, "tags", None),
            depth=getattr(args, "depth", None),
            object_hash=requested_hash)
    except pyjj.create.CreateRefused as e:
        print_error(e)
        return 1
    except (pyjj.WorkspaceInitError, pyjj.JjError) as e:
        print_error(e)
        if isinstance(e, pyjj.GitObjectFormatMismatchError) and requested_hash is not None:
            print("Hint: Remove `--object-hash` to clone with the remote's object format.",
                  file=sys.stderr)
        return 1
    if created.retried_hash is not None:
        print(f"Remote repository uses the {created.retried_hash} object format. "
              "Retrying with it.", file=sys.stderr)
    return report_created(
        created, f"Fetched repo from {args.source} into {created.workspace.workspace_root}")
