"""What `jj git init` and `jj git clone` decide, shared by `pyjj git`
and `pyjj.init`/`pyjj.clone`.

Each function makes the repository, ignores `.jj` in a Git worktree and
writes the repo presets, then returns facts and prints nothing: the CLI
words them as jj does, and `pyjj.init`/`pyjj.clone` hand back a `Repo`.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pyjj_bindings as _bindings

from .config_files import config_path, read_config, set_key, write_config
from .ref_names import symbol as ref_symbol
from .remotes import absolute_url
from .session import PyjjError
from .workspaces import ignore_jj_dir

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pyjj_bindings import (
        CheckoutStats,
        GitExportStats,
        GitImportStats,
        ReadonlyRepo,
        SnapshotStats,
        UserSettings,
        Workspace,
    )

#: A Git object format: jj's ``--object-hash``.
ObjectHash = Literal["sha1", "sha256"]


class CreateRefused(PyjjError):
    """`init` or `clone` will not create a repository here. Nothing was
    changed. The message and `hint` are jj's."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


@dataclass(frozen=True, slots=True)
class Created:
    """A repository `init` or `clone` made."""

    workspace: Workspace
    repo: ReadonlyRepo
    #: What `trunk()` now names, when the presets set it.
    trunk: str | None
    #: Why `.jj/.gitignore` could not be written, if it could not.
    gitignore_error: OSError | None
    #: What came in from the backing repository or the remote; `None`
    #: when there was none.
    imported: GitImportStats | None = None
    #: Whether that made an operation of its own.
    import_recorded: bool = False
    #: The files written for `@`, when it moved onto a branch.
    checkout: CheckoutStats | None = None
    #: `init` only: what a colocated repository got back.
    exported: GitExportStats | None = None
    #: `init` only: what the directory already held.
    snapshot: SnapshotStats | None = None
    #: `init` only: the colocated repository sits inside a Git worktree.
    in_worktree: bool = False
    #: `clone` only: branches named exactly that the remote does not have.
    missing_branches: tuple[str, ...] = ()


def write_repo_presets(
    workspace: Workspace,
    remote: str,
    *,
    trunk: str | None = None,
    fetch_bookmarks: Sequence[str] | None = None,
    fetch_tags: Sequence[str] | None = None,
) -> str | None:
    """jj's `write_repo_presets`: the repo config `git init` and `git
    clone` leave behind for a remote. Returns the revset `trunk()` now
    names, or `None` when `trunk` is.

    Nothing to write leaves the repo config directory unmade, as in jj.
    An empty pattern list becomes `~*` (match nothing), jj's
    `join_string_expressions`."""
    if trunk is None and fetch_bookmarks is None and fetch_tags is None:
        return None
    path = config_path(str(workspace.workspace_root), "repo", create=True)
    data = read_config(path)
    remote_key = f"remotes.{json.dumps(remote)}"
    if fetch_bookmarks is not None:
        set_key(data, f"{remote_key}.fetch-bookmarks", " | ".join(fetch_bookmarks) or "~*")
    if fetch_tags is not None:
        set_key(data, f"{remote_key}.fetch-tags", " | ".join(fetch_tags) or "~*")
    symbol = None if trunk is None else ref_symbol(trunk, remote)
    if symbol is not None:
        set_key(data, 'revset-aliases."trunk()"', symbol)
    write_config(path, data)
    return symbol


def colocate_default(settings: UserSettings) -> bool:
    """`git.colocate`, true when unset."""
    configured = settings.get_bool("git.colocate")
    return True if configured is None else configured


def init(
    settings: UserSettings,
    destination: str | Path,
    *,
    colocate: bool | None = None,
    git_repo: str | Path | None = None,
    object_hash: ObjectHash | None = None,
    args: str | None = None,
) -> Created:
    """`jj git init`. `colocate` puts the Git repository at the
    workspace root, `None` follows `git.colocate`. `git_repo` backs the
    new repository with an existing one, read relative to the current
    directory; its branches and tags are imported. `args` is the command
    line to record on the operations.

    A missing `destination` is created with its parents."""
    if git_repo is not None and colocate:
        raise ValueError("colocate cannot be used with git_repo")
    if colocate is None:
        colocate = colocate_default(settings)
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=True)
    git_dir = None
    if git_repo is not None:
        # A path naming the git dir itself wins; otherwise a `.git`
        # inside it does (a working copy); otherwise it is a bare repo.
        git_dir = Path(git_repo).resolve()
        if git_dir.name != ".git" and (git_dir / ".git").exists():
            git_dir = git_dir / ".git"
    elif (root / ".git").exists():
        if not colocate:
            raise CreateRefused(
                "Did not create a jj repo because there is an existing Git repo in this "
                "directory.",
                "To create a repo backed by the existing Git repo, run `jj git init "
                "--colocate` instead.")
        git_dir = root / ".git"
    if git_dir is None:
        make = (_bindings.Workspace.init_colocated_git if colocate
                else _bindings.Workspace.init_internal_git)
        workspace, repo = make(settings, str(root), object_hash)
        return Created(workspace, repo, None, _ignore(workspace))
    workspace, repo = _bindings.Workspace.init_external_git(settings, str(root), str(git_dir))
    colocated = workspace.is_colocated()
    tx = repo.start_transaction(settings, args)
    imported = tx.git_import_refs()
    tx.rebase_descendants()
    exported = None
    recorded = tx.has_changes()
    if recorded:
        if colocated:
            exported = tx.git_export_refs()
        tx.commit("import git refs")
    gitignore_error = _ignore(workspace)
    # In a colocated repository this imports git's HEAD, putting `@` on it.
    workspace = _bindings.Workspace.load(settings, str(root))
    repo, snapshot = workspace.snapshot(settings, args)
    checkout = None
    if not colocated:
        repo, checkout = _check_out_git_head(settings, workspace, repo, args)
    head = _remote_head(git_dir)
    trunk = None if head is None else write_repo_presets(workspace, head[0], trunk=head[1])
    return Created(workspace, repo, trunk, gitignore_error, imported=imported,
                   import_recorded=recorded, checkout=checkout, exported=exported, snapshot=snapshot,
                   in_worktree=colocated and (root / ".git").is_file())


