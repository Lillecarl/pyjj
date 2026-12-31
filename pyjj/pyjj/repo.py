"""`open()`, `Repo` and `Transaction`: the default path.

    import pyjj

    repo = pyjj.open()
    for commit in repo.revs("trunk()..@"):
        print(commit)

    with repo.transaction("tidy the stack") as tx:
        tx.squash("@", into="@-")
        tx.describe("@-", "the whole change")

Lifecycle and policy -- the working-copy snapshot, the immutability
and conflict refusals, fast-forward-only trunk, extension hooks, git
export, the checkout after a block -- come from `pyjj.session`, which
this module wraps rather than repeats.
"""

from __future__ import annotations

import os
import subprocess
import warnings
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, overload

import pyjj_bindings as _bindings

from . import bisect as _bisect
from . import bookmark_moves as _bookmark_moves
from . import colocation as _colocation
from . import converge as _converge
from . import create as _create
from . import remotes as _remotes
from . import extensions as _extensions
from . import fix as _fix
from . import hunk as _hunk
from . import lifecycle as _lifecycle
from . import metaedit as _metaedit
from . import mirror as _mirror
from . import movement as _movement
from . import neighbours as _neighbours
from . import parallelize as _parallelize
from . import push as _push
from . import ref_names as _ref_names
from . import run as _run
from . import session as _session
from . import signing as _signing
from . import simplify as _simplify
from . import workspace_clean as _clean
from . import workspaces as _workspaces
from .objects import (
    AbandonedOperations,
    Absorbed,
    BisectOutcome,
    Bisected,
    _Ref,
    Bookmark,
    ChangeEdit,
    ChangeId,
    Commit,
    CommitId,
    Edge,
    EdgeKind,
    Exported,
    Fetched,
    Fixed,
    GraphRow,
    Hunk,
    Operation,
    OperationDiff,
    Imported,
    Pushed,
    PushUpdate,
    Ran,
    RefMove,
    RefState,
    Remote,
    RemoteBookmark,
    RemoteTag,
    RunResult,
    Signature,
    Tag,
    WorkspaceRef,
    _stamp,
)
from .revset import Revset, _text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from datetime import datetime

    from pyjj_bindings import ReadonlyRepo, UserSettings, Workspace

    from .mirror import Mirrored
    from .revset import RevsetLike

    #: Workspaces named to a verb: names, `WorkspaceRef` values, or an
    #: iterable of either.
    WorkspaceNames = str | WorkspaceRef[Any] | Iterable[str | WorkspaceRef[Any]]


def open(path: str | Path | None = None, *, snapshot: bool = True) -> Repo:
    """The workspace containing `path`, or the current directory: the
    nearest one at or above it, as jj finds it.

    Settings carry the user, repo and workspace config layers, and the
    identity extension hooks, as a `pyjj` command's do. `snapshot`
    takes the working copy into `@` first, as every jj command does;
    without it, reads see `@` as the last command left it.
    """
    inner = _session.open(None if path is None else str(path))
    repo = Repo(inner)
    if snapshot:
        repo.snapshot()
    return repo


def init(path: str | Path, *, colocate: bool | None = None,
         git_repo: str | Path | None = None,
         object_hash: _create.ObjectHash | None = None) -> Repo:
    """`jj git init PATH`: a new repository backed by Git, at `path`,
    created with its parents when missing.

    `colocate` puts the Git repository at the workspace root, so Git
    tools see it too; `None` follows ``git.colocate`` (default true).
    `git_repo` backs the new repository with an existing Git repository
    and imports its branches and tags; `object_hash` is ``"sha1"`` or
    ``"sha256"`` for a new one. A ``trunk()`` alias is set when the
    backing repository's ``upstream`` or ``origin`` names a default
    branch. Raises `pyjj.create.CreateRefused` when jj would refuse.
    """
    created = _create.init(_bindings.UserSettings(), path, colocate=colocate,
                           git_repo=git_repo, object_hash=object_hash)
    return _opened(created)


def clone(source: str, path: str | Path | None = None, *, remote: str = "origin",
          colocate: bool | None = None, branches: Sequence[str] | None = None,
          tags: Sequence[str] | None = None, depth: int | None = None,
          object_hash: _create.ObjectHash | None = None) -> Repo:
    """`jj git clone SOURCE PATH`: a new repository fetched from the Git
    remote `source`, named `remote`.

    `path` defaults to a directory named after `source` here, and must
    be missing or empty. `@` is a new commit on the remote's default
    branch, and ``trunk()`` names that branch. `branches` and `tags`
    narrow what this and later fetches take; `depth` makes a shallow
    clone. `colocate` is as for `init`. Without `object_hash`, a remote
    in the other object format is cloned in that one.
    """
    created = _create.clone(_bindings.UserSettings(), source, path, remote=remote,
                            colocate=colocate, branches=branches, tags=tags, depth=depth,
                            object_hash=object_hash)
    return _opened(created)


def _opened(created: _create.Created) -> Repo:
    if created.gitignore_error is not None:
        warnings.warn(f"could not write .jj/.gitignore: {created.gitignore_error}",
                      stacklevel=3)
    return open(created.workspace.workspace_root, snapshot=False)


#: What `Repo.restore_operation` and `Repo.revert_operation` act on:
#: jj's ``--what``.
RestoreWhat = Literal["repo", "remote-tracking"]


def _what(what: Iterable[RestoreWhat]) -> list[Literal["repo", "remote_tracking"]]:
    chosen = set(what)
    unknown = chosen - {"repo", "remote-tracking"}
    if unknown or not chosen:
        raise ValueError(f"what is 'repo', 'remote-tracking' or both, not {sorted(unknown)}")
    out: list[Literal["repo", "remote_tracking"]] = []
    if "repo" in chosen:
        out.append("repo")
    if "remote-tracking" in chosen:
        out.append("remote_tracking")
    return out

def _warn_unlinked(unlinked: Iterable[_workspaces.Unlinked]) -> None:
    for u in unlinked:
        if u.error is not None:
            warnings.warn(f"could not remove the Git worktree for {u.path}: {u.error}",
                          stacklevel=3)


def _recorded_root(workspace: Workspace, name: str) -> Path | None:
    recorded = workspace.workspace_path(name)
    return None if recorded is None else Path(recorded)


