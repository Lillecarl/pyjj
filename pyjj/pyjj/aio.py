"""`pyjj` for a coroutine: the same objects, awaited::

    import pyjj

    repo = await pyjj.open_async()
    async for commit in repo.revs("trunk()..@"):
        print(commit)

    async with repo.transaction("tidy the stack") as tx:
        await tx.squash("@", into="@-")
        await tx.describe("@-", "the whole change")

Each class here wraps its `pyjj` counterpart and keeps its names. What
reads the repository is awaited: every method, and the properties that
read the store or the index (``await commit.parent``,
``await repo.bookmarks``). Fields a commit carries (`AsyncCommit.id`,
`AsyncCommit.description`) are plain attributes, as in `pyjj.Commit`.

An awaitable property refuses to be tested for truth, so
``if commit.is_empty:`` without ``await`` raises `TypeError` rather
than always passing. A `AsyncRevset` likewise refuses ``if``, ``for``
and ``in``; it has ``async for``, `AsyncRevset.exists` and
`AsyncRevset.contains`.

jj's work runs in worker threads, so the event loop keeps running. A
transaction runs on one thread of its own from start to end, because a
binding transaction must stay on the thread that made it.
`AsyncTransaction.run` hands a function the sync `pyjj.Transaction` on
that thread, for what this module does not wrap.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Iterable
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Generic, Literal, NoReturn, TypeVar, overload

import anyio.lowlevel
import anyio.to_thread

from . import repo as _repo
from . import session as _session
from .objects import (
    Absorbed,
    Bisected,
    Bookmark,
    Commit,
    Fixed,
    GraphRow,
    Operation,
    Ran,
    RemoteBookmark,
    RemoteTag,
    RunResult,
    Tag,
    Version,
    Whitespace,
    WorkspaceRef,
)
from .objects import Tree as _Tree
from .revset import Revset, _text

if TYPE_CHECKING:
    from collections.abc import (
        AsyncIterator,
        Awaitable,
        Callable,
        Coroutine,
        Generator,
        Iterator,
        Mapping,
        Sequence,
    )
    from datetime import datetime
    from pathlib import Path

    import pyjj_bindings as _bindings
    from pyjj_bindings import ReadonlyRepo, UserSettings, Workspace

    from . import workspace_clean as _clean
    from . import workspaces as _workspaces
    from .create import ObjectHash
    from .repo import WorkspaceNames
    from .run import Sparse
    from .mirror import Mirrored
    from .objects import (
        AbandonedOperations,
        OperationDiff,
        AnnotatedLine,
        ChangeId,
        CommitId,
        Conflict,
        Exported,
        Fetched,
        Imported,
        Pushed,
        Remote,
        FileChange,
        FileKind,
        FileStat,
        Hunk,
        Signature,
        Verification,
    )
    from .repo import RestoreWhat
    from .revset import RevsetLike

_T = TypeVar("_T")


async def open_async(path: str | Path | None = None, *, snapshot: bool = True) -> AsyncRepo:
    """`pyjj.open`, off the event loop."""
    return AsyncRepo(await anyio.to_thread.run_sync(
        functools.partial(_repo.open, path, snapshot=snapshot)))


async def init_async(path: str | Path, *, colocate: bool | None = None,
                     git_repo: str | Path | None = None,
                     object_hash: ObjectHash | None = None) -> AsyncRepo:
    """`pyjj.init`, off the event loop."""
    return AsyncRepo(await anyio.to_thread.run_sync(functools.partial(
        _repo.init, path, colocate=colocate, git_repo=git_repo, object_hash=object_hash)))


async def clone_async(source: str, path: str | Path | None = None, *, remote: str = "origin",
                      colocate: bool | None = None, branches: Sequence[str] | None = None,
                      tags: Sequence[str] | None = None, depth: int | None = None,
                      object_hash: ObjectHash | None = None) -> AsyncRepo:
    """`pyjj.clone`, off the event loop."""
    return AsyncRepo(await anyio.to_thread.run_sync(functools.partial(
        _repo.clone, source, path, remote=remote, colocate=colocate, branches=branches,
        tags=tags, depth=depth, object_hash=object_hash)))


class _Pending(Generic[_T]):
    """A read that runs when awaited, and refuses a truth test.

    The value of a property that does IO. The coroutine is made only on
    ``await``, so a property read and dropped leaves no "never awaited"
    warning behind.
    """

    __slots__ = ("_make",)

    def __init__(self, make: Callable[[], Coroutine[Any, Any, _T]]) -> None:
        self._make = make

    def __await__(self) -> Generator[Any, None, _T]:
        return self._make().__await__()

    def __bool__(self) -> NoReturn:
        raise TypeError("this reads the repository: await it first")

    def __repr__(self) -> str:
        return "<pyjj.aio read; await it>"


class _Items(Generic[_T]):
    """``async for`` over a list read when the iteration starts."""

    __slots__ = ("_fetch", "_items")

    def __init__(self, fetch: Callable[[], Awaitable[list[_T]]]) -> None:
        self._fetch = fetch
        self._items: Iterator[_T] | None = None

    def __aiter__(self) -> _Items[_T]:
        return self

    async def __anext__(self) -> _T:
        if self._items is None:
            self._items = iter(await self._fetch())
        try:
            return next(self._items)
        except StopIteration:
            raise StopAsyncIteration from None


async def _own_thread(fn: Callable[[], _T]) -> _T:
    """`fn()` on a thread of its own, for a write that opens a
    transaction: an error's frames hold that transaction, and the
    thread cuts them before the error reaches the event loop."""
    pinned = _session._PinnedThread()
    try:
        return await pinned.call(fn)
    finally:
        pinned.close()


# ---- arguments ------------------------------------------------------------

def _plain(value: AsyncRevsetLike) -> RevsetLike:
    """`value` in `pyjj`'s types, as written: no lookups, so safe on
    any thread. A commit keeps its id rather than following its change."""
    if isinstance(value, AsyncCommit):
        return value._sync
    if isinstance(value, AsyncRevset):
        return Revset(str(value))
    if isinstance(value, str | Revset | Commit | Bookmark | Tag | RemoteBookmark | RemoteTag
                  | WorkspaceRef):
        return value
    return [_plain(item) for item in value]  # type: ignore[misc]


def _resolved(value: AsyncRevsetLike) -> RevsetLike:
    """`value` in `pyjj`'s types, on the thread that evaluates it: a
    revset from a block renders there, following its commits."""
    if isinstance(value, AsyncCommit):
        return value._sync
    if isinstance(value, AsyncRevset):
        return Revset(value._render())
    if isinstance(value, str | Revset | Commit | Bookmark | Tag | RemoteBookmark | RemoteTag
                  | WorkspaceRef):
        return value
    return [_resolved(item) for item in value]  # type: ignore[misc]


def _lift_bookmark(ref: Bookmark, view: _View) -> Bookmark[AsyncCommit]:
    return Bookmark(name=ref.name, targets=tuple(map(view._wrap, ref.targets)),
                    is_conflicted=ref.is_conflicted, raw=ref.raw)


def _lift_tag(ref: Tag, view: _View) -> Tag[AsyncCommit]:
    return Tag(name=ref.name, targets=tuple(map(view._wrap, ref.targets)),
               is_conflicted=ref.is_conflicted, raw=ref.raw)


def _lift_remote(ref: RemoteBookmark, view: _View) -> RemoteBookmark[AsyncCommit]:
    return RemoteBookmark(name=ref.name, targets=tuple(map(view._wrap, ref.targets)),
                          is_conflicted=ref.is_conflicted, remote=ref.remote,
                          tracked=ref.tracked, raw=ref.raw)


def _lift_remote_tag(ref: RemoteTag, view: _View) -> RemoteTag[AsyncCommit]:
    return RemoteTag(name=ref.name, targets=tuple(map(view._wrap, ref.targets)),
                     is_conflicted=ref.is_conflicted, remote=ref.remote,
                     tracked=ref.tracked, raw=ref.raw)


def _lift_workspace(ref: WorkspaceRef, view: _View) -> WorkspaceRef[AsyncCommit]:
    return WorkspaceRef(ref.name, view._wrap(ref.target), ref.root)


# ---- the repository -------------------------------------------------------

class AsyncRepo:
    """`pyjj.Repo`, awaited. Make one with `open_async`, or wrap a
    `pyjj.Repo`: ``AsyncRepo(repo)``. `sync` casts back."""

    def __init__(self, repo: _repo.Repo) -> None:
        self._sync = repo
        # What holds the repository: a block, or a write that moves it.
        # Claimed before the first await, because the sync layer's own
        # check runs only once the work reaches its thread.
        self._busy: str | None = None

    @classmethod
    async def from_raw(cls, workspace: Workspace, settings: UserSettings) -> AsyncRepo:
        """`pyjj.Repo.from_raw`, off the event loop."""
        return cls(await anyio.to_thread.run_sync(_repo.Repo.from_raw, workspace, settings))

    def __repr__(self) -> str:
        return f"<pyjj.aio.AsyncRepo {self._sync.root}>"

    # ---- down-casts ---------------------------------------------------

    @property
    def sync(self) -> _repo.Repo:
        """The `pyjj.Repo` this wraps. Its reads block the caller."""
        return self._sync

    @property
    def raw(self) -> ReadonlyRepo:
        return self._sync.raw

    @property
    def workspace(self) -> Workspace:
        return self._sync.workspace

    @property
    def settings(self) -> UserSettings:
        return self._sync.settings

    # ---- where ----------------------------------------------------------

    @property
    def root(self) -> Path:
        return self._sync.root

    @property
    def workspace_name(self) -> str:
        return self._sync.workspace_name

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
        """`pyjj.Repo.config`. Settings are loaded already, so this does
        no IO and is not awaited."""
        return self._sync.config(key, kind)  # type: ignore[call-overload]

    @property
    def operation(self) -> Operation:
        return self._sync.operation

    @property
    def backend(self) -> str:
        return self._sync.backend

    async def gc(self, *, keep: timedelta = timedelta(days=14)) -> None:
        with self._exclusive("gc"):
            await _own_thread(functools.partial(self._sync.gc, keep=keep))

    # ---- the runner -----------------------------------------------------

    async def _run(self, fn: Callable[[], _T]) -> _T:
        return await anyio.to_thread.run_sync(fn)

    def _wrap(self, commit: Commit) -> AsyncCommit:
        return AsyncCommit(commit, self)

    def _leaf_text(self, value: AsyncRevsetLike) -> str:
        return _text(_resolved(value))

    @contextmanager
    def _exclusive(self, verb: str) -> Iterator[None]:
        if self._busy == "transaction":
            raise _session.PyjjError(
                f"{verb}: a transaction on this repository is still open; "
                "do it after the block, or through the block's transaction")
        if self._busy is not None:
            raise _session.PyjjError(
                f"{verb}: {self._busy} on this repository is still running")
        self._busy = verb
        try:
            yield
        finally:
            self._busy = None

    # ---- refreshing -------------------------------------------------------

    async def reload(self) -> AsyncRepo:
        with self._exclusive("reload"):
            await self._run(self._sync.reload)
        return self

    async def snapshot(self) -> AsyncRepo:
        with self._exclusive("snapshot"):
            await self._run(self._sync.snapshot)
        return self

    async def at(self, operation: Operation | str) -> AsyncRepo:
        """`pyjj.Repo.at`."""
        return AsyncRepo(await self._run(functools.partial(self._sync.at, operation)))

    # ---- commits ----------------------------------------------------------

    def revs(self, revisions: AsyncRevsetLike = "all()") -> AsyncRevset:
        """A revset over this repository. Evaluated when used, not here."""
        return AsyncRevset((_Leaf(revisions),), self)

    async def __getitem__(self, revision: AsyncRevsetLike) -> AsyncCommit:
        """``await repo["@-"]``: the one commit `revision` names."""
        return self._wrap(await self._run(lambda: self._sync[_resolved(revision)]))

    async def get(self, revision: AsyncRevsetLike) -> AsyncCommit | None:
        found = await self._run(lambda: self._sync.get(_resolved(revision)))
        return None if found is None else self._wrap(found)

    @property
    def working_copy(self) -> _Pending[AsyncCommit]:
        return _Pending(lambda: self._run(lambda: self._wrap(self._sync.working_copy)))

    @property
    def bookmarks(self) -> _Pending[dict[str, Bookmark[AsyncCommit]]]:
        """Local bookmarks, by name, as read now."""
        return _Pending(lambda: self._run(lambda: {
            name: _lift_bookmark(ref, self) for name, ref in self._sync.bookmarks.items()}))

    @property
    def tags(self) -> _Pending[dict[str, Tag[AsyncCommit]]]:
        return _Pending(lambda: self._run(lambda: {
            name: _lift_tag(ref, self) for name, ref in self._sync.tags.items()}))

    @property
    def remote_bookmarks(self) -> _Pending[dict[tuple[str, str], RemoteBookmark[AsyncCommit]]]:
        return _Pending(lambda: self._run(lambda: {
            key: _lift_remote(ref, self) for key, ref in self._sync.remote_bookmarks.items()}))

    @property
    def remote_tags(self) -> _Pending[dict[tuple[str, str], RemoteTag[AsyncCommit]]]:
        return _Pending(lambda: self._run(lambda: {
            key: _lift_remote_tag(ref, self) for key, ref in self._sync.remote_tags.items()}))

    def operations(self) -> _Items[Operation]:
        """``async for op in repo.operations()``: newest first."""
        return _Items(lambda: self._run(lambda: list(self._sync.operations())))

    @overload
    async def wrap(self, raw: _bindings.Commit | _bindings.CommitId) -> AsyncCommit: ...
    @overload
    async def wrap(self, raw: _bindings.Operation) -> Operation: ...

    async def wrap(self, raw: _bindings.Commit | _bindings.CommitId | _bindings.Operation
                   ) -> AsyncCommit | Operation:
        """Up-cast a binding object this repository can explain."""
        found = await self._run(lambda: self._sync.wrap(raw))
        return self._wrap(found) if isinstance(found, Commit) else found

    # ---- writing ------------------------------------------------------------

    @property
    def workspaces(self) -> _Pending[dict[str, WorkspaceRef[AsyncCommit]]]:
        return _Pending(lambda: self._run(lambda: {
            name: _lift_workspace(ref, self) for name, ref in self._sync.workspaces.items()}))

    async def add_workspace(self, path: str | Path, *, name: str | None = None,
                            revisions: AsyncRevsetLike | None = None,
                            message: str | None = None,
                            sparse: _workspaces.SparseChoice | Sequence[str] = "copy",
                            colocate: bool | None = None, copy_files: bool = True
                            ) -> AsyncRepo:
        scope = None if revisions is None else _plain(revisions)
        with self._exclusive("add_workspace"):
            return AsyncRepo(await _own_thread(functools.partial(
                self._sync.add_workspace, path, name=name, revisions=scope, message=message,
                sparse=sparse, colocate=colocate, copy_files=copy_files)))

    async def forget_workspaces(self, names: WorkspaceNames) -> None:
        with self._exclusive("forget_workspaces"):
            await _own_thread(functools.partial(self._sync.forget_workspaces, names))

    async def remove_workspaces(self, names: WorkspaceNames) -> None:
        with self._exclusive("remove_workspaces"):
            await _own_thread(functools.partial(self._sync.remove_workspaces, names))

    async def clean_workspaces(self, *, older_than: timedelta | None = None,
                               grace: timedelta | None = None, untracked: bool = False,
                               dry_run: bool = False) -> list[_clean.Decision]:
        with self._exclusive("clean_workspaces"):
            return await _own_thread(functools.partial(
                self._sync.clean_workspaces, older_than=older_than, grace=grace,
                untracked=untracked, dry_run=dry_run))

    async def freshness(self) -> Literal["fresh", "stale", "sibling-operation"]:
        return await self._run(self._sync.freshness)

    async def update_stale(self) -> AsyncCommit | None:
        with self._exclusive("update_stale"):
            fresh = await _own_thread(self._sync.update_stale)
        return None if fresh is None else self._wrap(fresh)

    @property
    def sparse_patterns(self) -> _Pending[tuple[str, ...] | None]:
        return _Pending(lambda: self._run(lambda: self._sync.sparse_patterns))

    async def set_sparse_patterns(self, patterns: Iterable[str] | None) -> None:
        with self._exclusive("set_sparse_patterns"):
            await self._run(lambda: self._sync.set_sparse_patterns(patterns))

    async def move_workspace(self, name: str, revision: AsyncRevsetLike) -> None:
        target = _plain(revision)
        with self._exclusive("move_workspace"):
            await _own_thread(functools.partial(self._sync.move_workspace, name, target))

    async def rename_workspace(self, new_name: str) -> None:
        with self._exclusive("rename_workspace"):
            await _own_thread(functools.partial(self._sync.rename_workspace, new_name))

    async def untrack(self, paths: str | Sequence[str]) -> None:
        with self._exclusive("untrack"):
            await _own_thread(functools.partial(self._sync.untrack, paths))

    async def track(self, filesets: str | Sequence[str], *, include_ignored: bool = False
                    ) -> None:
        with self._exclusive("track"):
            await _own_thread(functools.partial(
                self._sync.track, filesets, include_ignored=include_ignored))

    @property
    def colocated(self) -> _Pending[bool]:
        return _Pending(lambda: self._run(lambda: self._sync.colocated))

    async def colocate(self, enabled: bool = True) -> bool:
        with self._exclusive("colocate"):
            return await _own_thread(functools.partial(self._sync.colocate, enabled))

    @property
    def remotes(self) -> _Pending[dict[str, Remote]]:
        return _Pending(lambda: self._run(lambda: self._sync.remotes))

    async def add_remote(self, name: str, url: str, *, push_url: str | None = None) -> None:
        with self._exclusive("add_remote"):
            await _own_thread(functools.partial(
                self._sync.add_remote, name, url, push_url=push_url))

    async def remove_remote(self, name: str) -> None:
        with self._exclusive("remove_remote"):
            await _own_thread(functools.partial(self._sync.remove_remote, name))

    async def rename_remote(self, old: str, new: str) -> None:
        with self._exclusive("rename_remote"):
            await _own_thread(functools.partial(self._sync.rename_remote, old, new))

    async def set_remote_url(self, name: str, url: str | None = None, *,
                             push_url: str | None = None) -> None:
        with self._exclusive("set_remote_url"):
            await _own_thread(functools.partial(
                self._sync.set_remote_url, name, url, push_url=push_url))

    async def import_git_refs(self) -> Imported:
        with self._exclusive("import_git_refs"):
            return await _own_thread(self._sync.import_git_refs)

    async def export_git_refs(self) -> Exported:
        with self._exclusive("export_git_refs"):
            return await _own_thread(self._sync.export_git_refs)

    async def fetch(self, remote: str = "origin", *, bookmarks: Sequence[str] | None = None,
                    tags: Sequence[str] | None = None, tracked: bool = False) -> Fetched:
        with self._exclusive("fetch"):
            return await _own_thread(functools.partial(
                self._sync.fetch, remote, bookmarks=bookmarks, tags=tags, tracked=tracked))

    async def push(self, bookmarks: str | Sequence[str] = (), *,
                   tags: str | Sequence[str] = (), remote: str | None = None,
                   revisions: str | None = None, changes: str | None = None,
                   named: Mapping[str, str] | None = None, tracked: bool = False,
                   all: bool = False, deleted: bool = False,
                   allow_empty_description: bool = False, allow_conflicts: bool = False,
                   allow_private: bool = False, options: Sequence[str] = (),
                   dry_run: bool = False) -> Pushed:
        with self._exclusive("push"):
            return await _own_thread(functools.partial(
                self._sync.push, bookmarks, tags=tags, remote=remote, revisions=revisions,
                changes=changes, named=named, tracked=tracked, all=all, deleted=deleted,
                allow_empty_description=allow_empty_description,
                allow_conflicts=allow_conflicts, allow_private=allow_private,
                options=options, dry_run=dry_run))

    async def mirror(self, remote: str = "origin", *, force: bool = False,
                     dry_run: bool = False) -> tuple[Mirrored, ...]:
        with self._exclusive("mirror"):
            return await _own_thread(functools.partial(
                self._sync.mirror, remote, force=force, dry_run=dry_run))

    async def undo(self) -> None:
        with self._exclusive("undo"):
            await _own_thread(self._sync.undo)

    async def redo(self) -> None:
        with self._exclusive("redo"):
            await _own_thread(self._sync.redo)

    async def restore_operation(self, operation: Operation | str, *,
                                what: Iterable[RestoreWhat] = ("repo", "remote-tracking"),
                                allow_cross_workspace: bool = False) -> None:
        with self._exclusive("restore_operation"):
            await _own_thread(functools.partial(
                self._sync.restore_operation, operation, what=what,
                allow_cross_workspace=allow_cross_workspace))

    async def operation_diff(self, operation: Operation | str = "@", *,
                             since: Operation | str | None = None,
                             changes_in: AsyncRevsetLike | None = None
                             ) -> OperationDiff[AsyncCommit]:
        scope = None if changes_in is None else _plain(changes_in)
        diff = await self._run(lambda: self._sync.operation_diff(
            operation, since=since, changes_in=scope))
        return diff.map(self._wrap)

    async def abandon_operations(self, operations: Operation | str) -> AbandonedOperations:
        with self._exclusive("abandon_operations"):
            return await _own_thread(functools.partial(
                self._sync.abandon_operations, operations))

    async def converge(self, revisions: AsyncRevsetLike | None = None, *,
                       author: Signature | None = None, description: str | None = None,
                       parents: AsyncRevsetLike | None = None) -> AsyncCommit | None:
        with self._exclusive("converge"):
            converged = await _own_thread(functools.partial(
                self._sync.converge, _maybe(revisions), author=author,
                description=description, parents=_maybe(parents)))
        return None if converged is None else self._wrap(converged)

    async def bisect(self, revisions: AsyncRevsetLike,
                     test: Sequence[str] | Callable[[Commit], bool | None], *,
                     find_good: bool = False, trust_endpoints: bool = False,
                     check_out: bool = True, isolated: bool = False,
                     sandbox: bool = False) -> Bisected[AsyncCommit]:
        """A function `test` runs on a worker thread and gets the
        synchronous `Commit`, as `AsyncTransaction.run_each`'s does."""
        with self._exclusive("bisect"):
            done = await _own_thread(functools.partial(
                self._sync.bisect, _resolved(revisions), test, find_good=find_good,
                trust_endpoints=trust_endpoints, check_out=check_out,
                isolated=isolated, sandbox=sandbox))
        return Bisected(done.outcome, tuple(self._wrap(c) for c in done.commits),
                        tuple(self._wrap(c) for c in done.possibly))

    async def revert_operation(self, operation: Operation | str = "@", *,
                               what: Iterable[RestoreWhat] = ("repo", "remote-tracking")
                               ) -> None:
        with self._exclusive("revert_operation"):
            await _own_thread(functools.partial(
                self._sync.revert_operation, operation, what=what))

    @asynccontextmanager
    async def transaction(self, description: str, *,
                          allow_conflicts: bool = False,
                          allow_immutable: bool = False,
                          allow_nonff: bool = False) -> AsyncIterator[AsyncTransaction]:
        """`pyjj.Repo.transaction`: everything in the block becomes one
        operation, or nothing does.

        The block runs on a thread of its own, snapshot to commit. A
        verb that is cancelled finishes first; the block then discards.
        """
        with self._exclusive("transaction"):
            pinned = _session._PinnedThread()
            block = self._sync.transaction(description, allow_conflicts=allow_conflicts,
                                           allow_immutable=allow_immutable,
                                           allow_nonff=allow_nonff)
            try:
                tx = AsyncTransaction(self, await pinned.call(block.__enter__), pinned)
                try:
                    yield tx
                    # Every call into the block is shielded, so a
                    # cancellation can arrive only here; it discards.
                    await anyio.lowlevel.checkpoint_if_cancelled()
                except BaseException as e:
                    exit_with = functools.partial(block.__exit__, type(e), e, e.__traceback__)
                    if not await pinned.call(exit_with, outer=e.__traceback__):
                        raise
                else:
                    await pinned.call(functools.partial(block.__exit__, None, None, None))
                finally:
                    # Reads of what the block returned go to worker
                    # threads from here on.
                    tx._pinned = None
            finally:
                pinned.close()


