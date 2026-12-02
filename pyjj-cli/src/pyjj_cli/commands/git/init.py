"""git subcommand: git_init."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _operation_args,
    _start_transaction,
    apply_config_args,
    maybe_add_gitignore,
)
from ..config.paths import config_path, read_config, set_key, write_config

if TYPE_CHECKING:
    import argparse

def git_init(args: argparse.Namespace) -> int:
    """`jj git init` — create a new jj repo backed by Git.

    jj puts the git repo at the workspace root by default, so git tools
    see it too. `git.colocate = false` turns that off, and
    `--no-colocate` turns it off for one repo; `--colocate` only matters
    when the config already turned it off.
    """
    settings = apply_config_args(pyjj.UserSettings())
    if getattr(args, "colocate", False) and getattr(args, "no_colocate", False):
        print("Error: --colocate cannot be used with --no-colocate",
              file=sys.stderr)
        return 2
    git_repo = getattr(args, "git_repo", None)
    if git_repo and getattr(args, "colocate", False):
        print("Error: --colocate cannot be used with --git-repo",
              file=sys.stderr)
        return 2
    colocate = settings.get_bool("git.colocate")
    if colocate is None:
        colocate = True
    if getattr(args, "colocate", False):
        colocate = True
    if getattr(args, "no_colocate", False):
        colocate = False
    # Real `jj git init` creates missing parent directories.
    destination = Path(args.destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    candidate = None
    if git_repo:
        # A path naming the git dir itself wins; otherwise a `.git`
        # inside it does (a working copy); otherwise it is a bare
        # repo as given. Same probing real jj does.
        candidate = (Path.cwd() / git_repo).resolve()
        if candidate.name != ".git" and (candidate / ".git").exists():
            candidate = candidate / ".git"
    elif (destination / ".git").exists():
        if not colocate:
            print("Error: Did not create a jj repo because there is an existing "
                  "Git repo in this directory.\n"
                  "Hint: To create a repo backed by the existing Git repo, run "
                  "`jj git init --colocate` instead.", file=sys.stderr)
            return 1
        candidate = destination / ".git"
    try:
        if candidate is not None:
            ws, repo = pyjj.Workspace.init_external_git(
                settings, str(destination), str(candidate))
            colocated = ws.is_colocated()
            # Import its branches and tags, the way real init does.
            # Not write_tx: init finishes with direct commits.
            tx = _start_transaction(repo, settings)
            tx.git_import_refs()
            tx.rebase_descendants()
            if colocated:
                tx.git_export_refs()
            repo = tx.commit("import git refs")
            if colocated:
                # The snapshot imports git's HEAD, putting `@` on it.
                repo, _stats = pyjj.Workspace.load(settings, str(destination)).snapshot(
                    settings, _operation_args())
            else:
                repo = _check_out_git_head(
                    settings, ws.workspace_name, destination, candidate, repo)
            _set_trunk_alias(candidate, ws)
            if colocated and (destination / ".git").is_file():
                print("Warning: Initialized a new colocated jj repo inside a Git worktree.\n"
                      "Hint: To add a workspace to an existing repository, use "
                      "`jj workspace add` instead.", file=sys.stderr)
        else:
            init = (pyjj.Workspace.init_colocated_git if colocate
                    else pyjj.Workspace.init_internal_git)
            ws, repo = init(settings, str(destination),
                            getattr(args, "object_hash", None))
    except pyjj.WorkspaceInitError as e:
        print(f"Error: {e.message}", file=sys.stderr)
        return 1
    if maybe_add_gitignore(ws):
        return 1

    print(f"Initialized repo in {ws.workspace_root}")
    for ws_name, commit_id in repo.view().items():
        print(f"Working copy ({ws_name}) now at: {commit_id[:12]}")
    return 0


def _set_trunk_alias(git_dir: Path, ws: pyjj.Workspace) -> None:
    """jj's `maybe_set_repository_level_trunk_alias`: the first of
    `upstream` and `origin` that has a `HEAD` decides, and only a HEAD
    naming one of its branches sets `trunk()`."""
    for remote in ("upstream", "origin"):
        ref = f"refs/remotes/{remote}/HEAD"
        exists = subprocess.run(["git", f"--git-dir={git_dir}", "show-ref", "--verify", "-q", ref],
                                capture_output=True)
        if exists.returncode != 0:
            continue
        target = subprocess.run(["git", f"--git-dir={git_dir}", "symbolic-ref", "-q", ref],
                                capture_output=True, text=True).stdout.strip()
        prefix = f"refs/remotes/{remote}/"
        if target.startswith(prefix):
            symbol = f"{_quote_symbol(target[len(prefix):])}@{_quote_symbol(remote)}"
            path = config_path(str(ws.workspace_root), "repo", create=True)
            data = read_config(path)
            set_key(data, 'revset-aliases."trunk()"', symbol)
            write_config(path, data)
            print(f"Setting the revset alias `trunk()` to `{symbol}`.", file=sys.stderr)
        return


def _quote_symbol(name: str) -> str:
    """A name as a revset symbol: bare when jj's grammar allows it."""
    if _BARE_SYMBOL.fullmatch(name):
        return name
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


_BARE_SYMBOL = re.compile(r"[\w*/+-]+(?:\.[\w*/+-]+)*")


def _check_out_git_head(settings: pyjj.UserSettings, workspace_name: str, destination: Path,
                          git_dir: Path, repo: pyjj.ReadonlyRepo):
    """Move a fresh external init onto a child of the git HEAD commit,
    returning the repo to print.

    Real init checks the git HEAD out, so `@` is an empty commit on top
    of whatever the backing repo had checked out, with its files on
    disk -- not the blank root child `init_external_git` leaves. The
    HEAD symref is read with git itself (a bare `rev-parse` fallback
    is skipped: resolving a raw sha to its imported commit has no
    binding, and an unborn or detached HEAD simply keeps the fresh
    working copy, as real init does too).
    """
    head = subprocess.run(
        ["git", f"--git-dir={git_dir}", "symbolic-ref", "-q", "HEAD"],
        capture_output=True, text=True,
    )
    if head.returncode != 0:
        return repo
    ref = head.stdout.strip()
    if not ref.startswith("refs/heads/"):
        return repo
    bookmark = repo.get_bookmark(ref[len("refs/heads/"):])
    if bookmark is None or bookmark.has_conflict or not bookmark.target_ids:
        return repo
    # Not write_tx: init finishes with direct commits and its own checkout.
    tx = _start_transaction(repo, settings)
    builder = tx.new_commit(settings, [bookmark.target_ids[0]])
    child = builder.write(repo)
    tx.edit(workspace_name, child)
    tx.rebase_descendants()
    repo = tx.commit("import git head")
    fresh = pyjj.Workspace.load(settings, str(destination))
    fresh_repo = fresh.load_at_head()
    fresh.check_out(fresh_repo, fresh_repo.get_commit(child.id))
    return fresh.load_at_head()