class Repo:
    """A repository, read at one operation.

    Reads answer from that operation until `reload()` or `snapshot()`.
    A transaction reloads when it commits, so the repository after a
    `with repo.transaction(...)` block includes the block's work.
    """

    _in_block = False

    def __init__(self, inner: _session.Repo, *, at: ReadonlyRepo | None = None) -> None:
        self._inner = inner
        # Set for a view of a past operation (`at`), which never moves.
        self._at = at
        self._open: Transaction | None = None

    @classmethod
    def from_raw(cls, workspace: Workspace, settings: UserSettings) -> Repo:
        """Up-cast from the bindings: a loaded `Workspace` and the
        settings it was loaded with."""
        return cls(_session.Repo(workspace, settings))

    @classmethod
    def _pinned(cls, workspace: Workspace, settings: UserSettings, raw: ReadonlyRepo) -> Repo:
        """A read-only view of `raw`, without loading anything."""
        return cls(_session.Repo(workspace, settings, raw), at=raw)

    def __repr__(self) -> str:
        if self._at is not None:
            return f"<pyjj.Repo {self.root} at {self.operation.short()}>"
        return f"<pyjj.Repo {self.root}>"

    # ---- down-casts ---------------------------------------------------

    @property
    def raw(self) -> ReadonlyRepo:
        """The binding `ReadonlyRepo` at this repository's operation."""
        return self._inner._repo if self._at is None else self._at

    @property
    def workspace(self) -> Workspace:
        """The binding `Workspace`."""
        return self._inner.workspace

    @property
    def settings(self) -> UserSettings:
        """The binding `UserSettings`, with every config layer loaded."""
        return self._inner.settings

    @property
    def _raw_repo(self) -> ReadonlyRepo:
        return self.raw

    # ---- where ----------------------------------------------------------

    @property
    def root(self) -> Path:
        return Path(self._inner.root)

    @property
    def workspace_name(self) -> str:
        return self.workspace.workspace_name

    @overload
    def config(self, key: str) -> str | None: ...
    @overload
    def config(self, key: str, kind: type[str]) -> str | None: ...
    @overload
    def config(self, key: str, kind: type[bool]) -> bool | None: ...
    @overload
    def config(self, key: str, kind: type[int]) -> int | None: ...
    @overload
    def config(self, key: str, kind: type[list[str]]) -> list[str] | None: ...

    def config(self, key: str, kind: type[str | bool | int | list[str]] = str
               ) -> str | bool | int | list[str] | None:
        """A config value from every loaded layer, or `None` when unset:
        ``repo.config("ui.color")``, ``repo.config("git.colocate", bool)``.

        `kind` is `str`, `bool`, `int` or `list` (of strings). A value of
        another type raises jj's `ConfigError`.
        """
        if kind is bool:
            return self.settings.get_bool(key)
        if kind is int:
            return self.settings.get_int(key)
        if kind is list:
            return self.settings.get_string_list(key)
        if kind is str:
            return self.settings.get_string(key)
        raise TypeError(f"config kind is str, bool, int or list, not {kind!r}")

    # ---- refreshing -------------------------------------------------------

    def reload(self) -> Repo:
        """Read at the newest operation."""
        self._check_live("reload")
        self._inner.reload()
        return self

    def snapshot(self) -> Repo:
        """Take the working copy's files into `@`, then read at the
        resulting operation."""
        self._check_live("snapshot")
        try:
            self._inner.snapshot()
        except _bindings.WorkingCopyError as e:
            if "working copy is stale" in str(e):
                e.add_note("In Python: pyjj.open(path, snapshot=False).update_stale()")
            raise
        return self

    def at(self, operation: Operation | str) -> Repo:
        """This repository as it was after `operation`, read-only:
        jj's ``--at-op``. `operation` is an `Operation` or a name as jj
        takes one: an id or a unique prefix, ``@``, ``@-`` and so on.

        The view never moves, and refuses `reload`, `snapshot`,
        `fetch` and `transaction`. Reads are as they were then:
        `working_copy`, bookmarks, revsets.
        """
        raw_op = (operation.raw if isinstance(operation, Operation)
                  else self.raw.resolve_operation(operation))
        return Repo(self._inner, at=self.raw.load_at_operation(raw_op))

    def _check_live(self, verb: str) -> None:
        if self._at is not None:
            raise _session.PyjjError(
                f"{verb}: this view is pinned at operation "
                f"{self.operation.short()}; use the Repo it came from")
        if self._open is not None:
            # The block writes on exit against the operation it started
            # from; moving this repository under it breaks that write.
            raise _session.PyjjError(
                f"{verb}: a transaction on this repository is still open; "
                "do it after the block, or through the block's Transaction")

    def _check_writable(self, verb: str) -> None:
        self._check_live(verb)
        _lifecycle.refuse_read_only(self.settings)

    # ---- commits ----------------------------------------------------------

    def _commit(self, raw: _bindings.Commit) -> Commit:
        return Commit(raw, self)

    def _evaluate(self, expression: str) -> list[Commit]:
        try:
            found = self.raw.revset(self.settings, expression)
        except _bindings.JjError as e:
            e.add_note(f"revset {expression!r}")
            raise
        return [self._commit(raw) for raw in found]

    def _graph(self, expression: str, limit: int | None) -> list[GraphRow]:
        try:
            nodes = self.raw.log_graph(self.settings, expression, limit=limit)
        except _bindings.JjError as e:
            e.add_note(f"revset {expression!r}")
            raise
        return [GraphRow(self._commit(node.commit),
                         tuple(Edge(CommitId(edge.target.hex()), EdgeKind(edge.edge_type))
                               for edge in node.edges))
                for node in nodes]

    def revs(self, revisions: RevsetLike = "all()") -> Revset:
        """A revset over this repository. Evaluated when used, not here."""
        return Revset(_text(revisions), self)

    def __getitem__(self, revision: RevsetLike) -> Commit:
        """The one commit `revision` names: `repo["@-"]`, `repo["main"]`.

        Raises `RevisionError` when it names none or several.
        """
        text = _text(revision)
        return _single(text, _unknown_is_lookup(self._evaluate, text))

    def get(self, revision: RevsetLike) -> Commit | None:
        """The one commit `revision` names, or `None` when it names
        none. Several commits, or a revset that does not parse, still
        raise, as does an ambiguous id prefix."""
        return _get(self, revision)

    @property
    def working_copy(self) -> Commit:
        """`@`: this workspace's working-copy commit. `RevisionError`
        when the repository no longer has this workspace."""
        hexed = self.raw.view().get(self.workspace_name)
        if hexed is None:
            raise _session.RevisionError(
                f"workspace {self.workspace_name} has no working-copy commit here; "
                "it was forgotten")
        return self._commit(self.raw.get_commit(_bindings.CommitId(hexed)))

    @property
    def bookmarks(self) -> Bookmarks:
        """Local bookmarks, by name."""
        return Bookmarks(self)

    @property
    def tags(self) -> Tags:
        """Local tags, by name."""
        return Tags(self)

    @property
    def remote_bookmarks(self) -> RemoteBookmarks:
        """Remote-tracking bookmarks, keyed ``(name, remote)``."""
        return RemoteBookmarks(self)

    @property
    def remote_tags(self) -> RemoteTags:
        """Remote tags, keyed ``(name, remote)``."""
        return RemoteTags(self)

    @property
    def operation(self) -> Operation:
        """The operation this repository is read at."""
        return Operation.from_raw(self.raw.operation)

    def operations(self) -> Iterator[Operation]:
        """The operation log, newest first."""
        for raw in self.raw.operation_log():
            yield Operation.from_raw(raw)

    @overload
    def wrap(self, raw: _bindings.Commit | _bindings.CommitId) -> Commit: ...
    @overload
    def wrap(self, raw: _bindings.Operation) -> Operation: ...

    def wrap(self, raw: _bindings.Commit | _bindings.CommitId | _bindings.Operation
             ) -> Commit | Operation:
        """Up-cast a binding object this repository can explain."""
        if isinstance(raw, _bindings.CommitId):
            raw = self.raw.get_commit(raw)
        if isinstance(raw, _bindings.Commit):
            return self._commit(raw)
        return Operation.from_raw(raw)

    # ---- workspaces -------------------------------------------------------

    @property
    def workspaces(self) -> dict[str, WorkspaceRef[Commit]]:
        """Every workspace of the repository, by name: `jj workspace
        list`, as this operation has them."""
        raw = self.raw
        return {name: WorkspaceRef(name, self._commit(raw.get_commit(_bindings.CommitId(hex_id))),
                                   _recorded_root(self.workspace, name))
                for name, hex_id in sorted(raw.view().items())}

    def add_workspace(self, path: str | Path, *, name: str | None = None,
                      revisions: RevsetLike | None = None, message: str | None = None,
                      sparse: _workspaces.SparseChoice | Sequence[str] = "copy",
                      colocate: bool | None = None, copy_files: bool = True) -> Repo:
        """`jj workspace add PATH`, as its own operation: a second
        working copy on this repository. Returns the new workspace's
        repository.

        `name` defaults to the directory's name. The new working-copy
        commit sits on `revisions`, by default ``revsets.workspace-add``
        (jj's ``heads(::@ & immutable())``), and `message` describes it.
        `sparse` is ``"copy"`` (this workspace's patterns), ``"full"``,
        ``"empty"`` or the patterns themselves. A Git worktree backs it
        when `colocate` says so. `None` follows
        ``pyjj.colocate-workspaces``; where that is unset, the new
        workspace has one when this one does and ``git.colocate`` allows.
        `copy_files` copies what this workspace's ``.wscopy`` names. The
        ``workspace_added`` hooks run.
        """
        self._check_live("add_workspace")
        revision_ids = None
        if revisions is not None:
            commits = self._evaluate(_text(revisions))
            if not commits:
                raise _session.RevisionError(f"{_text(revisions)} names no commit")
            revision_ids = [c.raw.id for c in commits]
        added = _workspaces.add(
            self.workspace, self.raw, self.settings, Path(path).resolve(), name=name,
            revision_ids=revision_ids, description=message, sparse=sparse,
            colocate=colocate, copy_files=copy_files)
        if added.gitignore_error is not None:
            warnings.warn(f"could not write .jj/.gitignore: {added.gitignore_error}",
                          stacklevel=2)
        if _extensions.has_hooks(_extensions.HookPoint.WORKSPACE_ADDED, self.settings):
            _extensions.run_hooks(_extensions.HookPoint.WORKSPACE_ADDED,
                                  _extensions.WorkspaceAddedContext(
                                      self.settings, added.workspace, None,
                                      source_root=self.root))
        self.reload()
        return open(added.workspace.workspace_root, snapshot=False)

    def forget_workspaces(self, names: WorkspaceNames) -> None:
        """`jj workspace forget NAME...`, as one operation. Their files
        stay, and so does the path the repository recorded, so undoing
        it finds them again; each Git worktree behind them is unlinked.
        A name the repository does not have raises `KeyError`, and
        nothing changes. Forgetting this repository's own workspace
        leaves it no `working_copy`."""
        self._check_writable("forget_workspaces")
        self.reload()
        chosen = self._workspace_names(names)
        _warn_unlinked(_workspaces.forget(self.workspace, self.settings, chosen))
        self.reload()

    def remove_workspaces(self, names: WorkspaceNames) -> None:
        """`jj workspace remove NAME...`: forget the workspaces and delete
        their directories. Each is snapshotted first, so its changes
        survive as a commit, and the whole removal is one operation.

        jj refuses, raising `RemoveRefused` before anything changes, a
        workspace whose directory is missing, holds the repository or
        belongs to another one. A directory that cannot be deleted is a
        warning, as in jj; the workspace is forgotten anyway.
        """
        self._check_writable("remove_workspaces")
        self.reload()
        chosen = self._workspace_names(names)
        targets = [_workspaces.removal_target(self.settings, self.workspace, name)
                   for name in chosen]
        heads = [commit_id for _, commit_id
                 in _workspaces.snapshot_for_removal(self.settings, targets)]
        _warn_unlinked(_workspaces.forget(
            self.workspace, self.settings, chosen,
            description=_workspaces.removal_description(chosen), forget_store=True,
            add_heads=heads))
        for root, error in _workspaces.delete_roots(t.root for t in targets).items():
            if error is not None:
                warnings.warn(f"could not delete {root}: {error}", stacklevel=2)
        self.reload()

    def clean_workspaces(self, *, older_than: timedelta | None = None,
                         grace: timedelta | None = None, untracked: bool = False,
                         dry_run: bool = False) -> list[_clean.Decision]:
        """`pyjj workspace clean --force`: remove the other workspaces
        whose work reached ``trunk()``, and forget those whose directory
        is gone. jj has no such command. Returns a decision for every
        workspace, by name, with its action and reason.

        A workspace whose work reached ``trunk()`` as other commits (a
        squash or rebase merge) counts as merged. `older_than` removes
        idle workspaces too, merged or not; their commits stay, and an
        ``archive/<name>`` bookmark names work ``trunk()`` lacks. Kept
        always: this workspace, the one holding the repository, one
        with unrecorded changes, one whose ``@`` or a parent of it is
        newer than `grace`, and one a process uses (read from ``/proc``;
        without it, nothing is removed). `grace` defaults to
        ``pyjj.workspace-clean.grace``, else a week, and to `older_than`
        where that is shorter.

        A workspace holding files jj does not have (ignored, too large,
        not auto-tracked) is kept too, unless `untracked` is set. Caches,
        files identical in the workspace holding the repository, and what
        ``pyjj.workspace-clean.rebuildable`` matches do not count.
        `dry_run` decides and changes nothing.
        A directory that cannot be deleted is a warning.
        """
        self._check_writable("clean_workspaces")
        self.reload()
        decisions = _clean.decide_all(
            self.raw, self.settings, self.workspace,
            _clean.policy(self.settings, older_than=older_than, grace=grace,
                          untracked=untracked))
        if dry_run:
            return decisions
        decisions = _clean.keep_in_use(decisions)
        unlinked, deleted = _clean.apply(self.settings, self.workspace, decisions)
        _warn_unlinked(unlinked)
        for root, error in deleted.items():
            if error is not None:
                warnings.warn(f"could not delete {root}: {error}", stacklevel=2)
        self.reload()
        return decisions

    def update_stale(self) -> Commit | None:
        """`jj workspace update-stale`: bring a working copy another
        workspace's write left behind up to date. Its files are
        snapshotted first, so edits made there survive in a commit.
        When the other write rewrote this `@`, the snapshot and the
        rewrite are two versions of one change, and jj keeps either one
        as `@`: the edits can then sit in the other, divergent version.
        Returns the commit checked out, or `None` when no checkout was
        needed.

        A stale working copy refuses the snapshot `open` takes, so open
        it with ``pyjj.open(path, snapshot=False)``.
        """
        self._check_live("update_stale")
        checked_out = _workspaces.update_stale(self.workspace, self.settings)
        self.reload()
        return None if checked_out is None else self.wrap(checked_out)

    def freshness(self) -> Literal["fresh", "stale", "sibling-operation"]:
        """Whether another workspace's write left these files behind,
        read-only: ``"stale"`` when `update_stale` would check something
        out, ``"sibling-operation"`` when it would refuse, because the
        operation the files were last updated at is not in the operation
        log. A `@` that moved to a commit with the same files is fresh."""
        return self.workspace.freshness(self.workspace.load_at_head())

    @property
    def sparse_patterns(self) -> tuple[str, ...] | None:
        """The paths this working copy holds, as `jj sparse list` gives
        them; `None` when it holds the whole repository."""
        patterns = self.workspace.sparse_patterns()
        return None if patterns == [""] else tuple(patterns)

    def set_sparse_patterns(self, patterns: Iterable[str] | None) -> None:
        """`jj sparse set`: hold only `patterns` (directory paths) in
        this working copy, or the whole repository for `None`. Files
        leave and arrive on disk; no operation is written. A file that
        changed on disk and would have to go is kept, with a warning."""
        self._check_writable("set_sparse_patterns")
        if isinstance(patterns, str):
            raise TypeError("sparse patterns are an iterable of paths, not one string")
        chosen = [""] if patterns is None else _workspaces.ordered_patterns(patterns)
        stats = self.workspace.set_sparse_patterns(chosen)
        if stats.skipped_files:
            warnings.warn(f"{stats.skipped_files} files changed on disk were kept",
                          stacklevel=2)

    def move_workspace(self, name: str, revision: RevsetLike) -> None:
        """Put another workspace on `revision`: a new empty `@` there,
        with its files checked out. pyjj's own, for a workspace that
        mirrors a bookmark; a read-only one (``pyjj.read-only``) moves
        only this way.

        Raises `pyjj.workspaces.MoveRefused`, and changes nothing, when
        that workspace has changes on disk or its `@` holds work. A name
        the repository does not have raises `KeyError`.
        """
        self._check_writable("move_workspace")
        self.reload()
        self._workspace_names([name])
        commit = self[revision].raw
        _workspaces.move(self.workspace, self.raw, self.settings, name, commit,
                         self._inner._events)
        self.reload()

    def rename_workspace(self, new_name: str) -> None:
        """`jj workspace rename NEW_NAME`: this repository's own
        workspace, as its own operation."""
        self._check_writable("rename_workspace")
        self.workspace.rename_workspace(self.settings, new_name)
        self.reload()

    @property
    def colocated(self) -> bool:
        """Whether this workspace shares its directory with a Git
        repository, so Git tools see it (`jj git colocation status`)."""
        return self.workspace.is_colocated()

    def colocate(self, enabled: bool = True) -> bool:
        """`jj git colocation enable`, or ``disable`` with
        ``enabled=False``: move the Git repository to the workspace root,
        or back into ``.jj``. Git's HEAD follows, as one operation when
        it moves. Returns whether anything changed. Raises
        `pyjj.colocation.ColocationRefused`, for one when the store is
        an external Git repository."""
        self._check_writable("colocate")
        if enabled:
            moved = _colocation.enable(self.workspace, self.raw, self.settings)
        else:
            moved = _colocation.disable(self.workspace, self.settings)
        if moved is None:
            return False
        name = moved.workspace.workspace_name
        tx = moved.repo.start_transaction(self.settings, None)
        if enabled:
            tx.git_reset_head(name, str(moved.workspace.workspace_root))
        else:
            tx.clear_git_head(name)
        if tx.has_changes():
            tx.commit("set git head to working copy parent" if enabled
                      else "remove git head reference")
        # The old Workspace still points at where the Git repository was.
        self._inner = _session.Repo(moved.workspace, self.settings)
        self.reload()
        return True

    def untrack(self, paths: str | Sequence[str]) -> None:
        """`jj file untrack PATHS`: drop files from `@` and stop
        tracking them; they stay on disk. Each must be ignored (by a
        ``.gitignore``), or the next snapshot would add it straight
        back: then nothing is written and `PyjjError` names the first.
        Paths are relative to the workspace root."""
        self._check_writable("untrack")
        chosen = [paths] if isinstance(paths, str) else list(paths)
        _, added_back, _rebased = self.workspace.untrack_paths(self.settings, chosen)
        if added_back:
            raise _session.PyjjError(
                f"'{added_back[0]}' is not ignored; files that are not ignored "
                "are added back by the next snapshot")
        self.reload()

    def track(self, filesets: str | Sequence[str], *, include_ignored: bool = False) -> None:
        """`jj file track FILESETS`: start tracking files a snapshot
        leaves out -- ones ``snapshot.auto-track`` does not name, and
        with `include_ignored` ones a ``.gitignore`` excludes. Bare
        paths are relative to the workspace root. jj takes them into
        `@` at the next snapshot; this takes that snapshot too, so
        `working_copy` has them on return."""
        self._check_writable("track")
        chosen = [filesets] if isinstance(filesets, str) else list(filesets)
        self.workspace.track_paths(self.settings, chosen, include_ignored=include_ignored)
        self.snapshot()

    def _workspace_names(self, names: WorkspaceNames) -> list[str]:
        items = [names] if isinstance(names, str | WorkspaceRef) else list(names)
        chosen = list(dict.fromkeys(str(item) for item in items))
        if not chosen:
            raise ValueError("name at least one workspace")
        view = self.raw.view()
        unknown = [name for name in chosen if name not in view]
        if unknown:
            raise KeyError(f"no such workspace: {', '.join(unknown)}")
        return chosen

    # ---- remotes ------------------------------------------------------------

    @property
    def remotes(self) -> dict[str, Remote]:
        """The Git remotes, by name: `jj git remote list`. Read from the
        Git config each time, so a remote another process added shows."""
        urls = self._fresh()._repo.git_remote_urls()
        return {name: Remote(name, url, push_url) for name, url, push_url in sorted(urls)}

    def add_remote(self, name: str, url: str, *, push_url: str | None = None) -> None:
        """`jj git remote add NAME URL`, as its own operation. A local
        path is read relative to the current directory."""
        self._on_remotes("add_remote", f"add git remote {name}",
                         lambda tx: _remotes.add(tx, self.raw, name, url, push_url))

    def remove_remote(self, name: str) -> None:
        """`jj git remote remove NAME`, as its own operation. The
        remote's bookmarks and tags go with it, and so do its settings in
        the repo config. jj refuses a remote whose
        Git config holds more than it writes, such as a push URL."""
        self._on_remotes("remove_remote", f"remove git remote {name}",
                         lambda tx: _remotes.remove(tx, self.workspace, name))

    def rename_remote(self, old: str, new: str) -> None:
        """`jj git remote rename OLD NEW`, as its own operation. The
        remote's bookmarks and tags follow it, and so do its settings in
        the repo config."""
        self._on_remotes("rename_remote", f"rename git remote {old} to {new}",
                         lambda tx: _remotes.rename(tx, self.workspace, old, new))

    def set_remote_url(self, name: str, url: str | None = None, *,
                       push_url: str | None = None) -> None:
        """`jj git remote set-url NAME`, as its own operation: `url` for
        fetching, `push_url` for pushing. Name at least one."""
        if url is None and push_url is None:
            raise TypeError("set_remote_url needs url, push_url or both")
        self._on_remotes("set_remote_url", f"set git remote {name} URL",
                         lambda tx: _remotes.set_urls(tx, name, url, push_url))

    def _fresh(self) -> _session.Repo:
        # A Workspace caches the Git config, remotes included, for its
        # lifetime, so work on remotes needs one loaded now.
        return _session.Repo(_bindings.Workspace.load(self.settings, str(self.root)),
                             self.settings)

    def _on_remotes(self, verb: str, description: str,
                    change: Callable[[_bindings.Transaction], object]) -> None:
        self._check_writable(verb)
        fresh = self._fresh()
        with fresh.atomic(description) as atomic:
            change(atomic.transaction)
        self.reload()

    # ---- writing ------------------------------------------------------------

    def fetch(self, remote: str = "origin", *, bookmarks: Sequence[str] | None = None,
              tags: Sequence[str] | None = None, tracked: bool = False) -> Fetched:
        """`jj git fetch --remote REMOTE`, as its own operation.

        `bookmarks` and `tags` are name patterns (``*`` globs); `tracked`
        fetches only what this repository tracks. With none of them, the
        remote's Git refspec decides, as in jj. A remote may move or
        rewrite what it holds, so neither the conflict nor the
        fast-forward refusal applies here, as in jj, and a `before_write`
        hook's refusal is only a warning.
        """
        self._check_writable("fetch")
        fresh = self._fresh()
        with fresh.atomic(f"fetch from git remote(s) {remote}",
                          allow_conflicts=True, allow_nonff=True, refusable=False) as atomic:
            stats = atomic.transaction.git_fetch(
                self.settings, [remote], None if bookmarks is None else list(bookmarks),
                None if tags is None else list(tags), tracked=tracked)
        self.reload()
        return Fetched(remote, tuple(stats.failed_ref_names),
                       len(stats.abandoned_commits), stats.rewritten_commits)

    def import_git_refs(self) -> Imported:
        """`jj git import`, as its own operation: take in what Git's refs
        say now. Git may have moved or rewritten anything, so, as for
        `fetch`, neither the conflict nor the fast-forward refusal
        applies, and a `before_write` hook's refusal is only a
        warning.

        A colocated repository does this with every snapshot, so there
        it finds nothing left to import."""
        self._check_writable("import_git_refs")
        with self._inner.atomic("import git refs", allow_conflicts=True, allow_nonff=True,
                                refusable=False) as atomic:
            stats = atomic.transaction.git_import_refs()
        self.reload()
        return Imported(tuple(stats.failed_ref_names), len(stats.abandoned_commits),
                        stats.rewritten_commits)

    def export_git_refs(self) -> Exported:
        """`jj git export`, as its own operation: write bookmarks and
        tags to Git's refs. A colocated repository does this at the end
        of every write already."""
        self._check_writable("export_git_refs")
        with self._inner.atomic("export git refs") as atomic:
            stats = atomic.transaction.git_export_refs()
        self.reload()
        return Exported(tuple(name for name, _why in stats.failed_bookmarks),
                        tuple(name for name, _why in stats.failed_tags))

    def push(self, bookmarks: str | Iterable[str] = (), *, tags: str | Iterable[str] = (),
             remote: str | None = None, revisions: RevsetLike | None = None,
             changes: RevsetLike | None = None, named: Mapping[str, RevsetLike] | None = None,
             tracked: bool = False, all: bool = False, deleted: bool = False,
             allow_empty_description: bool = False, allow_conflicts: bool = False,
             allow_private: bool = False, options: Sequence[str] = (),
             dry_run: bool = False) -> Pushed:
        """`jj git push`, as its own operation: ``repo.push("main")``.

        `bookmarks` and `tags` are names or jj string patterns
        (``glob:``, ``exact:``, ``substring:``). `revisions` pushes the
        tracked bookmarks and tags on those commits, `changes` creates a ``push-<change id>``
        bookmark for each commit, and `named` creates the bookmarks it
        maps. `tracked`, `all` and `deleted` are jj's bulk forms. With
        none of these, jj's default applies: those on
        ``revsets.git-push``.

        `remote` defaults as in jj: ``git.push``, else the only remote,
        else ``origin``. One call pushes to one remote, so a
        ``git.push`` that names several needs `remote`. Commits that
        ``revsets.git-sign-on-push`` names are signed first, as an
        operation of their own. jj refuses to publish a commit with no
        description, no author, conflicts or matching
        ``git.private-commits``; the `allow_*` flags lift each. A ref
        named outright that jj will not push raises
        `PushRefused`, and nothing is sent.

        The `pre_push` and `post_push` hooks run, and the git
        ``pre-push`` hook when ``pyjj.git-push-hooks`` is set. `dry_run`
        plans and runs the `pre_push` hooks, then stops. Nothing to
        send, or every ref rejected, writes no operation.

        A remote with mirrors (config ``pyjj.mirrors``) is mirrored
        last, as `mirror` does, also when there was nothing to send. A
        mirror that fails raises nothing: `Pushed.mirrored` says so, and
        the ``pyjj`` logger warns.
        """
        self._check_writable("push")
        def names(given: str | Iterable[str]) -> tuple[str, ...]:
            return (given,) if isinstance(given, str) else tuple(given)

        request = _push.Request(
            bookmarks=names(bookmarks), tags=names(tags),
            revisions=() if revisions is None else (_text(revisions),),
            changes=() if changes is None else (_text(changes),),
            named=tuple(f"{_ref_names.symbol(name)}={_text(rev)}"
                        for name, rev in (named or {}).items()),
            all=all, tracked=tracked, deleted=deleted,
            allow_empty=allow_empty_description, allow_conflicts=allow_conflicts,
            allow_private=allow_private)
        fresh = self._fresh().snapshot()
        settings, base = self.settings, fresh._repo
        notices: list[_push.Notice] = []
        remotes = _push.remotes_to_push(base, settings, None if remote is None else [remote],
                                        notices.append)
        if len(remotes) > 1:
            raise _session.PyjjError(f"{', '.join(remotes)} are several remotes; "
                                     "push to one at a time with remote=")
        # A mirror set up wrong is refused before anything is sent.
        _mirror.urls(base, settings, remotes[0])
        planned = _push.plan(base, settings, remotes, request, notices.append)
        if not dry_run:
            signing = _push.to_sign(base, settings, planned)
            if signing.commits:
                with fresh.atomic("sign commits before push", allow_conflicts=True) as atomic:
                    rewritten = _signing.rewrite(atomic.transaction, signing.commits, "force")
                    atomic._finish(*(commit for _old, commit in rewritten.targets))
                planned = _push.after_signing(planned, rewritten)
                base = fresh._repo
                self.reload()
        updates = tuple(PushUpdate.from_raw(u) for push in planned.pushes for u in push.updates)
        skipped = tuple(n.text for n in notices if n.level is _push.Level.WARNING)

        def result(pushed: Sequence[str] = (), rejected: Sequence[str] = ()) -> Pushed:
            return Pushed(remotes[0], updates, tuple(pushed), tuple(rejected), skipped, dry_run)

        def mirrored(pushed: Pushed) -> Pushed:
            known = {u.before.hex() for push in planned.pushes for u in push.updates if u.before}
            done = _mirror.sync(fresh.workspace, base, settings, remotes[0], known=known)
            _mirror.log_failures(done)
            return replace(pushed, mirrored=done)

        if not planned.pushes:
            return result() if dry_run else mirrored(result())
        (outgoing,) = planned.pushes
        if settings.get_bool("pyjj.git-push-hooks"):
            _push.run_git_pre_push(fresh.workspace, base, outgoing)
        self._push_hooks(_extensions.HookPoint.PRE_PUSH, fresh, base, result())
        if dry_run:
            return result()
        try:
            with fresh.atomic(_push.description(request, planned.pushes),
                              allow_conflicts=True, refusable=False) as atomic:
                tx = atomic.transaction
                for bookmark, target in planned.created.items():
                    tx.set_bookmark(bookmark, target)
                stats = _push.send(tx, settings, outgoing, options)
                sent = result(stats.pushed,
                              [ref for ref, _ in [*stats.rejected, *stats.remote_rejected]])
                if not stats.pushed:
                    # Nothing reached the remote, so there is nothing to record.
                    raise _NothingSent
        except _NothingSent:
            pass
        else:
            self.reload()
        self._push_hooks(_extensions.HookPoint.POST_PUSH, fresh, self.raw, sent)
        return mirrored(sent)

    def mirror(self, remote: str = "origin", *, force: bool = False,
               dry_run: bool = False) -> tuple[Mirrored, ...]:
        """Make every mirror of `remote` hold its branches and tags.

        Mirrors are Git URLs in config ``pyjj.mirrors.<remote>``. `push`
        does this by itself; call it to fill a new mirror, or to bring
        over what others pushed. A ref that moved on the mirror on its
        own is left alone, unless `force`. One `Mirrored` for each
        mirror says what moved, and a mirror that fails raises nothing.
        """
        fresh = self._fresh()
        return _mirror.sync(fresh.workspace, fresh._repo, self.settings, remote,
                            force=force, dry_run=dry_run)

    def _push_hooks(self, point: _extensions.HookPoint, fresh: _session.Repo,
                    raw: ReadonlyRepo, pushed: Pushed) -> None:
        if not _extensions.has_hooks(point, self.settings):
            return
        _extensions.run_hooks(point, _extensions.PushContext(
            self.settings, fresh.workspace, None, repo=raw, remote=pushed.remote,
            updates=pushed.updates,
            dry_run=pushed.dry_run, pushed=pushed.pushed, rejected=pushed.rejected))

    def undo(self) -> None:
        """`jj undo`, as its own operation. Repeated, it steps further
        back, as jj's does; `redo` steps forward again."""
        self._jump("undo")

    def redo(self) -> None:
        """`jj redo`, as its own operation."""
        self._jump("redo")

    def _jump(self, which: Literal["undo", "redo"]) -> None:
        self._check_writable(which)
        # A restored view may hold conflicts the current one does not;
        # jj restores them rather than refusing.
        with self._inner.atomic(which, allow_conflicts=True) as atomic:
            step = atomic.transaction.undo if which == "undo" else atomic.transaction.redo
            # The description names the target operation, and the next
            # undo reads it from there to keep stepping back.
            _, _, atomic.operation_description = step(self.workspace_name)

    def restore_operation(self, operation: Operation | str, *,
                          what: Iterable[RestoreWhat] = ("repo", "remote-tracking"),
                          allow_cross_workspace: bool = False) -> None:
        """`jj op restore OPERATION`: make the repository as `operation`
        left it, as a new operation. Names as for `at`.

        `what` is jj's ``--what``: ``"repo"`` for commits, local refs and
        working copies, ``"remote-tracking"`` for what the remotes were
        last seen to hold. Restoring only ``"repo"`` keeps what a fetch
        learned since.

        Workspaces share the operation log. A restore that takes back
        what another workspace did since `operation` raises
        `CrossWorkspaceError`, unless `allow_cross_workspace`;
        `revert_operation` takes back one operation and keeps the rest.
        """
        self._check_writable("restore_operation")
        name = operation.id if isinstance(operation, Operation) else operation
        target = self._operation(operation)
        parts = _what(what)
        with self._inner.atomic(f"restore operation {name}", allow_conflicts=True) as atomic:
            if "repo" in parts and not allow_cross_workspace:
                _neighbours.check_restore(self._raw_repo, target, self.workspace_name)
            atomic.transaction.restore_operation(target, parts)

    def revert_operation(self, operation: Operation | str = "@", *,
                         what: Iterable[RestoreWhat] = ("repo", "remote-tracking")) -> None:
        """`jj op revert OPERATION`: take back one operation's changes
        and keep everything after it, as a new operation. `restore_operation`
        instead returns to that state and drops what came after. `what`
        is as for `restore_operation`."""
        self._check_writable("revert_operation")
        target = self._operation(operation)
        with self._inner.atomic("revert operation", allow_conflicts=True) as atomic:
            atomic.operation_description = atomic.transaction.revert_operation(
                target, _what(what))

    def abandon_operations(self, operations: Operation | str) -> AbandonedOperations:
        """`jj op abandon`: drop operations from the log, keeping the
        repository as it is. `operations` is one operation, or jj's
        range text ``"FROM..TO"`` with either end left out for the root
        or the current operation. It edits the log rather than adding an
        operation, and refuses the current one, the root and a merge."""
        self._check_writable("abandon_operations")
        text = operations.id if isinstance(operations, Operation) else operations
        stats = self.workspace.op_abandon(text)
        self.reload()
        return AbandonedOperations(stats.abandoned_count, stats.rewritten_count)

    def operation_diff(self, operation: Operation | str = "@", *,
                       since: Operation | str | None = None,
                       changes_in: RevsetLike | None = None) -> OperationDiff:
        """What `operation` changed: `jj op diff`. Against `since` when
        given, else against the operation's parents merged.

        `changes_in` limits which changed commits are listed one by one,
        by default ``revsets.op-diff-changes-in``; the rest are counted
        in `OperationDiff.hidden` and `visible`. Commits read as of
        `operation`, from a view pinned there.
        """
        target = self._operation(operation)
        if since is not None:
            base = self._operation(since)
        elif target.parent_ids:
            base = self.raw.merge_operations(target.parents())
        else:
            raise ValueError("the root operation has no parent; name one with since=")
        after_repo = self.raw.load_at_operation(target)
        raw = after_repo.operation_diff(
            self.raw.load_at_operation(base), self.settings,
            None if changes_in is None else _text(changes_in))
        view = Repo._pinned(self.workspace, self.settings, after_repo)

        def commits(raws: list[_bindings.Commit]) -> tuple[Commit, ...]:
            return tuple(view._commit(c) for c in raws)

        def state(side: _bindings.RefTargetSummary) -> RefState:
            tracked = None if side.state is None else side.state == "tracked"
            return RefState(commits(side.commits), commits(side.removed_commits),
                            side.conflict, tracked)

        def moves(changes: list[_bindings.RefChange]) -> tuple[RefMove, ...]:
            return tuple(RefMove(c.name, c.remote, state(c.before), state(c.after))
                         for c in changes)

        return OperationDiff(
            tuple(ChangeEdit(commits(c.added), commits(c.removed)) for c in raw.changes),
            moves(raw.changed_working_copies), moves(raw.changed_local_bookmarks),
            moves(raw.changed_local_tags), moves(raw.changed_remote_bookmarks),
            moves(raw.changed_remote_tags), raw.elided_newly_hidden, raw.elided_newly_visible)

    def _operation(self, operation: Operation | str) -> _bindings.Operation:
        if isinstance(operation, Operation):
            return operation.raw
        return self.raw.resolve_operation(operation)

    @property
    def backend(self) -> str:
        """`jj util backend name`: the commit store's format, ``"git"``
        for every repository `pyjj.init` and `pyjj.clone` make."""
        return self.raw.backend_name

    def gc(self, *, keep: timedelta = timedelta(days=14)) -> None:
        """`jj util gc`: delete operations and objects nothing reaches,
        once they are older than `keep`. jj keeps two weeks, because a
        concurrent process may not have referenced its new objects yet;
        ``keep=timedelta(0)`` is ``--expire=now``. Refused on a view
        `at` a past operation, which would sweep what came after it."""
        self._check_live("gc")
        self.reload()
        self.raw.gc(keep.total_seconds())

    def converge(self, revisions: RevsetLike | None = None, *,
                 author: Signature | None = None, description: str | None = None,
                 parents: RevsetLike | None = None) -> Commit | None:
        """`jj converge -r REVISIONS`: merge the versions of a divergent
        change into one commit, as one operation. `revisions` defaults
        to `revsets.converge`.

        Where jj would ask which author, description or parents to keep,
        pass that one; `ConvergeRefused.missing` names what was left
        open. It is also raised when the revisions hold several
        divergent changes. Returns the converged commit, or `None` when
        nothing there is divergent.
        """
        self._check_writable("converge")
        self.reload()
        search = (_text(revisions) if revisions is not None
                  else self.config("revsets.converge") or "none()")
        found = _converge.divergent(self.raw, self.settings, search)
        if not found:
            return None
        change = _converge.only(found)
        solved = _converge.solve(
            self.raw, change, author=None if author is None else author.raw,
            description=description,
            parents=None if parents is None else [c.raw.id for c in self._evaluate(_text(parents))])
        short = ChangeId.from_raw(change.change_id).short(12)
        with self._inner.atomic(f"converge {short} with {len(change.commits)} predecessors",
                                allow_conflicts=True) as atomic:
            atomic._guard(self.raw.revset(self.settings, search))
            converged, _ = atomic.transaction.apply_converge_solution(
                solved.author, solved.description, solved.parents, solved.tree,
                change.change_id, [c.id for c in change.commits])
            atomic.transaction.rebase_descendants()
        return self.wrap(converged)

    def bisect(self, revisions: RevsetLike,
               test: Sequence[str] | Callable[[Commit], bool | None], *,
               find_good: bool = False, trust_endpoints: bool = False,
               check_out: bool = True, isolated: bool = False,
               sandbox: bool = False) -> Bisected[Commit]:
        """`jj bisect run --range REVISIONS`: find the first bad commit.

        `test` judges one revision. A function returns `True` for good,
        `False` for bad and `None` to skip it; an exception it raises
        stops the search and propagates. An argv is run in the
        workspace root with ``JJ_BISECT_TARGET`` set, and its exit
        status decides: 0 good, 125 skip, 127 abort, anything else bad.

        The heads of `revisions` are assumed bad and the parents of its
        roots good. Unless `trust_endpoints`, those are tested first,
        and one that disagrees raises `pyjj.bisect.PreconditionFailed`.
        With `check_out`, each revision is checked out as ``@`` first,
        one operation each, as jj does; without it nothing is written,
        and a function reads the commit itself. `find_good` looks for
        the first good revision instead.

        `isolated` runs an argv in a scratch checkout, as `run_each` does,
        in place of the workspace: ``@`` stays, and nothing is written.
        `sandbox` does that too, and shows the command the checkout at the
        workspace's own path (see `run_each`).
        """
        self._check_live("bisect")
        isolated = isolated or sandbox
        if isolated and callable(test):
            raise _session.PyjjError("isolated runs a command; a function reads "
                                     "the commit itself, with check_out=False")
        bisector = _bindings.Bisector(self.raw, self.settings, [_text(revisions)])
        root = self.root

        def evaluate(item: _bisect.Check | _bisect.Candidate) -> _bisect.Evaluation:
            if check_out and not isolated:
                with self._inner.atomic(
                        f"Updated to revision {item.commit.id.hex()} for bisection") as atomic:
                    atomic.new(item.commit, advance=False)
            commit = self.wrap(item.commit)
            if callable(test):
                verdict = test(commit)
                evaluation: _bisect.Evaluation = (
                    "skip" if verdict is None else "good" if verdict else "bad")
            elif isolated:
                done, = _run.execute(self.workspace, [item.commit], test, discard=True,
                                     capture=False, env={"JJ_BISECT_TARGET": commit.id},
                                     sandbox=sandbox)
                evaluation = _bisect.evaluation_for(done.returncode or 0)
            else:
                env = {**os.environ, "JJ_BISECT_TARGET": commit.id}
                evaluation = _bisect.evaluation_for(
                    subprocess.run(list(test), cwd=root, env=env, check=False).returncode)
            self.reload()
            return evaluation

        result = _bisect.search(bisector, evaluate, find_good=find_good,
                                verify=not trust_endpoints)
        return Bisected(BisectOutcome(result.outcome),
                        tuple(self.wrap(c) for c in result.commits),
                        tuple(self.wrap(c) for c in result.possibly))

    @contextmanager
    def transaction(self, description: str, *,
                    allow_conflicts: bool = False,
                    allow_immutable: bool = False,
                    allow_nonff: bool = False) -> Iterator[Transaction]:
        """Everything in the block becomes one operation, or nothing does.

        `description` is what `jj op log` shows for it. The working copy
        is snapshotted first. On a clean exit the operation is written,
        this repository reloads, and the working copy on disk follows
        `@` if the block moved it. Any exception discards the block.

        A block is refused, and discarded, when it introduces a conflict
        (`allow_conflicts`), rewrites an immutable commit
        (`allow_immutable`) or moves a published trunk backwards
        (`allow_nonff`), and when a `before_write` hook refuses it.
        """
        self._check_writable("transaction")
        tx: Transaction | None = None
        try:
            with self._inner.atomic(description, allow_conflicts=allow_conflicts,
                                    allow_immutable=allow_immutable,
                                    allow_nonff=allow_nonff) as atomic:
                tx = Transaction(self, atomic)
                self._open = tx
                try:
                    yield tx
                finally:
                    tx._closed = True
                    self._open = None
        finally:
            # After the block has fully ended: the discard sets
            # `rolled_back` on the way out.
            if tx is not None:
                tx._release()


