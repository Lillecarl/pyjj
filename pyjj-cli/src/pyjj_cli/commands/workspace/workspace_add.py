"""workspace subcommand: workspace_add."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from . import wscopy
from ..common import (
    CommandError,
    _hook_args,
    _resolve_all,
    _run_hooks,
    command,
    join_message_paragraphs,
    maybe_add_gitignore,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def workspace_add(args: argparse.Namespace) -> int:
    """`jj workspace add DESTINATION` — a second working copy on one repo."""
    with read_repo(args) as (settings, ws, repo):
        dest = str(Path(args.destination).resolve())
        revs = getattr(args, "revisions", None)
        moved_off_wc_parents = False
        if revs:
            revision_ids = [c.id for c in _resolve_all(repo, settings, revs)]
        else:
            revision_ids = _default_parents(repo, settings)
            wc_hex = repo.view().get(ws.workspace_name)
            if wc_hex is not None:
                wc_parents = repo.get_commit(pyjj.raw.CommitId(wc_hex)).parent_ids
                moved_off_wc_parents = (sorted(i.hex() for i in revision_ids)
                                        != sorted(i.hex() for i in wc_parents))
        name = getattr(args, "name", None)
        paragraphs = getattr(args, "messages", None)
        description = join_message_paragraphs(paragraphs) if paragraphs else None
        colocate = _should_colocate(ws, settings, args)
        new_ws, new_repo = ws.add_workspace(
            settings, dest, name=name, revision_ids=revision_ids,
            description=description,
            sparse_patterns=_sparse_patterns(ws, args),
            colocate=colocate)
        if colocate:
            print("Created Git worktree for the new workspace.")
        print(f"Created workspace in \"{os.path.relpath(dest, os.getcwd())}\"")
        if os.sep not in args.destination:
            print(f"Warning: Workspace created inside current directory. "
                  f"If this was unintentional, delete the "
                  f"\"{args.destination}\" directory and run "
                  f"`jj workspace forget {new_ws.workspace_name}` to "
                  f"remove it.", file=sys.stderr)
        if moved_off_wc_parents:
            print("Created working copy on top of `revsets.workspace-add` "
                  "instead of the current working copy's parents.", file=sys.stderr)
            print("Hint: Use `-r @-` to create it on top of the current "
                  "working copy's parents instead.", file=sys.stderr)
        code = maybe_add_gitignore(new_ws)
        if not getattr(args, "no_wscopy", False):
            copied = wscopy.copy(Path(ws.workspace_root), Path(new_ws.workspace_root))
            if copied:
                print(f"Copied from {wscopy.FILE}: {', '.join(copied)}", file=sys.stderr)
        if pyjj.extensions.has_hooks(pyjj.HookPoint.WORKSPACE_ADDED, settings):
            _run_hooks(pyjj.HookPoint.WORKSPACE_ADDED, pyjj.WorkspaceAddedContext(
                settings, new_ws, _hook_args(), source_root=Path(ws.workspace_root)),
                written=True)
        return code


def _default_parents(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings) -> list[pyjj.raw.CommitId]:
    """`revsets.workspace-add`, resolved the way jj's
    `resolve_some_revsets` does: an empty set or a missing `@` fails."""
    expression = settings.get_string("revsets.workspace-add") or "heads(::@ & immutable())"
    hint = "Hint: Use `--revision` to specify parent revisions."
    try:
        commits = repo.revset(settings, expression)
    except pyjj.JjError as e:
        raise CommandError(f"{getattr(e, 'message', e)}\n{hint}") from e
    if not commits:
        raise CommandError(
            f"Revset `{expression}` didn't resolve to any revisions\n{hint}")
    return [c.id for c in commits]


def _should_colocate(ws: pyjj.raw.Workspace, settings: pyjj.raw.UserSettings, args: argparse.Namespace) -> bool:
    """Whether the new workspace gets a Git worktree, mirroring
    `cli/src/commands/workspace/add.rs`: `--colocate` forces one,
    `--no-colocate` refuses one, and otherwise a worktree is created
    when the current workspace is itself colocated and `git.colocate`
    (which defaults to true) says so."""
    if getattr(args, "colocate", False):
        return True
    if getattr(args, "no_colocate", False):
        return False
    if not ws.is_colocated():
        return False
    # `git.colocate` defaults to true when unset.
    return settings.get_bool("git.colocate") != False


def _sparse_patterns(ws: pyjj.raw.Workspace, args: argparse.Namespace) -> list[str] | None:
    """What the new workspace's sparse patterns start as. `None` is
    `copy`, the binding's default as it is jj's; `[""]` is everything."""
    choice = getattr(args, "sparse_patterns", "copy")
    if choice == "empty":
        return []
    if choice == "full":
        return [""]
    return None