def destination_for_source(source: str) -> str | None:
    """The directory name `clone` picks for `source`: its last path
    component without `.git`. jj's `clone_destination_for_source`."""
    stripped = source.rstrip("/\\").removesuffix(".git").rstrip("/\\")
    return re.split(r"[/\\:]", stripped)[-1] or None


def clone(
    settings: UserSettings,
    source: str,
    destination: str | Path | None = None,
    *,
    remote: str = "origin",
    colocate: bool | None = None,
    branches: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
    depth: int | None = None,
    object_hash: ObjectHash | None = None,
    args: str | None = None,
    on_attempt: Callable[[Path, ObjectHash | None], object] | None = None,
    on_message: Callable[[str, str], object] | None = None,
) -> Created:
    """`jj git clone`. `destination` defaults to a directory named after
    `source` in the current one, and must be missing or empty.
    `branches` and `tags` narrow what is fetched, then and later.
    Without `object_hash`, a remote in the other object format is
    cloned again in that format. A `source` that is a local path is read
    relative to the current directory. `args` is the command line to
    record on the operations.

    `on_attempt` is called before each fetch with the new workspace's
    root, and with the object format when this is the second attempt.
    `on_message` gets what ``"git"`` and the ``"remote"`` say meanwhile,
    a line at a time."""
    source = absolute_url(source)
    if destination is None:
        name = destination_for_source(source)
        if name is None:
            raise CreateRefused("No destination specified and wasn't able to guess it")
        destination = name
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise CreateRefused("Destination path exists and is not an empty directory")
    if colocate is None:
        colocate = colocate_default(settings)

    def attempt(hash_: ObjectHash | None, *, retried: bool = False) -> _bindings.GitClone:
        if on_attempt is not None:
            on_attempt(root, hash_ if retried else None)
        return _bindings.Workspace.clone_git(
            settings, source, str(root), remote_name=remote, colocate=colocate,
            branches=list(branches or []) or None, tags=list(tags or []) or None,
            depth=depth, object_hash=hash_, args=args, on_message=on_message)

    try:
        made = attempt(object_hash)
    except _bindings.GitObjectFormatMismatchError:
        if object_hash is not None:
            raise
        # There are only two object formats, so the remote uses the other.
        tried = settings.get_string("git.object-hash") or "sha1"
        made = attempt("sha256" if tried == "sha1" else "sha1", retried=True)
    gitignore_error = _ignore(made.workspace)
    specific = branches is not None or tags is not None
    symbol = write_repo_presets(
        made.workspace, remote, trunk=made.trunk,
        fetch_bookmarks=list(branches or []) if specific else None,
        fetch_tags=list(tags or []) if specific else None)
    return Created(made.workspace, made.repo, symbol, gitignore_error,
                   imported=made.imported, import_recorded=made.import_recorded,
                   checkout=made.checkout,
                   missing_branches=tuple(made.missing_branches))


def _ignore(workspace: Workspace) -> OSError | None:
    try:
        ignore_jj_dir(workspace)
    except OSError as e:
        return e
    return None


def _git(git_dir: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", f"--git-dir={git_dir}", *argv],
                          capture_output=True, text=True, check=False)


def _remote_head(git_dir: Path) -> tuple[str, str] | None:
    """jj's `maybe_set_repository_level_trunk_alias`: the first of
    `upstream` and `origin` that has a `HEAD` decides, and only a HEAD
    naming one of its branches gives `(remote, branch)`."""
    for remote in ("upstream", "origin"):
        ref = f"refs/remotes/{remote}/HEAD"
        if _git(git_dir, "show-ref", "--verify", "-q", ref).returncode != 0:
            continue
        target = _git(git_dir, "symbolic-ref", "-q", ref).stdout.strip()
        prefix = f"refs/remotes/{remote}/"
        return (remote, target[len(prefix):]) if target.startswith(prefix) else None
    return None


def _check_out_git_head(settings: UserSettings, workspace: Workspace, repo: ReadonlyRepo,
                        args: str | None) -> tuple[ReadonlyRepo, CheckoutStats | None]:
    """Put `@` on a new commit on top of what the backing repository has
    checked out, with its files on disk. An unborn HEAD keeps `@`."""
    tx = repo.start_transaction(settings, args)
    head = tx.git_import_head_commit()
    if head is None:
        return repo, None
    child = tx.new_commit(settings, [head.id]).write(repo)
    tx.edit(workspace.workspace_name, child)
    tx.rebase_descendants()
    repo = tx.commit("import git head")
    return repo, workspace.check_out(repo, repo.get_commit(child.id))
