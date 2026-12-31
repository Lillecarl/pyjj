"""What `jj workspace add`, `forget`, `remove` and `update-stale`
decide, shared by `pyjj workspace`, `pyjj sparse` and `Repo`.

`add` makes the workspace, ignores `.jj` in a Git worktree and copies
what `.wscopy` names. `forget` drops workspaces and the Git worktrees
behind them, and `removal_target` is `remove`'s refusals. Each returns
facts and prints nothing: the CLI words them as jj does, and `Repo`
hands them back as values or warnings. Neither runs the
``workspace_added`` hooks here, because each reports a hook's refusal
its own way.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import pyjj_bindings as _bindings

from . import lifecycle, workspace_owner, wscopy
from .errors import PyjjError
from .ref_names import symbol

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from pyjj_bindings import (
        CheckoutStats,
        Commit,
        CommitId,
        ReadonlyRepo,
        UserSettings,
        Workspace,
    )

#: `revsets.workspace-add`'s default in jj's bundled config.
DEFAULT_PARENTS: Final = "heads(::@ & immutable())"

#: The config key that decides whether a new workspace gets a Git
#: worktree, whatever the adding workspace is. pyjj's own.
COLOCATE_WORKSPACES: Final = "pyjj.colocate-workspaces"

#: What a new workspace's sparse patterns start as: the adding
#: workspace's own (`copy`), the whole repository (`full`), or nothing
#: (`empty`). jj's ``--sparse-patterns``.
SparseChoice = Literal["copy", "full", "empty"]


class NoDefaultParents(PyjjError):
    """`revsets.workspace-add` named no commit, or jj could not
    evaluate it. The message is jj's."""


@dataclass(frozen=True, slots=True)
class Added:
    """A workspace `add` made."""

    workspace: Workspace
    repo: ReadonlyRepo
    checkout: CheckoutStats
    #: Whether a Git worktree backs it.
    colocated: bool
    #: Its working copy does not sit on the adding workspace's `@`'s
    #: parents, because `revsets.workspace-add` named others.
    moved_off_wc_parents: bool
    #: What `.wscopy` copied, relative, a directory with a trailing `/`.
    copied: tuple[str, ...]
    #: Why `.jj/.gitignore` could not be written, if it could not.
    gitignore_error: OSError | None


def default_parents(repo: ReadonlyRepo, settings: UserSettings) -> list[CommitId]:
    """`revsets.workspace-add`, resolved the way jj's
    `resolve_some_revsets` does: an empty set raises `NoDefaultParents`,
    and so does a revset jj cannot evaluate."""
    expression = settings.get_string("revsets.workspace-add") or DEFAULT_PARENTS
    try:
        commits = repo.revset(settings, expression)
    except _bindings.JjError as e:
        raise NoDefaultParents(getattr(e, "message", str(e))) from e
    if not commits:
        raise NoDefaultParents("Empty revision set")
    return [c.id for c in commits]


def should_colocate(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings,
                    colocate: bool | None) -> bool:
    """Whether a new workspace gets a Git worktree. `colocate` forces the
    answer. `None` asks `pyjj.colocate-workspaces`, and where that is
    unset, jj's rule (`cli/src/commands/workspace/add.rs`): follow the
    adding workspace when `git.colocate` (default true) allows it.

    The key never asks for a worktree of a repository Git does not back."""
    if colocate is not None:
        return colocate
    configured = settings.get_bool(COLOCATE_WORKSPACES)
    if configured is not None:
        return configured and repo.backend_name == "git"
    if not workspace.is_colocated():
        return False
    return settings.get_bool("git.colocate") is not False


def sparse_patterns(sparse: SparseChoice | Sequence[str]) -> list[str] | None:
    """The binding's spelling of `sparse`: `None` copies, `[""]` is
    everything, and a sequence of paths is taken as given."""
    if sparse == "copy":
        return None
    if sparse == "full":
        return [""]
    if sparse == "empty":
        return []
    if isinstance(sparse, str):
        raise ValueError(f"sparse is 'copy', 'full', 'empty' or a list of paths, not {sparse!r}")
    return list(sparse)


def ignore_jj_dir(workspace: Workspace) -> None:
    """Keep a colocated Git worktree from tracking jj's own files, as
    `cli/src/commands/git/mod.rs::maybe_add_gitignore` does. Raises
    `OSError` when the file cannot be written."""
    if workspace.is_colocated():
        Path(workspace.workspace_root, ".jj", ".gitignore").write_text("/*\n")


