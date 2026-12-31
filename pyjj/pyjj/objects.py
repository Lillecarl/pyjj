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
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Generic, Literal, Protocol

import pyjj_bindings as _bindings
from typing_extensions import TypeVar, override

from . import hunk as _hunk
from .errors import PyjjError
from .session import RevisionError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from pyjj_bindings import ReadonlyRepo, UserSettings

    from .fix import ToolRun
    from .mirror import Mirrored
    from .push import RefUpdate
    from .revset import Revset, RevsetLike

#: jj writes change ids in reverse hex: `z` is 0 and `k` is 15, so a
#: change id never reads as a commit id.
_REVERSE_DIGITS: Final = "zyxwvutsrqponmlk"
_HEX_DIGITS: Final = "0123456789abcdef"

#: The commit type a value carries: `Commit`, or `pyjj.aio.AsyncCommit`
#: for a value an `AsyncRepo` handed out.
_C = TypeVar("_C", default="Commit")
_D = TypeVar("_D")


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

    @property
    def raw(self) -> _bindings.Signature:
        """The binding `Signature`. A naive `timestamp` reads as UTC."""
        return _bindings.Signature(self.name, self.email, _stamp(self.timestamp))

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


class Whitespace(StrEnum):
    """How a line diff compares whitespace: jj's `-w` and `-b`."""

    EXACT = "exact"
    #: `-w`: whitespace never makes two lines differ.
    IGNORE_ALL = "ignore-all-space"
    #: `-b`: only a change in the amount of whitespace is ignored.
    IGNORE_CHANGE = "ignore-space-change"


@dataclass(frozen=True, slots=True)
class FileStat:
    """`jj diff --stat`'s numbers for one path.

    `added` and `removed` count lines, and are `None` for a binary file,
    where only `bytes_delta` means anything. A conflicted side counts
    its conflict markers as lines, as jj does. A rename reads as a
    removal and an addition.
    """

    path: str
    kind: ChangeKind
    added: int | None
    removed: int | None
    bytes_delta: int

    @classmethod
    def from_raw(cls, raw: _bindings.DiffStat) -> FileStat:
        return cls(raw.path, ChangeKind(raw.status), raw.added, raw.removed, raw.bytes_delta)

    @property
    def is_binary(self) -> bool:
        return self.added is None


class HunkKind(StrEnum):
    INSERT = "insert"
    DELETE = "delete"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True)
class Hunk:
    """One changed region of one file, in jj's line diff.

    `old` and `new` are the 1-based line numbers the hunk covers in the
    parent's file and in the commit's, as an editor shows them. `id`
    hashes the hunk's kind, its lines and three lines of context, so it
    names the same hunk after the commit is rewritten, as long as the
    hunk itself did not change; `index` does not survive that.

    Pass hunks to `Transaction.squash` and `Transaction.split` as
    ``hunks=``, to move or split off exactly those regions.
    """

    path: str
    index: int
    id: str
    kind: HunkKind
    removed: str
    added: str
    old: range
    new: range

    @classmethod
    def from_raw(cls, path: str, raw: _hunk.Hunk) -> Hunk:
        return cls(path, raw.index, raw.id, HunkKind(raw.type),
                   raw.removed.decode(), raw.added.decode(),
                   raw.old.numbers, raw.new.numbers)

    @property
    def short_id(self) -> str:
        """The id as `pyjj hunk list` prints it."""
        return _hunk.short_hunk_id(self.id)


class EdgeKind(StrEnum):
    #: A parent, inside the revset.
    DIRECT = "direct"
    #: The nearest ancestor inside the revset, past commits it leaves out.
    INDIRECT = "indirect"
    #: An ancestor outside the revset's domain, such as a range's base.
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class Edge:
    target: CommitId
    kind: EdgeKind


