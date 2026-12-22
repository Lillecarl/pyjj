"""git subcommand: git_clone."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    Status,
    _operation_args,
    _report_working_copy,
    _wc_commit,
    apply_config_args,
    command,
    print_error,
    refuse_no_integrate,
    refuse_past_operation,
    report_fetched,
    report_git_message,
)

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


def report_checked_out(settings: pyjj.raw.UserSettings, created: pyjj.create.Created) -> None:
    """Where `@` starts, when it moved onto a branch."""
    if created.checkout is None:
        return
    workspace, repo = created.workspace, created.repo
    _report_working_copy(settings, workspace, repo, _wc_commit(repo, workspace),
                         created.checkout)


def report_trunk(created: pyjj.create.Created) -> None:
    if created.trunk is not None:
        print(f"Setting the revset alias `trunk()` to `{created.trunk}`.", file=sys.stderr)


def gitignore_failed(created: pyjj.create.Created) -> bool:
    if created.gitignore_error is None:
        return False
    print("Error: Failed to write .jj/.gitignore file", file=sys.stderr)
    print(f"Caused by: {created.gitignore_error}", file=sys.stderr)
    return True


def _report_attempt(root: Path, retried_hash: pyjj.create.ObjectHash | None) -> None:
    if retried_hash is not None:
        print(f"Remote repository uses the {retried_hash} object format. "
              "Retrying with it.", file=sys.stderr)
    print(f'Fetching into new repo in "{root}"', file=sys.stderr)


@command(catch=(pyjj.create.CreateRefused,))
def git_clone(args: argparse.Namespace) -> int:
    """`jj git clone <source> [destination]` — clone a Git repo."""
    refuse_no_integrate()
    refuse_past_operation(args)
    settings = apply_config_args(pyjj.raw.UserSettings())
    try:
        created = pyjj.create.clone(
            settings, args.source, args.destination or None,
            remote=args.remote_name or "origin", colocate=args.colocate,
            branches=args.branches, tags=args.tags, depth=args.depth,
            object_hash=args.object_hash, args=_operation_args(),
            on_attempt=_report_attempt, on_message=report_git_message)
    except pyjj.GitObjectFormatMismatchError as e:
        print_error(e)
        if args.object_hash is not None:
            print("Hint: Remove `--object-hash` to clone with the remote's object format.",
                  file=sys.stderr)
        return 1
    if created.missing_branches:
        print("Warning: No matching branches found on remote: "
              f"{pyjj.ref_names.symbols(created.missing_branches)}", file=sys.stderr)
    if created.imported is not None:
        report_fetched(Status(created.repo, settings), created.imported)
    if not created.import_recorded:
        print("Nothing changed.", file=sys.stderr)
    if gitignore_failed(created):
        return 1
    report_trunk(created)
    report_checked_out(settings, created)
    return 0