# ---- the transaction ------------------------------------------------------

class AsyncTransaction:
    """`pyjj.Transaction`, awaited: the verbs of one
    `AsyncRepo.transaction` block.

    Every verb and read runs on the block's own thread, in the order
    awaited. Revision arguments take what `pyjj.Transaction` takes, and
    `AsyncCommit` and `AsyncRevset` as well. Bookmarks and tags are set
    with `set_bookmark` and `set_tag`, since an assignment cannot be
    awaited.
    """

    def __init__(self, repo: AsyncRepo, tx: _repo.Transaction,
                 pinned: _session._PinnedThread) -> None:
        self._repo = repo
        self._sync = tx
        self._pinned: _session._PinnedThread | None = pinned

    def __repr__(self) -> str:
        state = "open" if self._pinned is not None else "closed"
        return f"<pyjj.aio.AsyncTransaction {state} on {self._repo.root}>"

    async def _run(self, fn: Callable[[], _T]) -> _T:
        if self._pinned is None:
            return await anyio.to_thread.run_sync(fn)
        # The call itself is shielded: a cancelled block stops before its
        # next verb rather than after its last.
        await anyio.lowlevel.checkpoint_if_cancelled()
        return await self._pinned.call(fn)

    def _wrap(self, commit: Commit) -> AsyncCommit:
        return AsyncCommit(commit, self)

    def _wrap_all(self, commits: Iterable[Commit]) -> list[AsyncCommit]:
        return [self._wrap(c) for c in commits]

    def _leaf_text(self, value: AsyncRevsetLike) -> str:
        if self._pinned is not None and not self._pinned.is_current:
            # The block's transaction answers only on its own thread.
            raise _session.PyjjError(
                "a revset from an open block is evaluated by that block; "
                "use it in the block, or after it")
        return self._sync.revs(_resolved(value)).expression

    # ---- down-cast --------------------------------------------------------

    async def run(self, fn: Callable[[_repo.Transaction], _T]) -> _T:
        """``fn(tx)`` with the sync `pyjj.Transaction`, on the block's
        thread: the way down to ``.raw`` and the bindings. Do not keep
        the transaction, or anything with its ``.raw``, past the call."""
        return await self._run(functools.partial(fn, self._sync))

    @property
    def settings(self) -> UserSettings:
        return self._sync.settings

    @property
    def rolled_back(self) -> bool:
        """Whether the block ended by discarding its work."""
        return self._sync.rolled_back

    # ---- reading, as of now ---------------------------------------------

    def revs(self, revisions: AsyncRevsetLike = "all()") -> AsyncRevset:
        """A revset over the block's current state; commits in it follow
        their changes, as verb arguments do."""
        return AsyncRevset((_Leaf(revisions),), self)

    async def __getitem__(self, revision: AsyncRevsetLike) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync[_resolved(revision)]))

    @property
    def working_copy(self) -> _Pending[AsyncCommit]:
        """`@` as of now."""
        return _Pending(lambda: self._run(lambda: self._wrap(self._sync.working_copy)))

    @property
    def bookmarks(self) -> _Pending[dict[str, Bookmark[AsyncCommit]]]:
        """Local bookmarks as of now."""
        return _Pending(lambda: self._run(lambda: {
            name: _lift_bookmark(ref, self) for name, ref in self._sync.bookmarks.items()}))

    @property
    def tags(self) -> _Pending[dict[str, Tag[AsyncCommit]]]:
        return _Pending(lambda: self._run(lambda: {
            name: _lift_tag(ref, self) for name, ref in self._sync.tags.items()}))

    # ---- refs ---------------------------------------------------------------

    async def set_bookmark(self, name: str, revision: AsyncRevsetLike) -> None:
        """``tx.bookmarks[name] = revision`` in `pyjj.Transaction`."""
        def go() -> None:
            self._sync.bookmarks[name] = _resolved(revision)  # type: ignore[assignment]
        await self._run(go)

    async def delete_bookmark(self, name: str) -> None:
        """``del tx.bookmarks[name]``. Raises `KeyError` when absent."""
        def go() -> None:
            del self._sync.bookmarks[name]
        await self._run(go)

    async def rename_bookmark(self, old: str, new: str, *, overwrite: bool = False) -> None:
        """``tx.bookmarks.rename(old, new)`` in `pyjj.Transaction`."""
        await self._run(lambda: self._sync.bookmarks.rename(old, new, overwrite=overwrite))

    async def advance_bookmarks(self, names: str | Sequence[str] | None = None, *,
                                to: AsyncRevsetLike | None = None) -> list[str]:
        """``tx.bookmarks.advance(names, to=to)`` in `pyjj.Transaction`."""
        return await self._run(
            lambda: self._sync.bookmarks.advance(names, to=_maybe(to)))

    async def set_tag(self, name: str, revision: AsyncRevsetLike) -> None:
        def go() -> None:
            self._sync.tags[name] = _resolved(revision)  # type: ignore[assignment]
        await self._run(go)

    async def delete_tag(self, name: str) -> None:
        def go() -> None:
            del self._sync.tags[name]
        await self._run(go)

    async def track(self, name: str, remote: str) -> None:
        await self._run(functools.partial(self._sync.track, name, remote))

    async def untrack(self, name: str, remote: str) -> None:
        await self._run(functools.partial(self._sync.untrack, name, remote))

    async def track_tag(self, name: str, remote: str) -> None:
        await self._run(functools.partial(self._sync.track_tag, name, remote))

    async def untrack_tag(self, name: str, remote: str) -> None:
        await self._run(functools.partial(self._sync.untrack_tag, name, remote))

    async def forget_bookmark(self, name: str, *, include_remotes: bool = False) -> None:
        await self._run(functools.partial(
            self._sync.forget_bookmark, name, include_remotes=include_remotes))

    # ---- verbs --------------------------------------------------------------

    async def describe(self, revision: AsyncRevsetLike, message: str) -> AsyncCommit:
        return self._wrap(await self._run(
            lambda: self._sync.describe(_resolved(revision), message)))

    async def edit(self, revision: AsyncRevsetLike) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.edit(_resolved(revision))))

    async def new(self, parents: AsyncRevsetLike | None = None, message: str | None = None,
                  *, after: AsyncRevsetLike | None = None,
                  before: AsyncRevsetLike | None = None, edit: bool = True) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.new(
            _maybe(parents), message, after=_maybe(after), before=_maybe(before), edit=edit)))

    async def commit(self, message: str) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.commit(message)))

    async def squash(self, revision: AsyncRevsetLike = "@", *,
                     into: AsyncRevsetLike | None = None,
                     paths: Sequence[str] | None = None, hunks: Iterable[Hunk] | None = None,
                     keep_emptied: bool = False) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.squash(
            _resolved(revision), into=_maybe(into), paths=paths, hunks=hunks,
            keep_emptied=keep_emptied)))

    async def split(self, revision: AsyncRevsetLike = "@", *,
                    paths: Sequence[str] | None = None, hunks: Iterable[Hunk] | None = None,
                    message: str | None = None,
                    parallel: bool = False) -> tuple[AsyncCommit, AsyncCommit]:
        first, second = await self._run(lambda: self._sync.split(
            _resolved(revision), paths=paths, hunks=hunks, message=message,
            parallel=parallel))
        return self._wrap(first), self._wrap(second)

    async def abandon(self, revisions: AsyncRevsetLike, *, retain_bookmarks: bool = False,
                      restore_descendants: bool = False) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(lambda: self._sync.abandon(
            _resolved(revisions), retain_bookmarks=retain_bookmarks,
            restore_descendants=restore_descendants)))

    async def absorb(self, revision: AsyncRevsetLike = "@", *,
                     into: AsyncRevsetLike | None = None,
                     paths: Sequence[str] | None = None) -> Absorbed[AsyncCommit]:
        done = await self._run(lambda: self._sync.absorb(
            _resolved(revision), into=_maybe(into), paths=paths))
        return Absorbed(source=None if done.source is None else self._wrap(done.source),
                        into=tuple(self._wrap_all(done.into)), rebased=done.rebased)

    async def rebase(self, *, revisions: AsyncRevsetLike | None = None,
                     source: AsyncRevsetLike | None = None,
                     branch: AsyncRevsetLike | None = None,
                     onto: AsyncRevsetLike | None = None,
                     after: AsyncRevsetLike | None = None,
                     before: AsyncRevsetLike | None = None) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(lambda: self._sync.rebase(
            revisions=_maybe(revisions), source=_maybe(source), branch=_maybe(branch),
            onto=_maybe(onto), after=_maybe(after), before=_maybe(before))))

    async def restore(self, paths: Sequence[str] | None = None, *,
                      into: AsyncRevsetLike = "@",
                      from_: AsyncRevsetLike | None = None) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.restore(
            paths, into=_resolved(into), from_=_maybe(from_))))

    async def duplicate(self, revisions: AsyncRevsetLike, *,
                        onto: AsyncRevsetLike | None = None,
                        after: AsyncRevsetLike | None = None,
                        before: AsyncRevsetLike | None = None) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(lambda: self._sync.duplicate(
            _resolved(revisions), onto=_maybe(onto), after=_maybe(after),
            before=_maybe(before))))

    async def revert(self, revisions: AsyncRevsetLike, *,
                     onto: AsyncRevsetLike | None = None,
                     after: AsyncRevsetLike | None = None,
                     before: AsyncRevsetLike | None = None) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(lambda: self._sync.revert(
            _resolved(revisions), onto=_maybe(onto), after=_maybe(after),
            before=_maybe(before))))

    async def resolve(self, revision: AsyncRevsetLike = "@",
                      contents: Mapping[str, str | bytes] | None = None, *,
                      take: Literal["ours", "theirs"] | None = None,
                      paths: Sequence[str] | None = None) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.resolve(
            _resolved(revision), contents, take=take, paths=paths)))

    async def fix(self, source: AsyncRevsetLike | None = None, *,
                  fixer: Callable[[str, bytes], bytes | None] | None = None,
                  paths: Sequence[str] | None = None, include_unchanged_files: bool = False,
                  all_lines: bool = False) -> Fixed[AsyncCommit]:
        """`fixer` and the tools run on the block's thread, not the
        event loop."""
        done = await self._run(lambda: self._sync.fix(
            _maybe(source), fixer=fixer, paths=paths,
            include_unchanged_files=include_unchanged_files, all_lines=all_lines))
        return Fixed(checked=done.checked, fixed=tuple(self._wrap_all(done.fixed)),
                     runs=done.runs)

    async def run_each(self, command: Sequence[str] | Callable[[Path, Commit], bool | None],
                       revisions: AsyncRevsetLike | None = None, *, ignore_errors: bool = False,
                       keep_changes: bool = False, ignore_changes: bool = False,
                       restore_descendants: bool = False, subdirectory: str = "",
                       sparse: Sparse = "copy", clean: bool = False,
                       jobs: int | None = None, sandbox: bool = False) -> Ran[AsyncCommit]:
        """A function `command` runs on the block's thread and gets the
        synchronous `Commit`."""
        done = await self._run(lambda: self._sync.run_each(
            command, _maybe(revisions), ignore_errors=ignore_errors,
            keep_changes=keep_changes, ignore_changes=ignore_changes,
            restore_descendants=restore_descendants, subdirectory=subdirectory,
            sparse=sparse, clean=clean, jobs=jobs, sandbox=sandbox))
        return Ran(tuple(RunResult(self._wrap(r.commit), r.returncode, r.stdout, r.stderr,
                                   r.changed) for r in done.results),
                   done.rewritten, done.rebased)

    async def parallelize(self, revisions: AsyncRevsetLike = "@") -> list[AsyncCommit]:
        return self._wrap_all(await self._run(
            lambda: self._sync.parallelize(_resolved(revisions))))

    async def set_executable(self, paths: Sequence[str], executable: bool = True, *,
                             revision: AsyncRevsetLike = "@") -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.set_executable(
            paths, executable, revision=_resolved(revision))))

    async def write_files(self, contents: Mapping[str, str | bytes | None], *,
                          revision: AsyncRevsetLike = "@",
                          restore_descendants: bool = False) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.write_files(
            contents, revision=_resolved(revision),
            restore_descendants=restore_descendants)))

    async def delete_files(self, filesets: str | Sequence[str], *,
                           revision: AsyncRevsetLike = "@",
                           restore_descendants: bool = False) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.delete_files(
            filesets, revision=_resolved(revision),
            restore_descendants=restore_descendants)))

    async def sign(self, revisions: AsyncRevsetLike | None = None, *,
                   key: str | None = None) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(
            lambda: self._sync.sign(_maybe(revisions), key=key)))

    async def metaedit(self, revisions: AsyncRevsetLike = "@", *, message: str | None = None,
                       author: tuple[str, str] | None = None, update_author: bool = False,
                       author_timestamp: datetime | None = None,
                       update_author_timestamp: bool = False, update_change_id: bool = False,
                       force_rewrite: bool = False) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(lambda: self._sync.metaedit(
            _resolved(revisions), message=message, author=author, update_author=update_author,
            author_timestamp=author_timestamp, update_author_timestamp=update_author_timestamp,
            update_change_id=update_change_id, force_rewrite=force_rewrite)))

    async def simplify_parents(self, revisions: AsyncRevsetLike | None = None
                               ) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(
            lambda: self._sync.simplify_parents(_maybe(revisions))))

    async def next(self, offset: int = 1, *, edit: bool | None = None, conflict: bool = False,
                   choose: Callable[[list[Commit]], Commit] | None = None) -> AsyncCommit:
        """`choose` runs on the block's thread and gets synchronous
        `Commit` values, as `run_each`'s function does."""
        return self._wrap(await self._run(lambda: self._sync.next(
            offset, edit=edit, conflict=conflict, choose=choose)))

    async def prev(self, offset: int = 1, *, edit: bool | None = None, conflict: bool = False,
                   choose: Callable[[list[Commit]], Commit] | None = None) -> AsyncCommit:
        return self._wrap(await self._run(lambda: self._sync.prev(
            offset, edit=edit, conflict=conflict, choose=choose)))

    async def unsign(self, revisions: AsyncRevsetLike) -> list[AsyncCommit]:
        return self._wrap_all(await self._run(
            lambda: self._sync.unsign(_resolved(revisions))))