class PendingRepo:
    """A transaction's state before it is written, read-only: what a
    `before_write` hook sees as `WriteContext.after`.

    It reads like a `Repo` -- `revs`, ``[...]``, `get`, `working_copy`,
    `bookmarks`, `tags` -- so one hook body reads either side of a
    write. It has no verbs: a hook judges a write, it does not add to
    it. The view ends when the hook dispatch returns; reading it, or a
    revset over it, afterwards raises `PyjjError`.
    """

    _in_block = True

    def __init__(self, transaction: _bindings.Transaction, base: ReadonlyRepo,
                 workspace: Workspace, settings: UserSettings) -> None:
        self._held: _bindings.Transaction | None = transaction
        self._base = base
        self._workspace = workspace
        self._settings = settings

    def __repr__(self) -> str:
        state = "ended" if self._held is None else "pending"
        return f"<pyjj.PendingRepo {state} on {self.root}>"

    @property
    def raw(self) -> _bindings.Transaction:
        """The binding `Transaction`. Writing through it joins the write
        being judged; a hook has no business doing that."""
        if self._held is None:
            raise _session.PyjjError(
                "the pending write this view showed has been judged; "
                "read what you need inside the hook")
        return self._held

    @property
    def workspace(self) -> Workspace:
        return self._workspace

    @property
    def settings(self) -> UserSettings:
        return self._settings

    @property
    def root(self) -> Path:
        return Path(self._workspace.workspace_root)

    @property
    def workspace_name(self) -> str:
        return self._workspace.workspace_name

    @property
    def _raw_repo(self) -> ReadonlyRepo:
        # The transaction's commits are in the store, so the base finds
        # them by id; it stays readable after the view ends.
        return self._base

    def _release(self) -> None:
        # A binding transaction may be freed only on the thread that made
        # it, and a hook can keep this view, or a commit read through it.
        self._held = None

    def _commit(self, raw: _bindings.Commit) -> Commit:
        return Commit(raw, self)

    def _evaluate(self, expression: str) -> list[Commit]:
        try:
            ids = self.raw.revset(self.settings, expression)
        except _bindings.JjError as e:
            e.add_note(f"revset {expression!r}")
            raise
        return [self._commit(self._base.get_commit(i)) for i in ids]

    def _graph(self, expression: str, limit: int | None) -> list[GraphRow]:
        raise TypeError(f"revset {expression!r}: a graph is drawn from a Repo, "
                        "not from a pending write")

    def revs(self, revisions: RevsetLike = "all()") -> Revset:
        """A revset over the pending state."""
        return Revset(_text(revisions), self)

    def __getitem__(self, revision: RevsetLike) -> Commit:
        text = _text(revision)
        return _single(text, _unknown_is_lookup(self._evaluate, text))

    def get(self, revision: RevsetLike) -> Commit | None:
        """As `Repo.get`."""
        return _get(self, revision)

    @property
    def working_copy(self) -> Commit:
        """`@` as the write leaves it."""
        return self["@"]

    @property
    def bookmarks(self) -> Bookmarks:
        """Local bookmarks as the write leaves them."""
        return Bookmarks(self)

    @property
    def tags(self) -> Tags:
        """Local tags as the write leaves them."""
        return Tags(self)


