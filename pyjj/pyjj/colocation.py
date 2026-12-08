"""`jj git colocation`, shared by the CLI and `pyjj.Repo`.

A colocated workspace keeps its Git repository at the workspace root, so
Git tools see it; a non-colocated one keeps it in ``.jj/repo/store/git``.
Switching moves that directory and rewrites the pointer jj reads, or, in
a secondary workspace, adds or removes a Git worktree. Both directions
leave the workspace loaded before the move pointing at the old place:
the caller loads it again from what these functions return.
"""

from __future__ import annotations

import errno
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

from . import workspaces as _workspaces
from .session import PyjjError

if TYPE_CHECKING:
    from pyjj_bindings import ReadonlyRepo, UserSettings, Workspace

__all__ = ["ColocationRefused", "Moved", "Status", "disable", "enable", "status"]


class ColocationRefused(PyjjError):
    """The switch cannot be made. `cause` is the filesystem error
    behind it, when there is one."""

    def __init__(self, message: str, cause: OSError | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.cause = cause


@dataclass(frozen=True, slots=True)
class Status:
    """`colocated`; the Git HEAD jj last imported or exported, one entry
    per side of a conflict (`None` for none); and whether colocation can
    be enabled at all -- not when the store is an external Git
    repository."""

    colocated: bool
    git_head: tuple[str | None, ...]
    can_enable: bool


@dataclass(frozen=True, slots=True)
class Moved:
    """The workspace loaded again after a switch. `unlinked` is the Git
    worktree a secondary workspace dropped, if any."""

    workspace: Workspace
    repo: ReadonlyRepo
    unlinked: _workspaces.Unlinked | None = None


def _is_child(workspace: Workspace) -> bool:
    """A secondary workspace: its ``.jj/repo`` is a file naming the main
    repository, not the repository itself."""
    return Path(workspace.workspace_root, ".jj", "repo").is_file()


def status(workspace: Workspace, repo: ReadonlyRepo) -> Status:
    """`jj git colocation status`'s facts."""
    colocated = workspace.is_colocated()
    can_enable = colocated or _is_child(workspace) or Path(
        workspace.repo_path, "store", "git").exists()
    return Status(colocated, tuple(repo.git_head(workspace.workspace_name)), can_enable)


def enable(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings) -> Moved | None:
    """Move the Git repository to the workspace root. `None` when it is
    there already. Raises `ColocationRefused`."""
    if workspace.is_colocated():
        return None
    if workspace.workspace_name not in repo.view():
        raise ColocationRefused("This command requires a working copy")
    root = Path(workspace.workspace_root)
    if _is_child(workspace):
        workspace.create_git_worktree(settings, str(root))
    else:
        store = Path(workspace.repo_path, "store")
        try:
            os.rename(store / "git", root / ".git")
        except OSError as e:
            if e.errno in (errno.EEXIST, errno.ENOTEMPTY):
                raise ColocationRefused("A .git directory already exists in the workspace "
                                        "root. Cannot colocate.") from e
            if e.errno == errno.ENOENT:
                # An external Git repository (`jj git init --git-repo`)
                # is not jj's to move.
                target = (store / (store / "git_target").read_text()).resolve()
                raise ColocationRefused("Cannot colocate a workspace backed by an external "
                                        f"Git repository at {target}") from e
            raise ColocationRefused("Failed to move Git repository from .jj/repo/store/git "
                                    "to workspace root directory.", e) from e
        (store / "git_target").write_text("../../../.git")
        _set_bare(root / ".git", bare=False)
    moved = _load(settings, root)
    _workspaces.ignore_jj_dir(moved.workspace)
    return moved


def disable(workspace: Workspace, settings: UserSettings) -> Moved | None:
    """Move the Git repository back into the store. `None` when it is
    there already. Raises `ColocationRefused`."""
    if not workspace.is_colocated():
        return None
    root = Path(workspace.workspace_root)
    unlinked = None
    if _is_child(workspace):
        unlinked = _workspaces.unlink_worktree(workspace, settings, workspace.workspace_name)
    else:
        store = Path(workspace.repo_path, "store")
        try:
            os.rename(root / ".git", store / "git")
        except OSError as e:
            raise ColocationRefused("Failed to move Git repository to .jj/repo/store/git",
                                    e) from e
        _set_bare(store / "git", bare=True)
        (store / "git_target").write_text("git")
    Path(root, ".jj", ".gitignore").unlink(missing_ok=True)
    moved = _load(settings, root)
    return Moved(moved.workspace, moved.repo, unlinked)


def _set_bare(git_dir: Path, *, bare: bool) -> None:
    subprocess.run(["git", "config", "--file", str(git_dir / "config"),
                    "core.bare", "true" if bare else "false"], check=True)


def _load(settings: UserSettings, root: Path) -> Moved:
    workspace = _bindings.Workspace.load(settings, str(root))
    return Moved(workspace, workspace.load_at_head())