class SignatureStatus(StrEnum):
    #: The signature is valid, and the key is known.
    GOOD = "good"
    #: The signature is valid, but the key could not be checked.
    UNKNOWN = "unknown"
    #: The signature does not match what was signed.
    BAD = "bad"


@dataclass(frozen=True, slots=True)
class Verification:
    """The result of checking a commit's cryptographic signature.

    `key` and `display` come from the signing backend -- the key's
    fingerprint and the signer, for ssh and gpg -- and either may be
    `None`.
    """

    status: SignatureStatus
    key: str | None
    display: str | None

    @classmethod
    def from_raw(cls, raw: _bindings.Verification) -> Verification:
        return cls(SignatureStatus(raw.status), raw.key, raw.display)


@dataclass(frozen=True, slots=True)
class GraphRow(Generic[_C]):
    """One row of `jj log`'s graph: a commit and its edges down to the
    ancestors the revset keeps."""

    commit: _C
    edges: tuple[Edge, ...]


@dataclass(frozen=True, slots=True)
class Conflict:
    """One conflicted path of a commit.

    `sides` is how many versions disagree: 2 for an ordinary merge
    conflict. `markers` is the file with jj's conflict markers, as the
    working copy shows it, and `None` where the conflict is not
    between two files' text (a file against a directory, say).
    """

    path: str
    sides: int
    markers: str | None


@dataclass(frozen=True, slots=True)
class Fetched:
    """What `Repo.fetch` imported. `failed` names refs Git could not
    update; the rest of the fetch still happened."""

    remote: str
    failed: tuple[str, ...]
    abandoned: int
    rewritten: int


@dataclass(frozen=True, slots=True)
class RefState(Generic[_C]):
    """One side of a ref an operation moved.

    `targets` is where it points: one commit, or several while it is
    conflicted, when `removed` holds the conflict's other terms. Both
    are empty when the ref did not exist on that side. `tracked` is
    whether a remote ref was tracked, and `None` for a local one.
    """

    targets: tuple[_C, ...]
    removed: tuple[_C, ...]
    is_conflicted: bool
    tracked: bool | None

    @property
    def exists(self) -> bool:
        return bool(self.targets or self.removed)


@dataclass(frozen=True, slots=True)
class RefMove(Generic[_C]):
    """A ref an operation moved: a working copy, bookmark or tag, with
    `remote` set for a remote one."""

    name: str
    remote: str | None
    before: RefState[_C]
    after: RefState[_C]


@dataclass(frozen=True, slots=True)
class ChangeEdit(Generic[_C]):
    """One change an operation created, rewrote or abandoned: `added`
    holds its new versions, empty when abandoned; `removed` holds what
    they replaced, empty when created."""

    added: tuple[_C, ...]
    removed: tuple[_C, ...]


@dataclass(frozen=True, slots=True)
class OperationDiff(Generic[_C]):
    """What changed between two operations: `jj op diff`.

    `changes` lists changed changes in jj's order, limited by the
    ``changes_in`` revset; `hidden` and `visible` estimate, as
    ``(lower, upper)``, how many newly hidden and newly visible commits
    that left out. An `upper` of `None` means no bound.
    """

    changes: tuple[ChangeEdit[_C], ...]
    working_copies: tuple[RefMove[_C], ...]
    bookmarks: tuple[RefMove[_C], ...]
    tags: tuple[RefMove[_C], ...]
    remote_bookmarks: tuple[RefMove[_C], ...]
    remote_tags: tuple[RefMove[_C], ...]
    hidden: tuple[int, int | None]
    visible: tuple[int, int | None]

    def map(self, fn: Callable[[_C], _D]) -> OperationDiff[_D]:
        """The same diff with every commit passed through `fn`."""
        def state(s: RefState[_C]) -> RefState[_D]:
            return RefState(tuple(map(fn, s.targets)), tuple(map(fn, s.removed)),
                            s.is_conflicted, s.tracked)

        def moves(ms: tuple[RefMove[_C], ...]) -> tuple[RefMove[_D], ...]:
            return tuple(RefMove(m.name, m.remote, state(m.before), state(m.after)) for m in ms)

        return OperationDiff(
            tuple(ChangeEdit(tuple(map(fn, c.added)), tuple(map(fn, c.removed)))
                  for c in self.changes),
            moves(self.working_copies), moves(self.bookmarks), moves(self.tags),
            moves(self.remote_bookmarks), moves(self.remote_tags), self.hidden, self.visible)