class Transaction:
    """The verbs of one `Repo.transaction` block.

    Verbs take jj's argument names and accept a revset string, a
    `Revset` or a `Commit` wherever jj takes a revision. Each returns
    the commits it wrote.

    **Revisions resolve against the transaction**, so `"@-"` after a
    `squash` names the squashed result. **A `Commit` follows its
    change**: a `Commit` a verb earlier in the block replaced still
    names the current version of that change, so passing back what a
    verb returned does what it reads as. Following fails when the change
    became divergent or was abandoned.

    **`paths` are files or directories**, repository-relative, matched
    as prefixes -- not jj filesets, and not relative to the current
    directory. `None` means every path and `[]` means none.
    """

    def __init__(self, repo: Repo, atomic: _session.Atomic) -> None:
        self._repo = repo
        self._held: _session.Atomic | None = atomic
        self._closed = False
        self._rolled_back = False

    def __repr__(self) -> str:
        state = "closed" if self._closed else "open"
        return f"<pyjj.Transaction {state} on {self._repo.root}>"

    # ---- down-casts ---------------------------------------------------

    @property
    def raw(self) -> _bindings.Transaction:
        """The binding `Transaction`. Work done through it joins this
        block, and is written or discarded with it."""
        return self._atomic.transaction

    @property
    def settings(self) -> UserSettings:
        return self._repo.settings

    @property
    def _in_block(self) -> bool:
        return not self._closed

    @property
    def _raw_repo(self) -> ReadonlyRepo:
        # The block's base. Commits the block writes go to the same
        # store, so lookups by id see them too.
        return self._repo._raw_repo

    @property
    def rolled_back(self) -> bool:
        """Whether the block ended by discarding its work."""
        return self._held.rolled_back if self._held is not None else self._rolled_back

    @property
    def _atomic(self) -> _session.Atomic:
        if self._held is None:
            raise _session.PyjjError("the transaction has ended")
        return self._held

    def _release(self) -> None:
        """Drop the binding transaction once the block has ended.

        Commits the block returned keep this object alive, and the
        binding transaction may be freed only on the thread that made
        it: for `pyjj.aio`, a pinned thread the commits outlive.
        """
        if self._held is not None:
            self._rolled_back = self._held.rolled_back
            self._held = None

    # ---- reading, as of now ---------------------------------------------

    def _commit(self, raw: _bindings.Commit) -> Commit:
        return Commit(raw, self)

    def _evaluate(self, expression: str) -> list[Commit]:
        if self._closed:
            # Commits a verb returned outlive the block; their reads
            # answer from the repository the block wrote to.
            return self._repo._evaluate(expression)
        ids = self._revset_ids(expression)
        return [self._commit(self._raw_repo.get_commit(i)) for i in ids]

    def _revset_ids(self, expression: str) -> list[_bindings.CommitId]:
        self._check_open()
        try:
            return self.raw.revset(self.settings, expression)
        except _bindings.JjError as e:
            e.add_note(f"revset {expression!r}")
            raise

    def _graph(self, expression: str, limit: int | None) -> list[GraphRow]:
        if self._closed:
            return self._repo._graph(expression, limit)
        # The binding draws graphs from a ReadonlyRepo only.
        raise TypeError(f"revset {expression!r}: a graph is drawn from a Repo, "
                        "not inside a transaction; read it after the block")

    def revs(self, revisions: RevsetLike = "all()") -> Revset:
        """A revset over the block's current state. Commits passed in
        follow their changes, as verb arguments do. After the block it
        is a revset over the `Repo`."""
        if self._closed:
            return self._repo.revs(revisions)
        if isinstance(revisions, str | Revset):
            return Revset(_text(revisions), self)
        return Revset(_text(self._resolve_all(revisions)), self)

    def __getitem__(self, revision: RevsetLike) -> Commit:
        return self._resolve(revision)

    @property
    def bookmarks(self) -> MutableBookmarks:
        """Local bookmarks as of now. Assign a revision to set one,
        `del` to delete it."""
        return MutableBookmarks(self)

    @property
    def tags(self) -> MutableTags:
        """Local tags as of now, set and deleted like `bookmarks`."""
        return MutableTags(self)

    def track(self, name: str, remote: str) -> None:
        """`jj bookmark track NAME --remote REMOTE`: the local bookmark
        follows ``name@remote`` from the next fetch on, and push compares
        against it. Tracking can move the local bookmark, so a block
        that tracks a published trunk may need `allow_nonff`."""
        self.raw.git_track_remote_bookmark(remote, name)

    def untrack(self, name: str, remote: str) -> None:
        """`jj bookmark untrack NAME --remote REMOTE`."""
        self.raw.git_untrack_remote_bookmark(remote, name)

    def track_tag(self, name: str, remote: str) -> None:
        """`jj tag track NAME --remote REMOTE`: the local tag follows
        ``name@remote`` from the next fetch on."""
        self.raw.git_track_remote_tag(remote, name)

    def untrack_tag(self, name: str, remote: str) -> None:
        """`jj tag untrack NAME --remote REMOTE`."""
        self.raw.git_untrack_remote_tag(remote, name)

    def forget_bookmark(self, name: str, *, include_remotes: bool = False) -> None:
        """`jj bookmark forget NAME`: delete the local bookmark and stop
        tracking it, so the next push does not delete it on a remote,
        as `del tx.bookmarks[name]` would. `include_remotes` also drops
        the remote bookmarks, until the next fetch brings them back.
        Raises `KeyError` when there is no such local bookmark."""
        if name not in self.bookmarks:
            raise KeyError(name)
        self.raw.delete_bookmark(name)
        for ref in self._repo.raw.remote_bookmarks():
            if ref.name != name:
                continue
            if include_remotes:
                self.raw.remove_remote_bookmark(ref.remote, name)
            elif ref.tracked and ref.remote != _ref_names.GIT_REMOTE:
                # jj cannot untrack the git remote, which mirrors every
                # exported bookmark; leaving it is what jj does.
                self.raw.git_untrack_remote_bookmark(ref.remote, name)

    # ---- argument handling ------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise _session.PyjjError("the transaction has ended")

    def _resolve(self, revision: RevsetLike) -> Commit:
        """Exactly one commit, as of now."""
        self._check_open()
        if isinstance(revision, Commit):
            return self._follow(revision)
        text = _text(revision)
        return _single(text, _unknown_is_lookup(self._evaluate, text))

    def _resolve_all(self, revisions: RevsetLike) -> list[Commit]:
        self._check_open()
        if isinstance(revisions, Commit):
            return [self._follow(revisions)]
        if isinstance(revisions, str | Revset | _Ref | WorkspaceRef):
            return self._evaluate(_text(revisions))
        # Each item on its own: a Commit follows its change, the rest are
        # evaluated now. _text refuses what is not a revision.
        found: list[Commit] = []
        for item in revisions:
            found.extend(self._resolve_all(item) if isinstance(item, Commit)
                         else self._evaluate(_text([item])))
        return list(dict.fromkeys(found))

    def _follow(self, commit: Commit) -> Commit:
        """`commit`, or the version of its change the block has now."""
        if self._revset_ids(f"{commit.id} & visible()"):
            return self._commit(commit.raw)
        current = self._revset_ids(f"change_id({commit.change_id}) & visible()")
        if len(current) != 1:
            state = "was abandoned" if not current else "became divergent"
            raise _session.RevisionError(
                f"{commit} was rewritten in this block and its change {state}; "
                "name the revision again")
        return self._commit(self._raw_repo.get_commit(current[0]))

    def _ids(self, commits: Sequence[Commit]) -> list[_bindings.CommitId]:
        return [commit.raw.id for commit in commits]

    def _done(self, raw: _bindings.Commit | Sequence[_bindings.Commit]) -> list[Commit]:
        raws = [raw] if isinstance(raw, _bindings.Commit) else raw
        return [self._follow(self._commit(r)) for r in raws]

    # ---- verbs --------------------------------------------------------------

    def describe(self, revision: RevsetLike, message: str) -> Commit:
        """`jj describe -r REVISION -m MESSAGE`. Both are required, so
        clearing a description is the explicit ``describe(rev, "")``."""
        return self._done(self._atomic.describe(self._resolve(revision).raw, message=message))[0]

    @property
    def working_copy(self) -> Commit:
        """`@` as of now."""
        return self._resolve("@")

    def edit(self, revision: RevsetLike) -> Commit:
        """`jj edit REVISION`: make it the working-copy commit. The old
        one is abandoned when it is empty, undescribed and nothing else
        names it, as in jj."""
        target = self._resolve(revision)
        self._atomic._guard([target.raw])
        self.raw.edit(self._repo.workspace_name, target.raw)
        self.raw.rebase_descendants()
        return self._follow(target)

    def new(self, parents: RevsetLike | None = None, message: str | None = None, *,
            after: RevsetLike | None = None, before: RevsetLike | None = None,
            edit: bool = True) -> Commit:
        """`jj new PARENTS`: a commit on top of `parents` (default `@`),
        made `@` unless `edit=False` (`--no-edit`).

        `after` (`-A`) or `before` (`-B`) instead inserts it into the
        graph: what followed the insertion point is rebased onto it.
        """
        where = _placement(parents=parents, after=after, before=before)
        if where is None or where[0] == "parents":
            on = [c.raw for c in self._resolve_all(parents if parents is not None else "@")]
            return self._done(self._atomic.new(on, message=message, edit=edit))[0]
        base = self._insertion_parents(where)
        created = self._done(self._atomic.new(base, message=message, edit=False,
                                                advance=False))
        (inserted,) = self.rebase(revisions=created, **{where[0]: where[1]})
        return self.edit(inserted) if edit else inserted

    def _insertion_parents(self, where: tuple[str, RevsetLike]) -> list[_bindings.Commit]:
        """Where a new commit starts before `rebase` splices it in: on
        the `after` anchors, or on the parents of the `before` anchors."""
        anchors = self._resolve_all(where[1])
        if where[0] == "after":
            return [c.raw for c in anchors]
        return [p.raw for c in anchors for p in c.parents]

    def commit(self, message: str) -> Commit:
        """`jj commit -m MESSAGE`: describe `@`, start a new `@` on it.
        Returns the described commit, not the new empty one."""
        described = self.describe("@", message)
        self.new(described)
        return self._follow(described)

    def _selection(self, commit: Commit, paths: Sequence[str] | None,
                   hunks: Iterable[Hunk]) -> _bindings.MergedTree | None:
        """`commit`'s parents with only what `paths` and `hunks` select
        from it, or `None` when that is nothing.

        Hunks are found by id in `commit` as it is now, so hunks read
        from an earlier version of a followed commit still select.
        """
        ids: dict[str, list[str]] = {}
        for h in hunks:
            ids.setdefault(h.path, []).append(h.id)
        files = {path: _hunk.FileSpec.model_validate({"hunks": chosen})
                 for path, chosen in ids.items()}
        if paths:
            changed = [entry.path for entry in
                       commit.raw.diff_from_parents(self._raw_repo, list(paths))]
            for path in changed:
                files[path] = _hunk.FileSpec(action="keep")
        try:
            selected = _hunk.select_changes(
                self._raw_repo, commit.raw, _hunk.Spec(files=files, default="reset"))
        except ValueError as e:
            raise _session.PyjjError(f"{commit}: {e}") from e
        if not selected.overrides:
            return None
        return _hunk.selected_tree(self.raw, commit.raw, selected)

    def squash(self, revision: RevsetLike = "@", *, into: RevsetLike | None = None,
               paths: Sequence[str] | None = None, hunks: Iterable[Hunk] | None = None,
               keep_emptied: bool = False) -> Commit:
        """`jj squash -r REVISION --into INTO`: move the changes into
        another commit. `into` defaults to the only parent.

        `paths` (files or directories) and `hunks` (from
        `Commit.hunks`) narrow what moves; together they select both.
        Returns the destination as rewritten.
        """
        source = self._resolve(revision)
        destination = self._resolve(into) if into is not None else None
        if hunks is None:
            written = self._atomic.squash(
                source.raw, into=None if destination is None else destination.raw,
                paths=paths, keep_emptied=keep_emptied)
            return self._done(written)[0]
        if destination is None:
            destination = source.parent
        self._atomic._guard([source.raw, destination.raw])
        selected = self._selection(source, paths, hunks)
        builder = None if selected is None else self.raw.squash_selected(
            [(source.raw, selected)], destination.raw, keep_emptied=keep_emptied)
        if builder is None:
            raise _session.PyjjError(f"squash {source}: the selection names no change")
        written = builder.write(self._raw_repo)
        self._atomic._finish(written)
        return self._done(written)[0]

    def split(self, revision: RevsetLike = "@", *, paths: Sequence[str] | None = None,
              hunks: Iterable[Hunk] | None = None,
              message: str | None = None, parallel: bool = False) -> tuple[Commit, Commit]:
        """`jj split -r REVISION PATHS`: what `paths` and `hunks` select
        into the first commit, the rest into the second. Returns both.

        Name at least one of `paths` and `hunks`: jj's split without
        either is interactive, and there is no editor here.
        """
        if paths is None and hunks is None:
            raise _session.PyjjError("split needs paths or hunks to select the first commit")
        target = self._resolve(revision)
        if hunks is None:
            first, second = self._atomic.split(
                target.raw, paths=paths, message=message, parallel=parallel)
            one, two = self._done([first, second])
            return one, two
        self._atomic._guard([target.raw])
        selection = self._selection(target, paths, hunks)
        if selection is None:
            raise _session.PyjjError(f"split {target}: the selection names no change")
        builder = self.raw.rewrite_commit(self.settings, target.raw).set_tree(selection)
        if message is not None:
            builder.set_description(message)
        first = builder.write(self._raw_repo)
        rest = (self.raw.split_remainder_parallel(target.raw, first) if parallel
                else self.raw.split_remainder(target.raw, first))
        second = rest.write(self._raw_repo)
        self._atomic._finish(first, second)
        one, two = self._done([first, second])
        return one, two

    def abandon(self, revisions: RevsetLike, *, retain_bookmarks: bool = False,
                restore_descendants: bool = False) -> list[Commit]:
        """`jj abandon REVISIONS`. Bookmarks on them are deleted, unless
        `retain_bookmarks` moves them to the parents instead.

        `restore_descendants` keeps each descendant's files exactly as
        they are, rather than rebasing its changes onto the new parents
        (`--restore-descendants`). Returns what was abandoned.
        """
        targets = self._resolve_all(revisions)
        self._atomic._guard([c.raw for c in targets])
        if restore_descendants:
            self.raw.abandon_restoring_descendants(
                self._ids(targets), delete_abandoned_bookmarks=not retain_bookmarks)
            return targets
        for commit in targets:
            self.raw.abandon_commit(commit.raw)
        # jj_lib's default moves the bookmarks; jj's CLI deletes them.
        self.raw.rebase_descendants(delete_abandoned_bookmarks=not retain_bookmarks)
        return targets

    def absorb(self, revision: RevsetLike = "@", *, into: RevsetLike | None = None,
               paths: Sequence[str] | None = None) -> Absorbed:
        """`jj absorb --from REVISION --into INTO`: move each change into
        the ancestor that last touched those lines.

        `into` narrows the candidates (default: `mutable()`). Immutable
        destinations are refused unless the block allows them.
        """
        source = self._resolve(revision)
        if into is not None and not isinstance(into, str | Revset):
            into = _text(self._resolve_all(into))
        stats = self.raw.absorb(
            self.settings, source.raw, None if into is None else _text(into),
            None if paths is None else list(paths),
            check_immutable=not self._atomic._allow_immutable)
        self.raw.rebase_descendants()
        # The binding reports no source both when jj abandoned it and
        # when nothing moved; only visibility tells the two apart.
        if stats.source is not None:
            current: Commit | None = self._done(stats.source)[0]
        elif self._revset_ids(f"{source.id} & visible()"):
            current = source
        else:
            current = None
        return Absorbed(source=current, into=tuple(self._done(stats.destinations)),
                        rebased=stats.num_rebased)

    def rebase(self, *, revisions: RevsetLike | None = None,
               source: RevsetLike | None = None,
               branch: RevsetLike | None = None,
               onto: RevsetLike | None = None,
               after: RevsetLike | None = None,
               before: RevsetLike | None = None) -> list[Commit]:
        """`jj rebase`: one of `revisions` (`-r`), `source` (`-s`) or
        `branch` (`-b`), and one of `onto` (`-o`), `after` (`-A`) or
        `before` (`-B`), with jj's meaning for each. Returns the moved
        commits as they are now: with `source` or `branch`, the
        descendants that moved along too."""
        what = _exactly_one("revisions, source or branch",
                            revisions=revisions, source=source, branch=branch)
        where = _exactly_one("onto, after or before",
                             onto=onto, after=after, before=before)
        anchors = self._resolve_all(where[1])
        moving = self._resolve_all(what[1])
        if what[0] == "branch":
            moving = self._evaluate(
                f"roots(({_text(anchors)})..({_text(moving)}))")
        ids = self._ids(moving)
        moving_set = {c.id for c in moving}
        parents: list[_bindings.CommitId] = []
        children: list[_bindings.CommitId] = []
        if where[0] == "onto":
            parents = self._ids(anchors)
        elif where[0] == "after":
            parents = self._ids(anchors)
            children = [c.raw.id for c in self._evaluate(f"({_text(anchors)})+")
                        if c.id not in moving_set]
        else:
            children = self._ids(anchors)
            parents = list(dict.fromkeys(
                p for c in anchors for p in c.raw.parent_ids
                if p.hex() not in moving_set))
        # -A/-B rebase whatever followed the insertion point, so jj
        # checks those followers as well as the commits that move.
        followers = [self._raw_repo.get_commit(i) for i in children]
        self._atomic._guard([c.raw for c in moving] + followers)
        whole = what[0] != "revisions"
        self.raw.move_commits(target_commit_ids=[] if whole else ids,
                              target_root_ids=ids if whole else [],
                              new_parent_ids=parents, new_child_ids=children)
        self.raw.rebase_descendants()
        moved = [self._follow(c) for c in moving]
        # -s and -b move whole subtrees; the caller asked to move all of it.
        return self._evaluate(f"({_text(moved)})::") if whole else moved

    def restore(self, paths: Sequence[str] | None = None, *,
                into: RevsetLike = "@", from_: RevsetLike | None = None) -> Commit:
        """`jj restore --from FROM_ --into INTO [PATHS]`. `from_`
        defaults to the parents of `into`."""
        written = self._atomic.restore(
            None if paths is None else list(paths), into=self._resolve(into).raw,
            from_revision=None if from_ is None else self._resolve(from_).raw)
        return self._done(written)[0]

    def duplicate(self, revisions: RevsetLike, *, onto: RevsetLike | None = None,
                  after: RevsetLike | None = None,
                  before: RevsetLike | None = None) -> list[Commit]:
        """`jj duplicate REVISIONS`: each onto its own parents, or
        placed with one of `onto` (`-o`), `after` (`-A`) or `before`
        (`-B`). Edges among the duplicated commits are kept."""
        where = _placement(onto=onto, after=after, before=before)
        copies = self._done(self._atomic.duplicate([c.raw for c in self._resolve_all(revisions)]))
        if where is None:
            return copies
        return self.rebase(revisions=copies, **{where[0]: where[1]})

    def revert(self, revisions: RevsetLike, *, onto: RevsetLike | None = None,
               after: RevsetLike | None = None,
               before: RevsetLike | None = None) -> list[Commit]:
        """`jj revert -r REVISIONS`: the reverse of each, chained on
        `onto` (default `@`), or inserted with `after` (`-A`) or
        `before` (`-B`)."""
        where = _placement(onto=onto, after=after, before=before)
        if where is None or where[0] == "onto":
            start = self._resolve(onto if onto is not None else "@").raw
        else:
            base = self._insertion_parents(where)
            if len(base) != 1:
                raise _session.RevisionError(
                    f"revert {where[0]}=: the insertion point has {len(base)} "
                    "parents; the chain needs exactly one to start from")
            start = base[0]
        reverts = self._done(self._atomic.revert(
            [c.raw for c in self._resolve_all(revisions)], onto=start))
        if where is None or where[0] == "onto":
            return reverts
        return self.rebase(revisions=reverts, **{where[0]: where[1]})

    def resolve(self, revision: RevsetLike = "@",
                contents: Mapping[str, str | bytes] | None = None, *,
                take: Literal["ours", "theirs"] | None = None,
                paths: Sequence[str] | None = None) -> Commit:
        """`jj resolve`: settle conflicts in one commit, one rewrite.

        Either `contents`, the edited text of each path -- markers left
        in place keep that part conflicted, as in a working copy -- or
        `take`, which keeps one side of each path in `paths` (default:
        every conflicted path), as `jj resolve --tool :ours` and
        `:theirs` do. Returns the rewritten commit.
        """
        if (contents is None) == (take is None):
            raise _session.PyjjError("resolve takes exactly one of contents or take")
        if contents is not None and paths is not None:
            raise _session.PyjjError("paths goes with take; contents names its own paths")
        target = self._resolve(revision)
        self._atomic._guard([target.raw])
        if contents is not None:
            edited = {path: text.encode() if isinstance(text, str) else text
                      for path, text in contents.items()}
            builder = self.raw.resolve_conflicts(target.raw, edited)
        else:
            chosen = (list(paths) if paths is not None
                      else [path for path, *_ in target.raw.conflicted_paths()])
            builder = self.raw.pick_conflict_sides(
                target.raw, chosen, 0 if take == "ours" else 1)
        written = builder.write(self._raw_repo)
        self._atomic._finish(written)
        return self._done(written)[0]

    def fix(self, source: RevsetLike | None = None, *,
            fixer: Callable[[str, bytes], bytes | None] | None = None,
            paths: Sequence[str] | None = None, include_unchanged_files: bool = False,
            all_lines: bool = False) -> Fixed:
        """`jj fix -s SOURCE`: rewrite files in `source` and its
        descendants, by default `revsets.fix` (every mutable ancestor
        of ``@``).

        Without `fixer`, the `fix.tools` from config run, as in jj: a
        tool that fails is skipped for that file, and `Fixed.runs` says
        so. `all_lines` hands range-aware tools every line, not only the
        changed ones. `fixer(path, content)` replaces the tools: it
        returns the new content, or `None` to leave the file alone.

        Only files changed in their commit are fixed, unless
        `include_unchanged_files`. A fix reaches descendants that did
        not touch the file too, so it is not undone further up.
        """
        revset = (self._repo.config("revsets.fix") or "reachable(@, mutable())"
                  if source is None else _text(self._resolve_all(source)))
        tools = None if fixer is not None else _fix.configured(self.settings).tools
        chosen = None if paths is None else list(paths)
        files = self.raw.fix_enumerate(
            self.settings, revset=revset, paths=chosen,
            include_unchanged_files=include_unchanged_files,
            check_immutable=not self._atomic._allow_immutable)
        fixes: dict[str, bytes] = {}
        runs: list[_fix.ToolRun] = []
        if tools is not None:
            root = str(self._repo.root)
            commits = [c.raw for c in self._evaluate(f"({revset})::")]
            matches = {t.name: _fix.matched_paths(t, self.settings, root, commits)
                       for t in tools}
            for file in files:
                outcome = _fix.run([t for t in tools if file.path in matches[t.name]],
                                   file, root, all_lines=all_lines)
                runs.extend(outcome.runs)
                if outcome.content != file.content:
                    fixes[file.key] = outcome.content
        elif fixer is not None:
            for file in files:
                new = fixer(file.path, file.content)
                if new is not None and new != file.content:
                    fixes[file.key] = new
        summary = self.raw.fix_apply(self.settings, fixes, revset=revset, paths=chosen,
                                     include_unchanged_files=include_unchanged_files)
        self.raw.rebase_descendants()
        return Fixed(checked=summary.num_checked_commits,
                     fixed=tuple(self._done([self._raw_repo.get_commit(i)
                                             for i in summary.rewrites.values()])),
                     runs=tuple(runs))

    def run_each(self, command: Sequence[str] | Callable[[Path, Commit], bool | None],
                 revisions: RevsetLike | None = None, *, ignore_errors: bool = False,
                 keep_changes: bool = False, ignore_changes: bool = False,
                 restore_descendants: bool = False, subdirectory: str = "",
                 sparse: _run.Sparse = "copy", clean: bool = False,
                 jobs: int | None = None, sandbox: bool = False) -> Ran:
        """`jj run`: run `command` in a scratch checkout of each
        revision, by default `revsets.run` (every mutable ancestor of
        ``@``), and keep the tree each run leaves.

        `command` is an argv, run in `subdirectory` of the checkout with
        its output captured, or a function called with that directory
        and the revision; it fails by returning `False`. A failed run
        raises `RunFailed` and the block writes nothing, unless
        `ignore_errors` (keep going, drop that run's changes) or
        `keep_changes` (keep going, keep them). `ignore_changes` keeps
        no tree at all. `restore_descendants` keeps each descendant's
        content instead of rebasing it onto the new trees.

        Checkouts live under ``.jj/run`` and persist between runs;
        `clean` wipes them first, and `jobs` sizes the pool. `sandbox`
        shows an argv its checkout at the workspace's own path, through
        bubblewrap, so that build caches holding absolute paths stay
        valid; ``.jj`` and ``.git`` are hidden from it.
        """
        if ignore_changes and restore_descendants:
            raise _session.PyjjError("ignore_changes cannot go with restore_descendants")
        targets = self._resolve_all(
            revisions if revisions is not None
            else self._repo.config("revsets.run") or "reachable(@, mutable())")
        if not ignore_changes:
            self._atomic._guard([c.raw for c in targets])
        action: Sequence[str] | Callable[[Path, _bindings.Commit], bool | None]
        if callable(command):
            function = command

            def call(path: Path, raw: _bindings.Commit) -> bool | None:
                return function(path, self._commit(raw))

            action, spec = call, getattr(command, "__name__", "function")
        else:
            action = list(command)
            spec = " ".join(action)
        outcomes = _run.execute(
            self._repo.workspace, [c.raw for c in targets], action,
            jobs=_run.jobs(self.settings, jobs), clean=clean,
            sparse=_run.sparsity(self._repo.workspace, sparse), subdir=subdirectory,
            keep_changes=keep_changes, sandbox=sandbox)
        done: list[_run.Outcome] = []
        trees: dict[str, _bindings.TreeId] = {}
        for outcome in outcomes:
            if outcome.failed and not ignore_errors and not keep_changes:
                outcomes.close()
                raise _run.RunFailed(spec, outcome)
            done.append(outcome)
            if outcome.tree is not None and not ignore_changes:
                trees[outcome.commit.id.hex()] = outcome.tree
        rewritten = rebased = 0
        if trees:
            rewritten, rebased = self.raw.run_rewrite(
                [c.raw.id for c in targets], trees, restore_descendants=restore_descendants)
        return Ran(tuple(RunResult(self._follow(self._commit(o.commit)), o.returncode,
                                   o.stdout, o.stderr, o.commit.id.hex() in trees)
                         for o in done), rewritten, rebased)

    def parallelize(self, revisions: RevsetLike = "@") -> list[Commit]:
        """`jj parallelize REVISIONS`: make a chain siblings.

        A target that sat on another target takes that one's parents
        instead, so the targets stop depending on each other; each keeps
        only its own changes. A commit that followed a target takes that
        target and the targets it descended from as parents, so it keeps
        all it had. Returns the targets as they are now.
        """
        # One evaluation orders them children first, whatever the input.
        targets = self._evaluate(_text(self._resolve_all(revisions)))
        union = _text(targets)
        followers = self._evaluate(f"children({union}) ~ ({union})")
        moves = _parallelize.plan(
            [(c.id, [p.id for p in c.parents]) for c in targets],
            [(c.id, [p.id for p in c.parents]) for c in followers])
        by_id: dict[str, Commit] = {c.id: c for c in [*targets, *followers]}
        self._atomic._guard([by_id[i].raw for i in moves.needs_rewrite])
        written: dict[str, _bindings.Commit] = {}
        # Parents first, so each one's new id is known when it is needed.
        for commit in reversed(self._evaluate(f"({union}) | ({_text(followers)})")):
            old = [p.id for p in commit.parents]
            new = list(moves.parents.get(commit.id, old))
            if new == old and not any(p in written for p in old):
                continue
            written[commit.id] = self.raw.rebase(commit.raw, [
                written[p].id if p in written else _bindings.CommitId(p) for p in new])
        self.raw.rebase_descendants()
        return [self._follow(c) for c in targets]

    def set_executable(self, paths: Sequence[str], executable: bool = True, *,
                       revision: RevsetLike = "@") -> Commit:
        """`jj file chmod x PATHS -r REVISION`, or `n` with
        ``executable=False``: set the executable bit on every file under
        `paths`, in one rewrite. A path that matches no file warns, as
        jj does. Returns the rewritten commit."""
        target = self._resolve(revision)
        files = target.raw.list_files(list(paths))
        unmatched = [p for p in paths
                     if not any(f == p or f.startswith(f"{p.rstrip('/')}/") for f in files)]
        if unmatched:
            warnings.warn(f"no matching entries for paths: {', '.join(unmatched)}",
                          stacklevel=2)
        if not files:
            return target
        self._atomic._guard([target.raw])
        current = target.raw
        for path in files:
            current = self.raw.set_executable(current, path, executable).write(self._raw_repo)
        self._atomic._finish(current)
        return self._done(current)[0]

    def write_files(self, contents: Mapping[str, str | bytes | None], *,
                    revision: RevsetLike = "@",
                    restore_descendants: bool = False) -> Commit:
        """Set file content in `revision`, in one rewrite: each path
        gets its bytes (a `str` is written as UTF-8), and `None`
        removes it. What `jj file edit` does once the editor closes.

        A conflicted path takes the content as it stands; markers in it
        are plain text here. To resolve part of a conflict through its
        markers, use `resolve`. Descendants are rebased, or keep their
        files as they are with `restore_descendants`. Returns the
        rewritten commit.
        """
        target = self._resolve(revision)
        for path in contents:
            if target.raw.file_kind(path) == "dir":
                raise _session.PyjjError(f"write_files: {path} is a directory")
        overlay = {path: text.encode() if isinstance(text, str) else text
                   for path, text in contents.items()}
        return self._rewrite_tree(target, overlay, restore_descendants=restore_descendants)

    def delete_files(self, filesets: str | Sequence[str], *, revision: RevsetLike = "@",
                     restore_descendants: bool = False) -> Commit:
        """`jj file delete FILESETS -r REVISION`: remove every file the
        filesets match, relative to the workspace root. A fileset that
        names a path matching nothing warns, as jj does. Returns the
        rewritten commit, or `revision` unchanged when nothing matched.
        """
        target = self._resolve(revision)
        patterns = [filesets] if isinstance(filesets, str) else list(filesets)
        matched, unmatched = target.raw.match_filesets(
            self.settings, str(self._repo.root), patterns)
        if unmatched:
            warnings.warn(f"no matching entries for paths: {', '.join(unmatched)}",
                          stacklevel=2)
        if not matched:
            return target
        return self._rewrite_tree(target, dict.fromkeys(matched),
                                  restore_descendants=restore_descendants)

    def _rewrite_tree(self, target: Commit, overlay: dict[str, bytes | None], *,
                      restore_descendants: bool) -> Commit:
        self._atomic._guard([target.raw])
        written = self.raw.edit_commit_tree(target.raw, overlay).write(self._raw_repo)
        if restore_descendants:
            self.raw.reparent_descendants()
            self._atomic._record(written)
        else:
            self._atomic._finish(written)
        return self._done(written)[0]

    def sign(self, revisions: RevsetLike | None = None, *,
             key: str | None = None) -> list[Commit]:
        """`jj sign -r REVISIONS`: sign each with `key`, else the key
        `signing.key` names, through `signing.backend`. With no
        `revisions`, sign what
        `revsets.sign` names, as jj does (by default every mutable
        ancestor of ``@``). Raises `PyjjError` when no backend is
        configured. Returns the signed commits."""
        if not _signing.can_sign(self.settings):
            raise _session.PyjjError("no signing backend configured (signing.backend)")
        if revisions is None:
            revisions = self._repo.config("revsets.sign") or "none()"
        targets = self._resolve_all(revisions)
        self._atomic._guard([c.raw for c in targets])
        return self._resign(targets, "force", key)

    def unsign(self, revisions: RevsetLike) -> list[Commit]:
        """`jj unsign -r REVISIONS`: drop each signature. Unsigned
        commits are left as they are. Returns the targets as they are
        now."""
        targets = self._resolve_all(revisions)
        # jj refuses an immutable target even when it would skip it.
        self._atomic._guard([c.raw for c in targets])
        self._resign([c for c in targets if c.raw.is_signed], "drop")
        return [self._follow(c) for c in targets]

    def metaedit(self, revisions: RevsetLike = "@", *, message: str | None = None,
                 author: tuple[str, str] | None = None, update_author: bool = False,
                 author_timestamp: datetime | None = None,
                 update_author_timestamp: bool = False, update_change_id: bool = False,
                 force_rewrite: bool = False) -> list[Commit]:
        """`jj metaedit -r REVISIONS`: change metadata, never a tree.

        `message` replaces the description verbatim. `author` is a
        ``(name, email)`` pair, and `update_author` takes the configured
        user instead; neither moves the author date. `author_timestamp`
        sets that date (a naive one reads as UTC), and
        `update_author_timestamp` sets it to now. `update_change_id`
        gives each a new change id. A commit already as asked is left
        alone, unless `force_rewrite`. Each commit is written once, so
        a target under another target has one new version, as in jj.
        Returns the targets as they are now.
        """
        targets = self._resolve_all(revisions)
        if not targets:
            return []
        self._atomic._guard([c.raw for c in targets])
        edit = _metaedit.Edit(
            author=author, update_author=update_author,
            author_timestamp=None if author_timestamp is None else _stamp(author_timestamp),
            update_author_timestamp=update_author_timestamp, description=message,
            update_change_id=update_change_id, force_rewrite=force_rewrite)
        walk = self._evaluate(f"descendants({_text(targets)})")
        outcome = _metaedit.rewrite(self.raw, self.settings, self._raw_repo,
                                    [c.raw for c in targets], [c.raw for c in walk], edit)
        self._atomic._finish(*outcome.modified.values())
        return [self._commit(outcome.modified[c.id]) if c.id in outcome.modified
                else self._follow(c) for c in targets]

    def simplify_parents(self, revisions: RevsetLike | None = None) -> list[Commit]:
        """`jj simplify-parents -r REVISIONS`: drop each parent that
        another parent already reaches. Trees stay as they are; only
        the graph changes. With no `revisions`, the ones
        `revsets.simplify-parents` names, as jj does (by default every
        mutable ancestor of ``@``). Returns the targets as they are now.
        """
        if revisions is None:
            revisions = (self._repo.config("revsets.simplify-parents")
                         or "reachable(@, mutable())")
        targets = self._resolve_all(revisions)
        if not targets:
            return []
        self._atomic._guard([c.raw for c in targets])
        kept = _simplify.plan([c.raw for c in targets], self._revset_ids)
        walk = self._evaluate(f"descendants({_text(targets)})")
        outcome = _simplify.reparent(self.raw, self.settings, self._raw_repo,
                                     [c.raw for c in walk], kept)
        self._atomic._finish(*outcome.written.values())
        return [self._commit(outcome.written[c.id]) if c.id in outcome.written
                else c for c in targets]

    def next(self, offset: int = 1, *, edit: bool | None = None, conflict: bool = False,
             choose: Callable[[list[Commit]], Commit] | None = None) -> Commit:
        """`jj next OFFSET`: move the working copy forward.

        Without `edit`, a new `@` starts on the commit `offset` steps
        after `@`'s parents, skipping `@` itself, so from a side branch
        it lands on the other line; `@` must have no children. With
        `edit`, `@` becomes the commit `offset` steps after it. `edit`
        defaults to the ``ui.movement.edit`` setting. `conflict` goes on
        to the nearest conflicted descendant. Where jj would ask which
        of several commits to take, `choose` picks one; without it the
        move raises `RevisionError`. Returns the new `@`.
        """
        return self._move("next", offset, edit, conflict, choose)

    def prev(self, offset: int = 1, *, edit: bool | None = None, conflict: bool = False,
             choose: Callable[[list[Commit]], Commit] | None = None) -> Commit:
        """`jj prev OFFSET`: move the working copy back, the way `next`
        moves it forward. Without `edit`, the new `@` starts on the
        commit `offset` steps before `@`'s parents."""
        return self._move("prev", offset, edit, conflict, choose)

    def _move(self, direction: _movement.Direction, offset: int, edit: bool | None,
              conflict: bool, choose: Callable[[list[Commit]], Commit] | None) -> Commit:
        if edit is None:
            edit = bool(self._repo.config("ui.movement.edit", bool))
        wc = self.working_copy
        if not edit and self._revset_ids(f"children({wc.id})"):
            raise _session.RevisionError(
                f"{direction}: the working copy has children; move with edit=True, "
                "or start a new commit on top of it first")
        found = self._evaluate(_movement.target(direction, wc.id, offset=offset, edit=edit,
                                                conflict=conflict))
        if not found:
            raise _session.RevisionError(_movement.not_found(
                direction, offset=offset, edit=edit, conflict=conflict))
        if len(found) > 1:
            if choose is None:
                raise _session.RevisionError(
                    f"{direction}: ambiguous, it could land on any of "
                    f"{', '.join(str(c) for c in found)}; pass choose= to pick one")
            target = choose(found)
        else:
            (target,) = found
        return self.edit(target) if edit else self.new(target)

    def _resign(self, targets: list[Commit], behavior: Literal["drop", "force"],
                key: str | None = None) -> list[Commit]:
        written = _signing.rewrite(self.raw, [c.raw for c in targets], behavior, key)
        self._atomic._finish(*(commit for _old, commit in written.targets))
        return [self._follow(c) for c in targets]