def _maybe(value: AsyncRevsetLike | None) -> RevsetLike | None:
    return None if value is None else _resolved(value)


# ---- revsets --------------------------------------------------------------

_ONE = (str, Revset, Commit, Bookmark, Tag, RemoteBookmark, RemoteTag, WorkspaceRef)


class _Leaf:
    """A revision argument inside an `AsyncRevset`, kept as given until
    the revset is evaluated."""

    __slots__ = ("value",)

    def __init__(self, value: AsyncRevsetLike) -> None:
        # Rendered more than once (str, then evaluation): a generator
        # would be spent after the first.
        self.value: AsyncRevsetLike = (
            value if isinstance(value, (*_ONE, AsyncRevset, AsyncCommit))
            else tuple(value))  # type: ignore[arg-type]


class AsyncRevset:
    """`pyjj.Revset`, awaited: a query, evaluated anew on each use.

    Build it the same way (``|``, ``&``, ``-``, `ancestors`, ...);
    evaluate it with ``async for``, `list`, `one`, `first`, `count`,
    `exists` and `contains`. `str()` is the jj expression, with commits
    as their ids; inside a block, evaluation follows their changes.
    """

    __slots__ = ("_parts", "_view")

    def __init__(self, parts: tuple[str | _Leaf, ...], view: _View) -> None:
        self._parts = parts
        self._view = view

    def __str__(self) -> str:
        return "".join(part if isinstance(part, str) else _text(_plain(part.value))
                       for part in self._parts)

    def __repr__(self) -> str:
        return f"AsyncRevset({str(self)!r})"

    @property
    def expression(self) -> str:
        return str(self)

    def _render(self) -> str:
        """The expression as evaluated: on the view's thread, with a
        block's commits followed."""
        return "".join(part if isinstance(part, str) else self._view._leaf_text(part.value)
                       for part in self._parts)

    # ---- building ---------------------------------------------------

    def _wrap(self, before: str, after: str) -> AsyncRevset:
        return AsyncRevset((before, *self._parts, after), self._view)

    def _with(self, op: str, other: AsyncRevsetLike, *, reflected: bool = False) -> AsyncRevset:
        mine, theirs = ("(", *self._parts, ")"), ("(", _Leaf(other), ")")
        left, right = (theirs, mine) if reflected else (mine, theirs)
        return AsyncRevset((*left, op, *right), self._view)

    def __or__(self, other: AsyncRevsetLike) -> AsyncRevset:
        return self._with("|", other)

    def __and__(self, other: AsyncRevsetLike) -> AsyncRevset:
        return self._with("&", other)

    def __sub__(self, other: AsyncRevsetLike) -> AsyncRevset:
        return self._with("~", other)

    def __ror__(self, other: AsyncRevsetLike) -> AsyncRevset:
        return self._with("|", other, reflected=True)

    def __rand__(self, other: AsyncRevsetLike) -> AsyncRevset:
        return self._with("&", other, reflected=True)

    def parents(self) -> AsyncRevset:
        return self._wrap("(", ")-")

    def children(self) -> AsyncRevset:
        return self._wrap("(", ")+")

    def ancestors(self) -> AsyncRevset:
        return self._wrap("::(", ")")

    def descendants(self) -> AsyncRevset:
        return self._wrap("(", ")::")

    def since(self, base: AsyncRevsetLike) -> AsyncRevset:
        """`base..x`."""
        return AsyncRevset(("(", _Leaf(base), ")..(", *self._parts, ")"), self._view)

    def roots(self) -> AsyncRevset:
        return self._wrap("roots(", ")")

    def heads(self) -> AsyncRevset:
        return self._wrap("heads(", ")")

    # ---- evaluating -------------------------------------------------

    def _sync(self) -> Revset:
        return Revset(self._render(), self._view._sync)

    async def list(self) -> list[AsyncCommit]:
        """One evaluation, kept."""
        view = self._view
        return await view._run(lambda: [view._wrap(c) for c in self._sync().list()])

    def __aiter__(self) -> _Items[AsyncCommit]:
        """The commits, in jj's order: children before parents."""
        return _Items(self.list)

    async def count(self) -> int:
        return await self._view._run(lambda: self._sync().count())

    async def exists(self) -> bool:
        """Whether it names any commit: `bool()` of a `pyjj.Revset`."""
        return await self._view._run(lambda: bool(self._sync()))

    async def contains(self, commit: AsyncCommit | Commit) -> bool:
        """``commit in revset`` of a `pyjj.Revset`."""
        target = commit._sync if isinstance(commit, AsyncCommit) else commit
        return await self._view._run(lambda: target in self._sync())

    async def one(self) -> AsyncCommit:
        """The single commit this names. Raises `pyjj.RevisionError` on
        none or several."""
        return self._view._wrap(await self._view._run(lambda: self._sync().one()))

    async def first(self) -> AsyncCommit | None:
        found = await self._view._run(lambda: self._sync().first())
        return None if found is None else self._view._wrap(found)

    def graph(self, limit: int | None = None) -> _Items[GraphRow[AsyncCommit]]:
        """``async for row in revset.graph()``: `pyjj.Revset.graph`."""
        view = self._view

        def rows() -> list[GraphRow[AsyncCommit]]:
            return [GraphRow(view._wrap(row.commit), row.edges)
                    for row in self._sync().graph(limit)]

        return _Items(lambda: view._run(rows))

    def __bool__(self) -> NoReturn:
        raise TypeError("an AsyncRevset is evaluated with await: use `await revset.exists()`")

    def __iter__(self) -> NoReturn:
        raise TypeError("an AsyncRevset is iterated with `async for`")

    def __contains__(self, commit: object) -> NoReturn:
        raise TypeError("an AsyncRevset is evaluated with await: "
                        "use `await revset.contains(commit)`")