def add(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings,
        destination: Path, *,
        name: str | None = None, revision_ids: Sequence[CommitId] | None = None,
        description: str | None = None,
        sparse: SparseChoice | Sequence[str] = "copy",
        colocate: bool | None = None, copy_files: bool = True) -> Added:
    """`jj workspace add`: a second working copy at `destination` on
    `workspace`'s repository.

    `repo` is `workspace`'s, and resolves `revsets.workspace-add` when
    `revision_ids` is `None`. `copy_files` copies what the adding
    workspace's `.wscopy` names.
    """
    moved = False
    if revision_ids is None:
        revision_ids = default_parents(repo, settings)
        wc_hex = repo.view().get(workspace.workspace_name)
        if wc_hex is not None:
            wc_parents = repo.get_commit(_bindings.CommitId(wc_hex)).parent_ids
            moved = sorted(i.hex() for i in revision_ids) != sorted(i.hex() for i in wc_parents)
    colocated = should_colocate(workspace, repo, settings, colocate)
    new_ws, new_repo, checkout = workspace.add_workspace(
        settings, str(destination), name=name, revision_ids=list(revision_ids),
        description=description, sparse_patterns=sparse_patterns(sparse),
        colocate=colocated)
    workspace_owner.record(Path(new_ws.workspace_root))
    error = None
    try:
        ignore_jj_dir(new_ws)
    except OSError as e:
        error = e
    copied: list[str] = []
    if copy_files:
        copied = wscopy.copy(Path(workspace.workspace_root), Path(new_ws.workspace_root))
    return Added(new_ws, new_repo, checkout, colocated, moved, tuple(copied), error)


#: What jj suggests when it will not remove a workspace's directory.
FORGET_HINT: Final = ("Use `jj workspace forget` to stop tracking a workspace "
                      "without deleting files.")


class RemoveRefused(PyjjError):
    """`jj workspace remove` will not delete this workspace. Nothing was
    changed. The message and `hints` are jj's."""


@dataclass(frozen=True, slots=True)
class RemovalTarget:
    """A workspace `remove` may delete, loaded."""

    name: str
    workspace: Workspace
    root: Path


@dataclass(frozen=True, slots=True)
class Unlinked:
    """The Git worktree behind a forgotten workspace.

    `removed` is false when there was none. `error` is jj's message when
    unlinking failed; jj warns and goes on, since a leftover gitlink is
    not worth failing over.
    """

    path: str
    removed: bool
    error: str | None = None


def holds_repository(workspace: Workspace, name: str) -> bool:
    """Whether workspace `name`'s directory holds the repository itself."""
    recorded = workspace.workspace_path(name)
    if recorded is None:
        return False
    return Path(os.path.realpath(workspace.repo_path)).is_relative_to(
        Path(os.path.realpath(recorded)))


def removal_target(settings: UserSettings, workspace: Workspace, name: str) -> RemovalTarget:
    """Load workspace `name` for removal, or raise `RemoveRefused`."""
    repo_path = Path(os.path.realpath(workspace.repo_path))
    recorded = workspace.workspace_path(name)
    if recorded is None:
        raise RemoveRefused(f"Cannot remove unreachable workspace '{name}'", hints=[FORGET_HINT])
    if not os.path.exists(recorded):
        raise RemoveRefused(f"Cannot access workspace '{name}' directory",
                            causes=["No such file or directory (os error 2)"],
                            hints=[FORGET_HINT])
    canon = Path(os.path.realpath(recorded))
    if holds_repository(workspace, name):
        raise RemoveRefused(f"Cannot remove workspace '{name}' because it "
                            "contains the repository")
    try:
        other = _bindings.Workspace.load(settings, str(canon))
    except _bindings.JjError as e:
        raise RemoveRefused(getattr(e, "message", str(e))) from e
    if Path(os.path.realpath(other.repo_path)) != repo_path:
        raise RemoveRefused(f"Cannot remove workspace '{name}' because it "
                            "belongs to another repository", hints=[FORGET_HINT])
    return RemovalTarget(name, other, canon)


def snapshot_for_removal(settings: UserSettings, targets: Iterable[RemovalTarget]
                         ) -> list[tuple[str, CommitId]]:
    """Snapshot each workspace before its directory goes away, so its
    working-copy changes survive as a commit. Returns each new commit by
    workspace name; pass the ids to `forget` as `add_heads`. Each is a
    hidden child of the workspace's `@` until `forget` records it."""
    taken = []
    for target in targets:
        commit_id = target.workspace.snapshot_for_removal(settings)
        if commit_id is not None:
            taken.append((target.name, commit_id))
    return taken


def recorded_path(workspace: Workspace, name: str) -> str | None:
    """Where the repository has workspace `name`, if it does."""
    try:
        return workspace.workspace_path(name)
    except _bindings.JjError:
        return None


def unlink_worktree(workspace: Workspace, settings: UserSettings, path: str) -> Unlinked:
    """Drop the Git worktree at `path`, if there is one."""
    try:
        removed = workspace.unlink_git_worktree(settings, path)
    except _bindings.JjError as e:
        return Unlinked(path, removed=False, error=e.message)
    return Unlinked(path, removed=removed)