@dataclass(frozen=True, slots=True)
class AbandonedOperations:
    """What `Repo.abandon_operations` did: how many operations left the
    log, and how many later ones it re-parented. Both 0 when nothing
    changed."""

    abandoned: int
    rewritten: int


@dataclass(frozen=True, slots=True)
class Imported:
    """What `Repo.import_git_refs` took in. `failed` names refs jj could
    not import; the rest of the import still happened."""

    failed: tuple[str, ...]
    abandoned: int
    rewritten: int


@dataclass(frozen=True, slots=True)
class Exported:
    """What `Repo.export_git_refs` could not write: bookmarks and tags
    whose Git ref moved, or whose name Git does not allow. Empty when
    everything was written."""

    failed_bookmarks: tuple[str, ...]
    failed_tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Remote:
    """A Git remote. `push_url` is where pushes go, the same as `url`
    unless the remote names its own."""

    name: str
    url: str
    push_url: str


@dataclass(frozen=True, slots=True)
class PushUpdate:
    """One ref a push moves on the remote: from `old` to `new`, `None`
    for absent on that side. `kind` is ``"bookmark"`` or ``"tag"``."""

    name: str
    old: CommitId | None
    new: CommitId | None
    kind: Literal["bookmark", "tag"] = "bookmark"

    @classmethod
    def from_raw(cls, raw: RefUpdate) -> PushUpdate:
        return cls(raw.name,
                   None if raw.before is None else CommitId(raw.before.hex()),
                   None if raw.after is None else CommitId(raw.after.hex()),
                   raw.kind.value)


@dataclass(frozen=True, slots=True)
class Pushed:
    """What `Repo.push` sent to `remote`.

    `updates` is what it asked for. `pushed` and `rejected` are the git
    ref names Git accepted and refused: a rejected ref moved on the
    remote since the last fetch, or the remote refused it, and the rest
    of the push still happened. `mirrored` is what became of each mirror
    of `remote` (config ``pyjj.mirrors``). `skipped` holds jj's reason for each
    ref it left out of a bulk push (`tracked`, `all`, `deleted`, or the
    default) -- a ref named outright raises `PushRefused`
    instead. A dry run, and a push with nothing to send, write nothing
    and send nothing.
    """

    remote: str
    updates: tuple[PushUpdate, ...]
    pushed: tuple[str, ...]
    rejected: tuple[str, ...]
    skipped: tuple[str, ...]
    dry_run: bool = False
    mirrored: tuple[Mirrored, ...] = ()


@dataclass(frozen=True, slots=True)
class AnnotatedLine:
    """One line of `jj file annotate`: the commit that last changed it.

    `line` is the line's bytes with its newline. `is_boundary` is true
    when history ran out before the search found the line's origin, as
    in a shallow clone; `commit_id` is then the oldest commit searched.
    """

    commit_id: CommitId
    line: bytes
    is_boundary: bool

    @classmethod
    def from_raw(cls, raw: _bindings.AnnotationLine) -> AnnotatedLine:
        return cls(CommitId(raw.commit_id.hex()), raw.line, raw.is_boundary)

    @property
    def text(self) -> str:
        """The line decoded as UTF-8, without its newline."""
        return self.line.decode().removesuffix("\n")