# ---- commits --------------------------------------------------------------

class AsyncCommit:
    """`pyjj.Commit`, awaited: the same fields, and awaitable reads.

    Equal to another `AsyncCommit` with the same id. `sync` casts to the
    `pyjj.Commit`; inside an open block, its reads belong on the block's
    thread (`AsyncTransaction.run`).
    """

    __slots__ = ("_sync", "_view")

    def __init__(self, commit: Commit, view: _View) -> None:
        self._sync = commit
        self._view = view

    def __eq__(self, other: object) -> bool:
        return isinstance(other, AsyncCommit) and other._sync == self._sync

    def __hash__(self) -> int:
        return hash(self._sync)

    def __repr__(self) -> str:
        return f"<AsyncCommit {self}>"

    def __str__(self) -> str:
        return str(self._sync)

    @property
    def sync(self) -> Commit:
        return self._sync

    @property
    def raw(self) -> _bindings.Commit:
        return self._sync.raw

    # ---- fields -------------------------------------------------------

    @property
    def id(self) -> CommitId:
        return self._sync.id

    @property
    def change_id(self) -> ChangeId:
        return self._sync.change_id

    @property
    def description(self) -> str:
        return self._sync.description

    @property
    def subject(self) -> str:
        return self._sync.subject

    @property
    def author(self) -> Signature:
        return self._sync.author

    @property
    def committer(self) -> Signature:
        return self._sync.committer

    @property
    def has_conflict(self) -> bool:
        return self._sync.has_conflict

    @property
    def is_signed(self) -> bool:
        return self._sync.is_signed

    # ---- reads --------------------------------------------------------

    def _read(self, fn: Callable[[Commit], _T]) -> _Pending[_T]:
        return _Pending(lambda: self._view._run(functools.partial(fn, self._sync)))

    @property
    def short_id(self) -> _Pending[str]:
        return self._read(lambda c: c.short_id)

    @property
    def short_change_id(self) -> _Pending[str]:
        return self._read(lambda c: c.short_change_id)

    @property
    def parents(self) -> _Pending[tuple[AsyncCommit, ...]]:
        return self._read(lambda c: tuple(map(self._view._wrap, c.parents)))

    @property
    def parent(self) -> _Pending[AsyncCommit]:
        """The only parent. Raises `pyjj.RevisionError` on a merge or the
        root."""
        return self._read(lambda c: self._view._wrap(c.parent))

    @property
    def is_empty(self) -> _Pending[bool]:
        return self._read(lambda c: c.is_empty)

    @property
    def is_hidden(self) -> _Pending[bool]:
        return self._read(lambda c: c.is_hidden)

    @property
    def is_divergent(self) -> _Pending[bool]:
        return self._read(lambda c: c.is_divergent)

    async def verification(self) -> Verification | None:
        """`pyjj.Commit.verification`: runs the signing backend."""
        return await self._view._run(self._sync.verification)

    @property
    def revs(self) -> AsyncRevset:
        """This commit as a revset, to build on."""
        return AsyncRevset((_Leaf(self),), self._view)

    @property
    def tree(self) -> AsyncTree:
        return AsyncTree(self)

    async def diff(self, against: AsyncCommit | Commit | None = None) -> list[FileChange]:
        other = against._sync if isinstance(against, AsyncCommit) else against
        return await self._view._run(lambda: self._sync.diff(other))

    async def diff_stats(self, against: AsyncCommit | Commit | None = None,
                         paths: Sequence[str] | None = None,
                         whitespace: Whitespace = Whitespace.EXACT) -> list[FileStat]:
        other = against._sync if isinstance(against, AsyncCommit) else against
        return await self._view._run(lambda: self._sync.diff_stats(other, paths, whitespace))

    async def interdiff(self, other: AsyncCommit | Commit,
                        paths: Sequence[str] | None = None) -> list[FileChange]:
        theirs = other._sync if isinstance(other, AsyncCommit) else other
        return await self._view._run(lambda: self._sync.interdiff(theirs, paths))

    async def evolution(self, limit: int | None = None) -> list[Version[AsyncCommit]]:
        view = self._view

        def versions() -> list[Version[AsyncCommit]]:
            return [Version(view._wrap(v.commit), v.operation, v.predecessors)
                    for v in self._sync.evolution(limit)]

        return await view._run(versions)

    async def annotate(self, path: str) -> list[AnnotatedLine]:
        return await self._view._run(lambda: self._sync.annotate(path))

    async def conflicts(self) -> list[Conflict]:
        return await self._view._run(self._sync.conflicts)

    async def hunks(self, paths: Sequence[str] | None = None) -> list[Hunk]:
        """`pyjj.Commit.hunks`, read whole."""
        return await self._view._run(lambda: list(self._sync.hunks(paths)))