def forget(workspace: Workspace, settings: UserSettings, names: Sequence[str], *,
           description: str | None = None, forget_store: bool = False,
           add_heads: Sequence[CommitId] = (),
           bookmarks: Mapping[str, CommitId] | None = None) -> list[Unlinked]:
    """`jj workspace forget`: one operation that stops tracking `names`,
    then unlinks each one's Git worktree.

    `forget_store` drops the recorded path too, as `remove` does; plain
    forget keeps it, so undoing the forget can find the directory again.
    `description` and `add_heads` are `remove`'s. `bookmarks` are set in
    the same operation.
    """
    # Before `forget_store` drops them.
    paths = [recorded_path(workspace, name) for name in names]
    workspace.forget_workspaces(settings, list(names), description,
                                forget_store=forget_store, add_heads=list(add_heads),
                                bookmarks=list((bookmarks or {}).items()))
    return [unlink_worktree(workspace, settings, path) for path in paths if path is not None]


def removal_description(names: Sequence[str]) -> str:
    """jj's description for removing `names`. `undo` keys its
    directory-not-restored warning on its first words."""
    noun = "workspace" if len(names) == 1 else "workspaces"
    return f"remove {noun} {', '.join(names)}"


def delete_roots(roots: Iterable[Path]) -> dict[Path, OSError | None]:
    """Delete each directory; return each with the error that kept it."""
    deleted: dict[Path, OSError | None] = {}
    for root in roots:
        try:
            shutil.rmtree(root)
        except OSError as e:
            deleted[root] = e
        else:
            deleted[root] = None
    return deleted


def update_stale(workspace: Workspace, settings: UserSettings, args: str | None = None
                 ) -> CommitId | None:
    """`jj workspace update-stale`: snapshot the stale working copy at
    its own operation, so its edits survive, then check out the fresh
    working-copy commit. Returns that commit's id, or `None` when the
    working copy was not stale. `args` is the command line to record.

    Load `workspace` without the usual snapshot, which refuses a stale
    working copy. A read-only one follows too, unless it has changes on
    disk.
    """
    if lifecycle.is_read_only(settings) and workspace.has_unrecorded_changes(settings):
        lifecycle.refuse_read_only(settings)
    _repo, checked_out = workspace.recover_stale(settings, args)
    if checked_out is not None:
        # jj snapshots once more: the checkout may have imported git refs.
        workspace.snapshot(settings, args)
    return checked_out


class MoveRefused(PyjjError):
    """`move` will not touch this workspace. Nothing was written."""


def move(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings, name: str,
         commit: Commit, events: lifecycle.Events) -> None:
    """Put workspace `name` on `commit` from `workspace`: its `@` becomes
    a new empty commit there, and its files follow. pyjj's own; it is how
    a workspace that `pyjj.read-only` marks moves.

    Raises `MoveRefused` when that workspace has changes on disk or in
    its `@`, or is not where the repository has it. `workspace` itself is
    refused too: `new` moves that one.
    """
    if name == workspace.workspace_name:
        raise MoveRefused(f"Workspace '{name}' is this one; use `pyjj new`")
    root = recorded_path(workspace, name)
    if root is None or not Path(root, ".jj").is_dir():
        raise MoveRefused(f"Cannot move unreachable workspace '{name}'")
    other_settings = lifecycle.settings_at(root)
    other = _bindings.Workspace.load(other_settings, root)
    if other.has_unrecorded_changes(other_settings):
        raise MoveRefused(f"Cannot move workspace '{name}': it has changes on disk",
                          hints=[f"They are in {root}."])
    at = repo.get_commit(_bindings.CommitId(repo.view()[name]))
    if not at.is_empty(repo) or at.description:
        raise MoveRefused(f"Cannot move workspace '{name}': its @ holds work",
                          hints=[f"Look at it: `pyjj show '{symbol(name)}@'`."])
    if [i.hex() for i in at.parent_ids] != [commit.id.hex()]:
        tx = repo.start_transaction(settings, events.command)
        try:
            tx.check_out(name, commit)
            tx.rebase_descendants()
            lifecycle.write(tx, f"move workspace {symbol(name)} to commit {commit.id.hex()}",
                            settings, workspace, repo, events)
        finally:
            # Freed on this thread, whatever keeps the frame.
            del tx
    other.recover_stale(other_settings, events.command)


def ordered_patterns(patterns: Iterable[str]) -> list[str]:
    """Sparse patterns as jj stores them: deduplicated, and sorted by
    path component, so `a/b` sorts before `a-b` although `/` is the
    larger byte."""
    return sorted(set(patterns), key=lambda p: p.split("/") if p else [])