def _targets(view: Repo | PendingRepo | Transaction,
             ids: Sequence[_bindings.CommitId]) -> tuple[Commit, ...]:
    repo = view._raw_repo
    return tuple(view._commit(repo.get_commit(i)) for i in ids)


_R = TypeVar("_R")
_Raw = TypeVar("_Raw", _bindings.Bookmark, _bindings.Tag)


class _Refs(Mapping[str, _R], Generic[_R, _Raw]):
    """Local refs of one kind, by name. A name with no target left (a
    deleted ref a concurrent operation still records) is absent."""

    # Callables, not values: a mapping held across `Repo.reload()` must
    # answer from the new operation, so `view.raw` is read on each use.
    def __init__(self, view: Repo | PendingRepo | Transaction, every: Callable[[], list[_Raw]],
                 one: Callable[[str], _Raw | None], wrap: Callable[[_Raw], _R]) -> None:
        self._view = view
        self._every = every
        self._one = one
        self._wrap = wrap

    def __getitem__(self, name: str) -> _R:
        raw = self._one(name)
        if raw is None or not raw.target_ids:
            raise KeyError(name)
        return self._wrap(raw)

    def __iter__(self) -> Iterator[str]:
        return iter([raw.name for raw in self._every() if raw.target_ids])

    def __len__(self) -> int:
        return sum(1 for raw in self._every() if raw.target_ids)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({sorted(self)!r})"


