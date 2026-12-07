"""git subcommand: git_clone."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    apply_config_args,
    maybe_add_gitignore,
)
from .presets import write_repo_presets

if TYPE_CHECKING:
    import argparse

def clone_destination_for_source(source: str) -> str | None:
    """`clone_destination_for_source` in jj's `git/clone.rs`."""
    destination = source.rstrip("/\\")
    destination = destination.removesuffix(".git").rstrip("/\\")
    return re.split(r"[/\\:]", destination)[-1] or None


def git_clone(args: argparse.Namespace) -> int:
    """`jj git clone <source> [destination]` — clone a Git repo."""
    settings = apply_config_args(pyjj.raw.UserSettings())
    source = args.source
    # Derive destination from source if not provided, like real jj does
    if args.destination:
        dest = Path(args.destination).resolve()
    else:
        base = clone_destination_for_source(source)
        if base is None:
            print("Error: No destination specified and wasn't able to guess it",
                  file=sys.stderr)
            return 1
        dest = (Path.cwd() / base).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    # Check if dest is empty
    if any(dest.iterdir()):
        print(f"Error: destination path exists and is not an empty directory: {dest}", file=sys.stderr)
        return 1
    colocate = getattr(args, "colocate", True)
    remote_name = getattr(args, "remote_name", "origin") or "origin"
    branches = getattr(args, "branches", None)
    tags = getattr(args, "tags", None)
    requested_hash = getattr(args, "object_hash", None)

    def clone(object_hash: str | None) -> tuple[pyjj.raw.Workspace, pyjj.raw.ReadonlyRepo, str | None]:
        return pyjj.raw.Workspace.clone_git(
            settings, source, str(dest), remote_name=remote_name,
            colocate=colocate,
            branches=list(branches or []) or None,
            tags=list(tags or []) or None,
            depth=getattr(args, "depth", None),
            object_hash=object_hash)

    try:
        try:
            ws, repo, trunk = clone(requested_hash)
        except pyjj.GitObjectFormatMismatchError as e:
            if requested_hash is not None:
                print(f"Error: {e.message}\nHint: Remove `--object-hash` to clone "
                      "with the remote's object format.", file=sys.stderr)
                return 1
            # There are only two object formats, so the remote uses the other.
            tried = settings.get_string("git.object-hash") or "sha1"
            remote_hash = "sha256" if tried == "sha1" else "sha1"
            print(f"Remote repository uses the {remote_hash} object format. "
                  "Retrying with it.", file=sys.stderr)
            ws, repo, trunk = clone(remote_hash)
    except (pyjj.WorkspaceInitError, pyjj.JjError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1
    if maybe_add_gitignore(ws):
        return 1
    is_specific = branches is not None or tags is not None
    write_repo_presets(
        ws, remote_name, trunk=trunk,
        fetch_bookmarks=list(branches or []) if is_specific else None,
        fetch_tags=list(tags or []) if is_specific else None,
    )
    print(f"Fetched repo from {source} into {ws.workspace_root}")
    for ws_name, commit_id in repo.view().items():
        print(f"Working copy ({ws_name}) now at: {commit_id[:12]}")
    return 0
