"""The values a repository hands out: commits, ids, signatures, trees,
bookmarks and operations.

Every one is a *snapshot*. A `Commit` is one commit id, and a rewrite
makes a new commit rather than changing this one -- the same as in
jj, where `jj describe` gives the change a new commit id. Passing an
old `Commit` to a transaction verb still does the expected thing: the
transaction follows the change to its current version (see
`Transaction`).

Each wraps the binding object it came from, and `.raw` returns it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

import pyjj_bindings as _bindings

if TYPE_CHECKING:
    from pyjj_bindings import ReadonlyRepo, UserSettings

    from .revset import Revset, RevsetLike

#: jj writes change ids in reverse hex: `z` is 0 and `k` is 15, so a
#: change id never reads as a commit id.
_REVERSE_DIGITS: Final = "zyxwvutsrqponmlk"
_HEX_DIGITS: Final = "0123456789abcdef"


class CommitId(str):
    """A commit id: full lowercase hex, and a `str`.

    It compares equal to its hex text, serializes as JSON as-is, and
    works anywhere a revset string does.
    """

    __slots__ = ()

    @property
    def raw(self) -> _bindings.CommitId:
        return _bindings.CommitId(self)

    def short(self, length: int = 8) -> str:
        """A fixed-length prefix. `Commit.short_id` gives jj's shortest
        unique one instead."""
        return self[:length]


class ChangeId(str):
    """A change id: jj's reverse hex (`k`-`z`), and a `str`."""

    __slots__ = ()

    @classmethod
    def from_raw(cls, raw: _bindings.ChangeId) -> ChangeId:
        return cls(raw.reverse_hex())

    @property
    def raw(self) -> _bindings.ChangeId:
        forward = "".join(_HEX_DIGITS[_REVERSE_DIGITS.index(c)] for c in self)
        return _bindings.ChangeId(forward)

    def short(self, length: int = 8) -> str:
        return self[:length]


@dataclass(frozen=True, slots=True)
class Signature:
    """Who made a commit, and when, in their own timezone."""

    name: str
    email: str
    timestamp: dt.datetime

    @classmethod
    def from_raw(cls, raw: _bindings.Signature) -> Signature:
        return cls(raw.name, raw.email, _moment(raw.timestamp))

    def __str__(self) -> str:
        return f"{self.name} <{self.email}>"


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"
    #: Only the executable bit changed.
    EXECUTABLE = "executable"
    RENAMED = "renamed"
    COPIED = "copied"


@dataclass(frozen=True, slots=True)
class FileChange:
    """One path a diff touches. `source` is the old path of a rename or
    copy, otherwise `None`."""

    path: str
    kind: ChangeKind
    source: str | None = None

    @classmethod
    def from_raw(cls, raw: _bindings.DiffEntry) -> FileChange:
        return cls(raw.path, ChangeKind(raw.status), raw.source_path)


class _View(Protocol):
    """What a commit asks when a question needs more than the commit:
    a `Repo`, or a `Transaction` while one is open."""

    @property
    def _raw_repo(self) -> ReadonlyRepo: ...

    @property
    def settings(self) -> UserSettings: ...

    def _commit(self, raw: _bindings.Commit) -> Commit: ...

    def revs(self, revisions: RevsetLike = ...) -> Revset: ...


class Tree(Mapping[str, bytes]):
    """A commit's files, as a read-only mapping from path to content.

    `tree["a.txt"]` reads a file, `"a.txt" in tree` checks for it, and
    iterating yields every path. Paths are repository-relative with
    `/` separators. Reading a conflicted path raises `pyjj.JjError`;
    `Commit.raw.materialize_conflict` renders it with markers instead.
    """

    __slots__ = ("_commit",)

    def __init__(self, commit: _bindings.Commit) -> None:
        self._commit = commit

    def __getitem__(self, path: str) -> bytes:
        if not self._commit.file_exists(path):
            raise KeyError(path)
        return self._commit.read_file(path)

    def __iter__(self) -> Iterator[str]:
        return iter(self._commit.list_files())

    def __len__(self) -> int:
        return len(self._commit.list_files())

    def text(self, path: str, encoding: str = "utf-8") -> str:
        """A file's content, decoded."""
        return self[path].decode(encoding)

    def under(self, prefix: str) -> list[str]:
        """The paths at or under `prefix`, a file or a directory."""
        return self._commit.list_files([prefix])