class Bookmarks(_Refs[Bookmark, _bindings.Bookmark]):
    """Local bookmarks, by name."""

    def __init__(self, view: Repo | PendingRepo | Transaction) -> None:
        super().__init__(
            view, lambda: view.raw.bookmarks(), lambda name: view.raw.get_bookmark(name),
            lambda raw: Bookmark(raw.name, _targets(view, raw.target_ids),
                                 raw.has_conflict, raw))


class Tags(_Refs[Tag, _bindings.Tag]):
    """Local tags, by name."""

    def __init__(self, view: Repo | PendingRepo | Transaction) -> None:
        super().__init__(
            view, lambda: view.raw.tags(), lambda name: view.raw.get_tag(name),
            lambda raw: Tag(raw.name, _targets(view, raw.target_ids), raw.has_conflict, raw))


class MutableBookmarks(Bookmarks, MutableMapping[str, Bookmark]):
    """`Transaction.bookmarks`: assigning a revision sets a bookmark.

    `tx.bookmarks["main"] = "@-"` is `jj bookmark set main -r @-`,
    allowed to move backwards as jj 0.48 is; the block's fast-forward
    check still guards a published trunk.
    """

    def __init__(self, tx: Transaction) -> None:
        super().__init__(tx)
        self._tx = tx

    def __setitem__(self, name: str, revision: RevsetLike) -> None:  # type: ignore[override]
        raw, target = self._tx.raw, self._tx._resolve(revision).raw.id
        if raw.get_bookmark(name) is not None or _bookmark_moves.is_tracked(raw, name):
            raw.set_bookmark(name, target)
            return
        for notice in _bookmark_moves.create(raw, self._tx.settings, name, target):
            warnings.warn(notice.warning, stacklevel=2)

    def __delitem__(self, name: str) -> None:
        if name not in self:
            raise KeyError(name)
        self._tx.raw.delete_bookmark(name)

    def rename(self, old: str, new: str, *, overwrite: bool = False) -> None:
        """`jj bookmark rename OLD NEW`. The target moves as it is, a
        conflict included, and each remote that tracked `old` tracks
        `new`. `overwrite` replaces an existing `new`
        (``--overwrite-existing``). What jj warns about comes as a
        `UserWarning`; a missing `old` or an existing `new` raises
        `PyjjError`."""
        for notice in _bookmark_moves.rename(
                self._tx.raw, old, new, remotes=self._tx._raw_repo.remote_bookmarks(),
                overwrite=overwrite):
            warnings.warn(notice.warning, stacklevel=2)

    def advance(self, names: str | Sequence[str] | None = None, *,
                to: RevsetLike | None = None) -> list[str]:
        """`jj bookmark advance NAMES --to TO`: move bookmarks forward
        onto `to`, by default ``revsets.bookmark-advance-to`` (``@``).

        `names` are jj's string patterns (a bare one is a glob). Without
        them, the bookmarks on ``revsets.bookmark-advance-from`` move:
        by default the nearest ones below `to`. A bookmark that would
        move backwards or sideways raises `PyjjError`, and nothing
        moves. Returns the names moved.
        """
        tx = self._tx
        target = tx._resolve(to if to is not None
                             else tx._repo.config("revsets.bookmark-advance-to") or "@")
        patterns = [names] if isinstance(names, str) else None if names is None else list(names)
        moving, unmatched = _bookmark_moves.advancing(
            tx.raw.bookmarks(), lambda s, e: [i.hex() for i in tx.raw.revset(s, e)],
            tx.settings, target.id, patterns)
        if unmatched:
            warnings.warn(f"no matching bookmarks for names: {', '.join(unmatched)}",
                          stacklevel=2)
        for name in moving:
            tx.raw.set_bookmark(name, target.raw.id)
        return moving