@dataclass(frozen=True, slots=True)
class Version(Generic[_C]):
    """One version of a change, from `Commit.evolution`.

    `operation` made it, and is `None` once that operation has left the
    operation log. `predecessors` are the versions it was rewritten
    from: none for the first, several where versions were squashed
    together.
    """

    commit: _C
    operation: Operation | None
    predecessors: tuple[CommitId, ...]


@dataclass(frozen=True, slots=True)
class Absorbed(Generic[_C]):
    """What `Transaction.absorb` moved.

    `source` is the source as it is now -- rewritten, or unchanged when
    nothing moved -- or `None` when everything moved out of it and jj
    abandoned it. `into` holds the ancestors that received changes,
    parents first.
    """

    source: _C | None
    into: tuple[_C, ...]
    rebased: int


@dataclass(frozen=True, slots=True)
class Fixed(Generic[_C]):
    """What `Transaction.fix` did.

    `checked` counts the commits that had a file to fix. `fixed` holds
    the commits a fix changed, as they are now. `runs` holds each tool
    run that failed or wrote to stderr; a failed run left its file as
    it was before that tool, as in jj.
    """

    checked: int
    fixed: tuple[_C, ...]
    runs: tuple[ToolRun, ...] = ()


@dataclass(frozen=True, slots=True)
class RunResult(Generic[_C]):
    """One revision's run in `Transaction.run`.

    `commit` is the revision as it is now. `returncode` is `None` when
    the subdirectory does not exist there, so nothing ran. `changed`
    says whether the run's tree was kept.
    """

    commit: _C
    returncode: int | None
    stdout: bytes
    stderr: bytes
    changed: bool

    @property
    def skipped(self) -> bool:
        return self.returncode is None

    @property
    def failed(self) -> bool:
        return self.returncode is not None and self.returncode != 0


@dataclass(frozen=True, slots=True)
class Ran(Generic[_C]):
    """What `Transaction.run` did: each revision's result, in the order
    they ran, and how many commits the kept trees rewrote and rebased."""

    results: tuple[RunResult[_C], ...]
    rewritten: int = 0
    rebased: int = 0


class BisectOutcome(StrEnum):
    #: `Bisected.commits` holds the first bad revision.
    FOUND = "found"
    #: Skipped revisions blur the edge: `Bisected.commits` are the first
    #: bad ones found, `Bisected.possibly` the skipped ones that may be.
    FOUND_DESPITE_SKIPS = "found-despite-skips"
    #: Nothing in the range evaluated bad.
    INDETERMINATE = "indeterminate"
    #: An evaluation asked to stop.
    ABORT = "abort"


@dataclass(frozen=True, slots=True)
class Bisected(Generic[_C]):
    """How `Repo.bisect` ended. Searching for the first good revision,
    "bad" reads "good" throughout."""

    outcome: BisectOutcome
    commits: tuple[_C, ...]
    possibly: tuple[_C, ...] = ()

    @property
    def first(self) -> _C:
        """The one revision found. Raises `PyjjError` when the search
        found none, or several."""
        if len(self.commits) != 1:
            raise PyjjError(f"bisect ended {self.outcome} with {len(self.commits)} revisions")
        return self.commits[0]


class _View(Protocol):
    """What a commit asks when a question needs more than the commit:
    a `Repo`, or a `Transaction` while one is open."""

    @property
    def _raw_repo(self) -> ReadonlyRepo: ...

    @property
    def settings(self) -> UserSettings: ...

    @property
    def _in_block(self) -> bool:
        """True for a view into an open block, whose writes are not in
        the operation log yet."""
        ...

    def _commit(self, raw: _bindings.Commit) -> Commit: ...

    def revs(self, revisions: RevsetLike = ...) -> Revset: ...


class FileKind(StrEnum):
    """What a path is in a tree."""

    FILE = "file"
    SYMLINK = "symlink"
    DIRECTORY = "dir"
    #: A Git submodule: the tree records a commit id, not content.
    SUBMODULE = "submodule"
    ABSENT = "absent"
    #: A conflict between versions of a file, which has marker text.
    FILE_CONFLICT = "file-conflict"
    #: Any other conflict, such as a file against a directory.
    OTHER_CONFLICT = "other-conflict"


