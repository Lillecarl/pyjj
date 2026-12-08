"""workspace subcommand: remove."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj
from pyjj import workspaces

from ..common import (
    CommandError,
    command,
    read_repo,
)
from .workspace_forget import report_unlinked

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def snapshot_targets(settings: pyjj.raw.UserSettings,
                     targets: Sequence[workspaces.RemovalTarget]) -> list[pyjj.raw.CommitId]:
    """Snapshot each workspace before its directory goes away, so
    working-copy changes survive as a commit, and say so."""
    heads = []
    for name, commit_id in workspaces.snapshot_for_removal(settings, targets):
        print(f"Snapshot commit created for workspace '{name}': "
              f"{commit_id.hex()[:12]}", file=sys.stderr)
        heads.append(commit_id)
    return heads


def forget_and_delete(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                      names: Sequence[str], roots: Sequence[Path],
                      heads: Sequence[pyjj.raw.CommitId] = ()) -> dict[Path, OSError | None]:
    """Forget `names` in one operation, then delete `roots`. Returns each
    root with the error that kept it, if any."""
    report_unlinked(workspaces.forget(ws, settings, names,
                                      description=workspaces.removal_description(names),
                                      forget_store=True, add_heads=heads))
    return workspaces.delete_roots(roots)


def report_deleted(deleted: dict[Path, OSError | None]) -> None:
    for root, error in deleted.items():
        if error is None:
            print(f"Removed workspace directory \"{root}\".")
        else:
            print(f"Warning: Failed to remove workspace directory "
                  f"\"{root}\".", file=sys.stderr)
            print(f"Error: {error}", file=sys.stderr)


def remove_targets(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                   targets: Sequence[workspaces.RemovalTarget],
                   heads: Sequence[pyjj.raw.CommitId] = ()) -> None:
    report_deleted(forget_and_delete(settings, ws, [target.name for target in targets],
                                     [target.root for target in targets], heads))


def refuse_unwritable_working_copy(args: argparse.Namespace) -> int | None:
    if getattr(args, "ignore_working_copy", False):
        hint = "Don't use --ignore-working-copy."
    elif getattr(args, "at_operation", None) is not None:
        hint = "Don't use --at-op."
    else:
        return None
    print("Error: This command must be able to update the working "
          "copy.", file=sys.stderr)
    print(f"Hint: {hint}", file=sys.stderr)
    return 1


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_remove(args: argparse.Namespace) -> int:
    if (rc := refuse_unwritable_working_copy(args)) is not None:
        return rc
    with read_repo(args) as (settings, ws, repo):
        view = repo.view()
        known = [name for name in getattr(args, "names", []) if name in view]
        for name in getattr(args, "names", []):
            if name not in view:
                print(f"Warning: No such workspace: {name}", file=sys.stderr)
        if not known:
            print("Nothing changed.", file=sys.stderr)
            return 0
        try:
            targets = [workspaces.removal_target(settings, ws, name) for name in known]
        except workspaces.RemoveRefused as e:
            print(f"Error: {e.message}", file=sys.stderr)
            if e.hint is not None:
                print(f"Hint: {e.hint}", file=sys.stderr)
            return 1
        try:
            heads = snapshot_targets(settings, targets)
            remove_targets(settings, ws, targets, heads)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
            return 1
        return 0