class MutableTags(Tags, MutableMapping[str, Tag]):
    """`Transaction.tags`: ``tx.tags["v1.0"] = "@-"`` is
    `jj tag set v1.0 -r @-`."""

    def __init__(self, tx: Transaction) -> None:
        super().__init__(tx)
        self._tx = tx

    def __setitem__(self, name: str, revision: RevsetLike) -> None:  # type: ignore[override]
        self._tx.raw.set_tag(name, self._tx._resolve(revision).raw.id)

    def __delitem__(self, name: str) -> None:
        if name not in self:
            raise KeyError(name)
        self._tx.raw.delete_tag(name)


_RawRemote = TypeVar("_RawRemote", _bindings.RemoteBookmark, _bindings.RemoteTag)


class _RemoteRefs(Mapping[tuple[str, str], _R], Generic[_R, _RawRemote]):
    """Remote refs of one kind, keyed ``(name, remote)``."""

    def __init__(self, every: Callable[[], list[_RawRemote]],
                 wrap: Callable[[_RawRemote], _R]) -> None:
        self._every = every
        self._wrap = wrap

    def _all(self) -> list[_RawRemote]:
        return [raw for raw in self._every() if raw.target_ids]

    def __getitem__(self, key: tuple[str, str]) -> _R:
        for raw in self._all():
            if (raw.name, raw.remote) == key:
                return self._wrap(raw)
        raise KeyError(key)

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return iter([(raw.name, raw.remote) for raw in self._all()])

    def __len__(self) -> int:
        return len(self._all())

    def on(self, remote: str) -> dict[str, _R]:
        """One remote's refs, by name."""
        return {raw.name: self._wrap(raw) for raw in self._all() if raw.remote == remote}

    def __repr__(self) -> str:
        return f"{type(self).__name__}({[f'{n}@{r}' for n, r in self]!r})"