_ABSENT: Final = frozenset({"absent", "dir"})


class Tree(Mapping[str, bytes]):
    """A commit's files, as a read-only mapping from path to content.

    `tree["a.txt"]` reads a file, `"a.txt" in tree` checks for it, and
    iterating yields every path. Paths are repository-relative with
    `/` separators. A conflicted path is present, but reading it raises
    `ValueError`: `Commit.conflicts()` gives its marker text and sides.
    """

    __slots__ = ("_commit",)

    def __init__(self, commit: _bindings.Commit) -> None:
        self._commit = commit

    def __getitem__(self, path: str) -> bytes:
        kind = self._commit.file_kind(path)
        if kind in _ABSENT:
            raise KeyError(path)
        if kind.endswith("conflict"):
            raise ValueError(f"{path} is conflicted; read it through Commit.conflicts()")
        return self._commit.read_file(path)

    @override
    def __contains__(self, path: object) -> bool:
        # Asks the tree for the entry's kind; reading the file to find
        # out would cost its whole content.
        return isinstance(path, str) and self._commit.file_kind(path) not in _ABSENT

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

    def kind(self, path: str) -> FileKind:
        """What `path` is. A directory and an absent path are not in the
        mapping, but `kind` tells them apart."""
        return FileKind(self._commit.file_kind(path))

    def is_executable(self, path: str) -> bool:
        """Whether `path` is a file with the executable bit set. False
        for a symlink or a conflict; `KeyError` when absent."""
        if path not in self:
            raise KeyError(path)
        return bool(self._commit.is_executable(path))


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
        """The only parent. Raises `RevisionError` on a merge or the root."""
        parents = self._raw.parent_ids
        if len(parents) != 1:
            raise RevisionError(f"{self} has {len(parents)} parents, not 1")
        return self._view._commit(self._view._raw_repo.get_commit(parents[0]))

    @property
    def revs(self) -> Revset:
        """This commit as a revset, to build on: `commit.revs.descendants()`."""
        return self._view.revs(self)

    # ---- history ------------------------------------------------------

    def evolution(self, limit: int | None = None) -> list[Version]:
        """Every version of this commit's change up to this one, newest
        first: `jj evolog`.

        It walks the operation log, so it finds versions no revset
        reaches any more. `limit` caps the count. An open block's
        rewrites join the log only when it ends, so inside one this
        raises `PyjjError`.
        """
        if self._view._in_block:
            raise PyjjError(f"evolution of {self}: an open block's rewrites are not in "
                            "the operation log yet; read it after the block")
        repo = self._view._raw_repo
        entries = repo.evolution_log([self._raw.id], limit)
        return [Version(self._view._commit(entry.commit),
                        None if entry.operation is None else Operation.from_raw(entry.operation),
                        tuple(CommitId(i.hex()) for i in entry.predecessor_ids))
                for entry in entries]

    def annotate(self, path: str) -> list[AnnotatedLine]:
        """Who last changed each line of `path` here: `jj file annotate`."""
        with self._index_reads("annotate"):
            lines = self._raw.annotate(self._view._raw_repo, path)
        return [AnnotatedLine.from_raw(line) for line in lines]

    # ---- state --------------------------------------------------------

    def _versions(self) -> Revset:
        # Asked of the view rather than the binding's repository, so that
        # inside a block it sees the block's own rewrites.
        return self._view.revs(f"change_id({self.change_id})")

    @property
    def is_hidden(self) -> bool:
        """No longer visible: rewritten into a newer version, or
        abandoned. jj keeps it, and its id still reads it."""
        return self not in self._versions()

    @property
    def is_divergent(self) -> bool:
        """Its change has more than one visible version, as when a
        change is rewritten in two places at once. jj prints each one
        ``(divergent)``, and its change id names none of them alone."""
        return self._versions().count() > 1

    @property
    def is_signed(self) -> bool:
        """Whether it carries a signature. `verification()` checks it."""
        return self._raw.is_signed

    def verification(self) -> Verification | None:
        """Check the signature with the configured signing backend.
        `None` when the commit is not signed."""
        raw = self._raw.verification
        return None if raw is None else Verification.from_raw(raw)

    # ---- content ------------------------------------------------------

    @property
    def tree(self) -> Tree:
        return Tree(self._raw)

    @property
    def is_empty(self) -> bool:
        """No changes against the parents, merged."""
        with self._index_reads("is_empty"):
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
            with self._index_reads("diff"):
                entries = self._raw.diff_from_parents(self._view._raw_repo)
        else:
            entries = against._raw.diff_with_copies(self._raw)
        return [FileChange.from_raw(entry) for entry in entries]

    def diff_stats(self, against: Commit | None = None, paths: Sequence[str] | None = None,
                   whitespace: Whitespace = Whitespace.EXACT) -> list[FileStat]:
        """Lines added and removed per path: `jj diff --stat`.

        Compares against the merged parents by default, as `diff()` does,
        or against `against`. `paths` narrows it to files or directories.
        It reads every changed file, so it costs more than `diff()`.
        """
        narrowed = None if paths is None else list(paths)
        if against is None:
            with self._index_reads("diff_stats"):
                stats = self._raw.diff_stats_from_parents(
                    self._view._raw_repo, self._view.settings, narrowed, compare=whitespace.value)
        else:
            stats = against._raw.diff_stats(self._raw, self._view.settings, narrowed,
                                            compare=whitespace.value)
        return [FileStat.from_raw(stat) for stat in stats]

    def interdiff(self, other: Commit, paths: Sequence[str] | None = None) -> list[FileChange]:
        """How this commit's changes differ from `other`'s: `jj interdiff
        --from other --to self`.

        A plain diff of the two commits also reports what changed
        between their parents. This leaves that out: it applies
        `other`'s changes to this commit's parents and compares the
        result with this commit.
        """
        with self._index_reads("interdiff"):
            entries = self._view._raw_repo.interdiff(
                other._raw, self._raw, None if paths is None else list(paths))
        return [FileChange.from_raw(entry) for entry in entries]

    @contextmanager
    def _index_reads(self, what: str) -> Iterator[None]:
        """Turn the binding's index miss into a reason and a way out.

        Inside a block the binding has only the index of the block's
        base, which lacks every commit the block made (`jj_lib`'s mutable
        index is not reachable from these reads). A read that walks
        ancestry -- a merge's parents, annotate -- misses there.
        """
        try:
            yield
        except _bindings.JjError as e:
            if "not found in index" not in str(e):
                raise
            raise PyjjError(
                f"{what} of {self}: it walks commits this open block made, which "
                "cannot be read inside it yet; read it after the block") from e

    def conflicts(self) -> list[Conflict]:
        """This commit's conflicted paths. Empty when `has_conflict` is
        false. `Transaction.resolve` takes edited `markers` back."""
        out: list[Conflict] = []
        for path, sides, _adds, _objects in self._raw.conflicted_paths():
            text = None
            if self._raw.file_kind(path) == "file-conflict":
                text = self._raw.materialize_conflict(self._view.settings, path).decode()
            out.append(Conflict(path, sides, text))
        return out

    def hunks(self, paths: Sequence[str] | None = None) -> Iterator[Hunk]:
        """This commit's changed regions, file by file, against the
        merged parents.

        `paths` narrows it to files or directories. Files are read as the
        iteration reaches them. A binary file has no line hunks and is
        left out; name it in ``paths=`` to move it whole. A conflicted
        file raises `ValueError`: resolve it first.
        """
        repo = self._view._raw_repo
        with self._index_reads("hunks"):
            changed = [entry.path for entry in
                       self._raw.diff_from_parents(repo, None if paths is None else list(paths))]
            before_all = self._raw.parent_contents(repo, changed)
        for path in changed:
            if self._raw.file_kind(path).endswith("conflict"):
                raise ValueError(f"{path}: the file has a conflict; resolve it first")
            before = before_all.get(path) or b""
            after = self._raw.read_file(path) if self._raw.file_exists(path) else b""
            if _hunk.is_binary(before) or _hunk.is_binary(after):
                continue
            for raw in _hunk.get_hunks(before, after):
                yield Hunk.from_raw(path, raw)