class AsyncTree:
    """`pyjj.Tree`, awaited: ``await tree["a.txt"]``,
    ``await tree.exists("a.txt")``, ``await tree.paths()``."""

    __slots__ = ("_commit",)

    def __init__(self, commit: AsyncCommit) -> None:
        self._commit = commit

    async def _run(self, fn: Callable[[_Tree], _T]) -> _T:
        commit = self._commit
        return await commit._view._run(lambda: fn(commit._sync.tree))

    async def __getitem__(self, path: str) -> bytes:
        """A file's content. `KeyError` when absent, `ValueError` when
        conflicted, as in `pyjj.Tree`."""
        return await self._run(lambda tree: tree[path])

    async def get(self, key: str, default: bytes | None = None) -> bytes | None:
        return await self._run(lambda tree: tree.get(key, default))

    async def text(self, path: str, encoding: str = "utf-8") -> str:
        return await self._run(lambda tree: tree.text(path, encoding))

    async def exists(self, path: str) -> bool:
        """``path in tree`` of a `pyjj.Tree`."""
        return await self._run(lambda tree: path in tree)

    async def paths(self) -> list[str]:
        """Every path, as iterating a `pyjj.Tree` yields them."""
        return await self._run(list)

    async def under(self, prefix: str) -> list[str]:
        return await self._run(lambda tree: tree.under(prefix))

    async def kind(self, path: str) -> FileKind:
        return await self._run(lambda tree: tree.kind(path))

    async def is_executable(self, path: str) -> bool:
        return await self._run(lambda tree: tree.is_executable(path))

    def __contains__(self, path: object) -> NoReturn:
        raise TypeError("an AsyncTree is read with await: use `await tree.exists(path)`")

    def __iter__(self) -> NoReturn:
        raise TypeError("an AsyncTree is read with await: use `await tree.paths()`")


def _inherit_docs(target: type, source: type) -> None:
    """Give each undocumented public member of `target` the docstring
    of its sync counterpart: the meaning is the same, awaited."""
    for name, member in vars(target).items():
        if name.startswith("_") or getattr(member, "__doc__", None):
            continue
        doc = getattr(inspect.getattr_static(source, name, None), "__doc__", None)
        if doc:
            member.__doc__ = doc


_inherit_docs(AsyncRepo, _repo.Repo)
_inherit_docs(AsyncTransaction, _repo.Transaction)
_inherit_docs(AsyncCommit, Commit)
_inherit_docs(AsyncRevset, Revset)
_inherit_docs(AsyncTree, _Tree)


if TYPE_CHECKING:
    _AsyncOne = (str | Revset | Commit | Bookmark[Any] | Tag[Any] | RemoteBookmark[Any]
                 | RemoteTag[Any] | WorkspaceRef[Any]
                 | AsyncRevset | AsyncCommit)
    #: A revision argument: what `pyjj` takes, and the async values.
    AsyncRevsetLike = _AsyncOne | Iterable[_AsyncOne]
    _View = AsyncRepo | AsyncTransaction