class RemoteBookmarks(_RemoteRefs[RemoteBookmark, _bindings.RemoteBookmark]):
    """Remote-tracking bookmarks, keyed ``(name, remote)``:
    ``repo.remote_bookmarks["main", "origin"]`` is jj's ``main@origin``.

    A colocated repository has a ``git`` remote that mirrors every
    exported local bookmark; `on` narrows to one remote.
    """

    def __init__(self, repo: Repo) -> None:
        super().__init__(
            lambda: repo.raw.remote_bookmarks(),
            lambda raw: RemoteBookmark(raw.name, _targets(repo, raw.target_ids),
                                       raw.has_conflict, raw.remote, raw.tracked, raw))


class RemoteTags(_RemoteRefs[RemoteTag, _bindings.RemoteTag]):
    """Remote tags, keyed ``(name, remote)``: jj's ``v1@origin``.

    A colocated repository has a ``git`` remote that mirrors every
    exported local tag, as for bookmarks.
    """

    def __init__(self, repo: Repo) -> None:
        super().__init__(
            lambda: repo.raw.remote_tags(),
            lambda raw: RemoteTag(raw.name, _targets(repo, raw.target_ids),
                                  raw.has_conflict, raw.remote, raw.tracked, raw))


class _NothingSent(Exception):
    """Discards a push's block: no ref reached the remote."""


def _hex_id(raw: _bindings.CommitId | None) -> CommitId | None:
    return None if raw is None else CommitId(raw.hex())


def _single(text: str, found: list[Commit]) -> Commit:
    if len(found) != 1:
        raise _session.RevisionError(
            f"revision {text!r} names {len(found)} commits; this needs exactly one")
    return found[0]


def _get(view: Repo | PendingRepo, revision: RevsetLike) -> Commit | None:
    try:
        found = view.revs(revision).list()
    except _bindings.RevsetEvalError as e:
        # jj's only "names nothing" error that is not a match; the
        # message is the one way to tell it from an ambiguous prefix.
        if "doesn't exist" in str(e):
            return None
        raise
    return _single(_text(revision), found) if found else None


def _unknown_is_lookup(evaluate: Callable[[str], list[Commit]], text: str) -> list[Commit]:
    """`evaluate(text)`, with jj's unknown-symbol error as a
    `RevisionError`: where one commit is needed, naming none is the
    same mistake however jj spells it."""
    try:
        return evaluate(text)
    except _bindings.RevsetEvalError as e:
        # jj's message is the only way to tell an unknown symbol from an
        # ambiguous prefix, which stays jj's error.
        if "doesn't exist" not in str(e):
            raise
        raise _session.RevisionError(str(e)) from e


def _placement(**given: RevsetLike | None) -> tuple[str, RevsetLike] | None:
    """The one placement named among `given`, or `None` for none."""
    present = [(k, v) for k, v in given.items() if v is not None]
    if len(present) > 1:
        raise _session.PyjjError(
            f"pass at most one of {', '.join(given)}; got {', '.join(k for k, _ in present)}")
    return present[0] if present else None


def _exactly_one(names: str, **given: RevsetLike | None) -> tuple[str, RevsetLike]:
    present = [(k, v) for k, v in given.items() if v is not None]
    if len(present) != 1:
        got = ", ".join(k for k, _ in present) or "none"
        raise _session.PyjjError(f"pass exactly one of {names}; got {got}")
    return present[0]