@dataclass(frozen=True, slots=True)
class _Ref(Generic[_C]):
    """A name pointing at commits.

    `targets` holds more than one commit only while the name is
    conflicted -- moved differently by concurrent operations -- which
    `target` refuses to guess about.
    """

    name: str
    targets: tuple[_C, ...]
    is_conflicted: bool

    @property
    def target(self) -> _C:
        """Where the name points. Raises `RevisionError` when it is
        conflicted."""
        if self.is_conflicted or len(self.targets) != 1:
            raise RevisionError(f"{self} is conflicted: {len(self.targets)} targets")
        return self.targets[0]


@dataclass(frozen=True, slots=True)
class Bookmark(_Ref[_C]):
    """A local bookmark and where it points."""

    raw: _bindings.Bookmark = field(compare=False, repr=False)

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class Tag(_Ref[_C]):
    """A local tag and where it points."""

    raw: _bindings.Tag = field(compare=False, repr=False)

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class RemoteBookmark(_Ref[_C]):
    """A bookmark as a remote last had it: jj's ``name@remote``.

    `tracked` is whether the local bookmark of the same name follows it:
    `jj git fetch` merges its moves into the local one, and `jj git push`
    may move or delete it. It says nothing about existence. An entry
    here means the remote had the bookmark at the last fetch, tracked or
    not, and local or not: `jj bookmark delete` keeps the remote one
    tracked, so that the next push deletes it, while `jj bookmark forget`
    stops tracking it. ``("main", "origin") in repo.remote_bookmarks``
    asks whether the remote has it.
    """

    remote: str
    tracked: bool
    raw: _bindings.RemoteBookmark = field(compare=False, repr=False)

    def __str__(self) -> str:
        return self.raw.symbol