class Commit:
    """One commit, as it was when it was read.

    Equal to another `Commit` with the same id, and hashable, so commits
    go in sets and dict keys. `str(commit)` is jj's one-line form:
    change id, commit id and subject.
    """

    __slots__ = ("_raw", "_view")

    def __init__(self, raw: _bindings.Commit, view: _View) -> None:
        self._raw = raw
        self._view = view

    @property
    def raw(self) -> _bindings.Commit:
        return self._raw

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Commit) and other._raw.id == self._raw.id

    def __hash__(self) -> int:
        return hash(self._raw.id)

    def __repr__(self) -> str:
        return f"<Commit {self}>"

    def __str__(self) -> str:
        subject = self.subject or "(no description set)"
        return f"{self.change_id.short()} {self.id.short()} {subject}"

    # ---- identity -----------------------------------------------------

    @property
    def id(self) -> CommitId:
        return CommitId(self._raw.id.hex())

    @property
    def change_id(self) -> ChangeId:
        return ChangeId.from_raw(self._raw.change_id)

    @property
    def short_id(self) -> str:
        """The shortest commit id prefix that is unique in the repository,
        the part `jj log` highlights."""
        repo = self._view._raw_repo
        length = repo.shortest_commit_id_prefix_len(self._raw.id, self._view.settings)
        return self.id[:length]

    @property
    def short_change_id(self) -> str:
        repo = self._view._raw_repo
        length = repo.shortest_change_id_prefix_len(self._raw.change_id, self._view.settings)
        return self.change_id[:length]

    # ---- metadata -----------------------------------------------------

    @property
    def description(self) -> str:
        return self._raw.description

    @property
    def subject(self) -> str:
        """The description's first line, empty when there is none."""
        lines = self._raw.description.splitlines()
        return lines[0] if lines else ""

    @property
    def author(self) -> Signature:
        return Signature.from_raw(self._raw.author)

    @property
    def committer(self) -> Signature:
        return Signature.from_raw(self._raw.committer)

    # ---- graph --------------------------------------------------------

    @property
    def parents(self) -> tuple[Commit, ...]:
        """The parent commits, in order. The order is part of a merge's
        identity."""
        repo = self._view._raw_repo
        return tuple(self._view._commit(repo.get_commit(parent))
                     for parent in self._raw.parent_ids)

    @property
    def parent(self) -> Commit:
        """The only parent. Raises `ValueError` on a merge or the root."""
        parents = self._raw.parent_ids
        if len(parents) != 1:
            raise ValueError(f"{self} has {len(parents)} parents, not 1")
        return self._view._commit(self._view._raw_repo.get_commit(parents[0]))

    @property
    def revs(self) -> Revset:
        """This commit as a revset, to build on: `commit.revs.descendants()`."""
        return self._view.revs(self)

    # ---- content ------------------------------------------------------

    @property
    def tree(self) -> Tree:
        return Tree(self._raw)

    @property
    def is_empty(self) -> bool:
        """No changes against the parents, merged."""
        return self._raw.is_empty(self._view._raw_repo)

    @property
    def has_conflict(self) -> bool:
        return self._raw.has_conflict

    def diff(self, against: Commit | None = None) -> list[FileChange]:
        """What this commit changes, with renames and copies detected.

        Against the merged parents by default, which is what `jj show`
        reports. Name `against` to compare with any other commit.
        """
        if against is None:
            entries = self._raw.diff_from_parents(self._view._raw_repo)
        else:
            entries = against._raw.diff_with_copies(self._raw)
        return [FileChange.from_raw(entry) for entry in entries]


@dataclass(frozen=True, slots=True)
class Bookmark:
    """A local bookmark and where it points.

    `targets` holds more than one commit only while the bookmark is
    conflicted, which `target` refuses to guess about.
    """

    name: str
    targets: tuple[Commit, ...]
    raw: _bindings.Bookmark

    @property
    def is_conflicted(self) -> bool:
        return self.raw.has_conflict

    @property
    def target(self) -> Commit:
        """Where the bookmark points. Raises `ValueError` when it is
        conflicted."""
        if self.raw.has_conflict or len(self.targets) != 1:
            raise ValueError(
                f"bookmark {self.name!r} is conflicted: {len(self.targets)} targets")
        return self.targets[0]


@dataclass(frozen=True, slots=True)
class Operation:
    """One entry of the operation log."""

    id: str
    description: str
    user: str
    started: dt.datetime
    ended: dt.datetime
    workspace: str | None
    parent_ids: tuple[str, ...]
    raw: _bindings.Operation

    @classmethod
    def from_raw(cls, raw: _bindings.Operation) -> Operation:
        return cls(
            id=raw.id,
            description=raw.description,
            user=f"{raw.username}@{raw.hostname}",
            started=_moment(raw.start_time),
            ended=_moment(raw.end_time),
            workspace=raw.workspace_name,
            parent_ids=tuple(raw.parent_ids),
            raw=raw,
        )

    def short(self, length: int = 12) -> str:
        return self.id[:length]


def _moment(stamp: _bindings.Timestamp) -> dt.datetime:
    zone = dt.timezone(dt.timedelta(minutes=stamp.tz_offset_minutes))
    return dt.datetime.fromtimestamp(stamp.millis_since_epoch / 1000, zone)