@dataclass(frozen=True, slots=True)
class RemoteTag(_Ref[_C]):
    """A tag as a remote last had it: jj's ``name@remote``.

    `tracked` is whether the local tag of the same name follows it.
    """

    remote: str
    tracked: bool
    raw: _bindings.RemoteTag = field(compare=False, repr=False)

    def __str__(self) -> str:
        return self.raw.symbol


@dataclass(frozen=True, slots=True)
class WorkspaceRef(Generic[_C]):
    """A workspace and its working-copy commit: a `jj workspace list`
    row, and jj's ``NAME@``.

    `root` is where its files are, or `None` when the repository has no
    record of the path. Passed as a revision, it names the working-copy
    commit the workspace has where the revision is evaluated.
    """

    name: str
    target: _C
    root: Path | None

    def __str__(self) -> str:
        return self.name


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
    raw: _bindings.Operation = field(compare=False, repr=False)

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


def _stamp(moment: dt.datetime) -> _bindings.Timestamp:
    """The binding `Timestamp` for `moment`. A naive one reads as UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.UTC)
    offset = moment.utcoffset() or dt.timedelta()
    millis = (moment - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(milliseconds=1)
    return _bindings.Timestamp(millis, offset // dt.timedelta(minutes=1))


def _moment(stamp: _bindings.Timestamp) -> dt.datetime:
    zone = dt.timezone(dt.timedelta(minutes=stamp.tz_offset_minutes))
    return dt.datetime.fromtimestamp(stamp.millis_since_epoch / 1000, zone)
