"""What `jj git push` would send, and whether jj would let it.

`plan` is jj's selection and its refusals, shared by `pyjj git push`
and `Repo.push`: which bookmarks and tags a request names, what each
would move on each remote, and the commits jj will not publish. It
reads only. `to_sign` names what jj signs first, and `send` pushes.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pyjj_bindings import JjError, parse_ref_symbol

from .bookmark_moves import BookmarkExists
from .bookmark_moves import ensure_new as ensure_new_name
from .ref_names import GIT_REMOTE, select, symbol, symbols
from .errors import PyjjError
from .session import single_commit

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from pyjj_bindings import (
        Bookmark,
        Commit,
        CommitId,
        GitPushStats,
        ReadonlyRepo,
        RemoteBookmark,
        RemoteTag,
        RewrittenSignatures,
        Tag,
        Transaction,
        UserSettings,
        Workspace,
    )

#: The remote jj falls back to when nothing else names one.
DEFAULT_REMOTE: Final = "origin"

#: jj's `short()`: how much of an id a message shows.
_ID_LENGTH: Final = 12


class RefKind(StrEnum):
    BOOKMARK = "bookmark"
    TAG = "tag"

    @property
    def git_prefix(self) -> str:
        return "refs/heads/" if self is RefKind.BOOKMARK else "refs/tags/"


class Level(StrEnum):
    """How jj presents a line: `Warning: `, `Hint: `, or bare."""

    WARNING = "warning"
    HINT = "hint"
    STATUS = "status"


@dataclass(frozen=True, slots=True)
class Notice:
    """One thing jj says while it plans. `commit` is the commit a warning
    is about, which jj summarizes on the next line."""

    level: Level
    text: str
    commit: Commit | None = None


class PushRefused(PyjjError):
    """jj will not make this push. Nothing was sent or written.

    `hints` are jj's, `commit` is the commit it refuses to publish, and
    `is_usage` marks a request that cannot be right in any repository.
    """

    def __init__(self, message: str, *, hints: Sequence[str] = (), causes: Sequence[str] = (),
                 commit: Commit | None = None, is_usage: bool = False) -> None:
        super().__init__(message, hints=hints, causes=causes)
        self.commit = commit
        self.is_usage = is_usage


@dataclass(frozen=True, slots=True)
class RefUpdate:
    """`before` is what the remote is expected to hold and `after` what to
    put there, `None` for absent."""

    kind: RefKind
    name: str
    before: CommitId | None
    after: CommitId | None

    @property
    def git_ref(self) -> str:
        return self.kind.git_prefix + self.name


@dataclass(frozen=True, slots=True)
class RemotePush:
    """Everything one remote gets, bookmarks before tags."""

    remote: str
    updates: tuple[RefUpdate, ...]


@dataclass(frozen=True)
class Request:
    """What to push, in `jj git push`'s terms.

    With none of `bookmarks`, `tags`, `revisions`, `changes`, `named`,
    `all`, `tracked` and `deleted`, jj's default applies: the tracked
    bookmarks and tags on ``revsets.git-push``.
    """

    bookmarks: Sequence[str] = ()
    tags: Sequence[str] = ()
    revisions: Sequence[str] = ()
    changes: Sequence[str] = ()
    named: Sequence[str] = ()
    all: bool = False
    tracked: bool = False
    deleted: bool = False
    allow_empty: bool = False
    allow_conflicts: bool = False
    allow_private: bool = False


@dataclass(frozen=True)
class Plan:
    """What each remote gets, and the bookmarks to create with it."""

    pushes: tuple[RemotePush, ...] = ()
    created: Mapping[str, CommitId] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(len(push.updates) for push in self.pushes)


def configured_remotes(settings: UserSettings, key: str) -> list[str] | None:
    """The remote patterns at `key` (`git.push`, `git.fetch`), which may
    be a list or one name; `None` when unset."""
    try:
        return settings.get_string_list(key)
    except JjError:
        name = settings.get_string(key)
        return None if name is None else [name]


def remotes_to_push(repo: ReadonlyRepo, settings: UserSettings,
                    patterns: Sequence[str] | None, tell: Callable[[Notice], None]) -> list[str]:
    """The remotes `patterns` select, else `git.push`, else the only
    remote, else origin. Raises `PushRefused` when that is none."""
    known = repo.git_remotes()
    if patterns is None:
        patterns = configured_remotes(settings, "git.push")
    if patterns is None:
        if len(known) == 1:
            if known != [DEFAULT_REMOTE]:
                tell(Notice(Level.HINT, "Pushing to the only existing remote: "
                                        f"{symbol(known[0])}"))
            return known
        patterns = [DEFAULT_REMOTE]
    matched, unmatched = select(patterns, known)
    if unmatched:
        tell(Notice(Level.WARNING, f"No matching remotes for names: {symbols(unmatched)}"))
    if not matched:
        raise PushRefused("No git remotes to push to")
    return matched


def description(request: Request, pushes: Sequence[RemotePush]) -> str:
    """The operation description jj gives a push."""
    names = symbols(push.remote for push in pushes)
    remotes = f"git remote{'' if len(pushes) == 1 else 's'} {names}"
    if request.all:
        return f"push all bookmarks/tags to {remotes}"
    if request.tracked:
        return f"push all tracked bookmarks/tags to {remotes}"
    if request.deleted:
        return f"push all deleted bookmarks/tags to {remotes}"
    return f"push {updates_term(pushes)} to {remotes}"


def updates_term(pushes: Sequence[RemotePush]) -> str:
    """jj's `make_updates_term`: `bookmark main`, or `bookmarks a, b, tag v1`."""
    terms = []
    for kind in RefKind:
        names = list(dict.fromkeys(update.name for push in pushes for update in push.updates
                                   if update.kind is kind))
        if names:
            terms.append(f"{kind}{'' if len(names) == 1 else 's'} {symbols(names)}")
    return ", ".join(terms)


def plan(repo: ReadonlyRepo, settings: UserSettings, remotes: Sequence[str], request: Request,
         tell: Callable[[Notice], None]) -> Plan:
    """What to push to each of `remotes`, and the bookmarks `changes` and
    `named` create.

    A ref the request named outright and jj will not push raises
    `PushRefused`. One it picked in bulk is told and skipped.
    """
    bulk = request.all or request.tracked or request.deleted
    created = {} if bulk else _created_bookmarks(request, repo, settings, tell)
    pushes = []
    for remote in remotes:
        selection = _Selection(repo, settings, remote, request, created, tell)
        updates = selection.bulk() if bulk else selection.named()
        if updates:
            # Bookmarks first, each kind in the order it was selected.
            pushes.append(RemotePush(remote, tuple(
                update for kind in RefKind for update in updates if update.kind is kind)))
    return Plan(tuple(pushes), created)


class _Refs:
    """The local refs of one kind, and the ones `remote` has."""

    def __init__(self, repo: ReadonlyRepo, kind: RefKind, remote: str,
                 created: Mapping[str, CommitId]) -> None:
        self.kind = kind
        self.remote_name = remote
        self.created = created
        every: Sequence[RemoteBookmark] | Sequence[RemoteTag]
        self.local: dict[str, Bookmark | Tag]
        if kind is RefKind.BOOKMARK:
            self.local = {ref.name: ref for ref in repo.bookmarks()}
            every = repo.remote_bookmarks()
        else:
            self.local = {ref.name: ref for ref in repo.tags()}
            every = repo.remote_tags()
        self.remote = {ref.name: ref for ref in every if ref.remote == remote}
        #: Names a real remote tracks. The local Git-tracking remote does
        #: not count: every exported bookmark has a `name@git`.
        self.tracked_anywhere = {ref.name for ref in every
                                 if ref.tracked and ref.remote != GIT_REMOTE}
        self.names = sorted({*self.local, *self.remote})

    def is_tracked(self, name: str) -> bool:
        return name in self.remote and self.remote[name].tracked

    def is_local(self, name: str) -> bool:
        return name in self.local or name in self.created

    def classify(self, name: str, *, allow_new: bool, allow_delete: bool) -> RefUpdate | None:
        """jj's `classify_ref_push_action` and the two refusals around it.
        `None` when the remote already holds what the local ref holds."""
        kind, title = self.kind, self.kind.capitalize()
        local, remote = self.local.get(name), self.remote.get(name)
        tracked = self.is_tracked(name)
        local_target = (((self.created[name].hex(),), ()) if name in self.created
                        else _target(local))
        remote_target = _target(remote) if tracked else ((), ())
        if local_target == remote_target:
            return None
        shown, there = symbol(name), symbol(name, self.remote_name)
        if name not in self.created and local is not None and local.has_conflict:
            raise PushRefused(f"{title} {shown} is conflicted", hints=[
                f"Run `jj {kind} list` to inspect, and use `jj {kind} set` to fix it up."])
        if tracked and remote is not None and remote.has_conflict:
            raise PushRefused(f"{title} {there} is conflicted", hints=[
                f"Run `jj git fetch` to update the conflicted remote {kind}."])
        if remote is not None and not tracked:
            raise PushRefused(f"Non-tracking remote {kind} {there} exists", hints=[
                f"Run `jj bookmark track {there}` to import the remote bookmark."]
                if kind is RefKind.BOOKMARK else [])
        # A tracked remote ref can be absent: tracking a name the remote
        # lacks already said "create it".
        before = remote.target_ids[0] if tracked and remote and remote.target_ids else None
        after = (self.created[name] if name in self.created
                 else local.target_ids[0] if local is not None else None)
        if not tracked and not allow_new:
            raise PushRefused(f"Refusing to create new remote {kind} {there}", hints=[
                f"Run `jj {kind} track {there}` and try again."])
        if after is None and not allow_delete:
            raise PushRefused(f"Refusing to push deleted {kind} {shown}", hints=[
                "Push deleted bookmarks with --deleted or forget the bookmark to suppress "
                "this warning." if kind is RefKind.BOOKMARK
                else "Push deleted tags with --deleted."])
        return RefUpdate(kind, name, before, after)


class _Selection:
    """The refs one remote gets."""

    def __init__(self, repo: ReadonlyRepo, settings: UserSettings, remote: str,
                 request: Request, created: Mapping[str, CommitId],
                 tell: Callable[[Notice], None]) -> None:
        self.repo = repo
        self.settings = settings
        self.remote = remote
        self.request = request
        self.created = created
        self.tell = tell
        self.bookmarks = _Refs(repo, RefKind.BOOKMARK, remote, created)
        self.tags = _Refs(repo, RefKind.TAG, remote, {})
        self.validator = _Validator(repo, settings, remote, request)

    def bulk(self) -> list[RefUpdate]:
        """`--all`, `--tracked` and `--deleted`."""
        request = self.request
        return [update for refs in (self.bookmarks, self.tags) for name in refs.names
                if request.all or (request.tracked and refs.is_tracked(name))
                or (request.deleted and not refs.is_local(name))
                for update in self._skipping(refs, name, allow_new=True,
                                             allow_delete=request.deleted)]

    def named(self) -> list[RefUpdate]:
        """The refs the request names, then the ones on its revisions."""
        updates: list[RefUpdate] = []
        seen: set[tuple[RefKind, str]] = set()

        def take(refs: _Refs, name: str, allow_new: bool) -> None:
            if (refs.kind, name) in seen:
                return
            seen.add((refs.kind, name))
            update = refs.classify(name, allow_new=allow_new, allow_delete=True)
            if update is not None:
                updates.append(update)
            else:
                self.tell(Notice(Level.STATUS,
                                 f"{refs.kind.capitalize()} {symbol(name, self.remote)} "
                                 f"already matches {symbol(name)}"))

        for name in self.created:
            take(self.bookmarks, name, allow_new=True)
        for refs, patterns in ((self.bookmarks, self.request.bookmarks),
                               (self.tags, self.request.tags)):
            # A name with no local ref and an untracked remote one is not
            # a deleted ref, so it is not pushed at all.
            names = {*refs.names, *refs.created}
            matched, unmatched = select(patterns, (
                name for name in names if refs.is_local(name) or refs.is_tracked(name)))
            if unmatched:
                self.tell(Notice(Level.WARNING, f"No matching {refs.kind}s for names: "
                                                f"{symbols(unmatched)}"))
            for name in matched:
                take(refs, name, allow_new=name not in refs.tracked_anywhere)
        rejected = self.validator.check(updates)
        if rejected is not None:
            raise rejected.refusal()

        targets = self._revisions()
        for refs in (self.bookmarks, self.tags):
            for name, ref in sorted(refs.local.items()):
                if ((refs.kind, name) not in seen
                        and any(i.hex() in targets for i in ref.target_ids)):
                    updates += self._skipping(refs, name, allow_new=False, allow_delete=False)
        return updates

    def _skipping(self, refs: _Refs, name: str, *, allow_new: bool,
                  allow_delete: bool) -> list[RefUpdate]:
        """The update for one ref picked in bulk, or none and jj's reason."""
        try:
            update = refs.classify(name, allow_new=allow_new, allow_delete=allow_delete)
        except PushRefused as refused:
            self.tell(Notice(Level.WARNING, refused.message))
            for hint in refused.hints:
                self.tell(Notice(Level.HINT, hint))
            return []
        if update is None:
            return []
        rejected = self.validator.check([update])
        if rejected is None:
            return [update]
        self.tell(Notice(
            Level.WARNING, f"Won't push {refs.kind} {symbol(name)}: commit "
                           f"{rejected.commit.id.hex()[:_ID_LENGTH]} {rejected.reason}",
            rejected.commit))
        for hint in rejected.hints:
            self.tell(Notice(Level.HINT, hint))
        return []

    def _revisions(self) -> set[str]:
        """The bookmarked and tagged commits among `revisions`, or in jj's
        default revset when the request selects nothing at all."""
        request = self.request
        refs = [target for each in (self.bookmarks, self.tags)
                for ref in each.local.values() for target in ref.target_ids]
        found: set[str] = set()
        if not (request.bookmarks or request.tags or request.changes or request.revisions
                or request.named):
            text = self.settings.get_string("revsets.git-push") or "none()"
            found.update(c.id.hex() for c in self.repo.revset(
                self.settings, text, within=refs, variables={"remote": self.remote}))
            if not found:
                self.tell(Notice(Level.WARNING, "No bookmarks/tags found in revsets.git-push: "
                                                f"{text} (remote={symbol(self.remote)})"))
        for expression in request.revisions:
            commits = self.repo.revset(self.settings, expression, within=refs)
            if not commits:
                self.tell(Notice(Level.WARNING, "No bookmarks/tags point to the specified "
                                                f"revisions: {expression}"))
            found.update(c.id.hex() for c in commits)
        return found


def _target(ref: Bookmark | Tag | RemoteBookmark | RemoteTag | None
            ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A ref's whole target, comparable: what it points at and, for a
    conflicted one, what it moved away from."""
    if ref is None:
        return ((), ())
    return (tuple(i.hex() for i in ref.target_ids), tuple(i.hex() for i in ref.removed_ids))


def _created_bookmarks(request: Request, repo: ReadonlyRepo, settings: UserSettings,
                       tell: Callable[[Notice], None]) -> dict[str, CommitId]:
    """The bookmarks `changes` and `named` push, name to target.

    Neither moves a bookmark that already exists: jj refuses rather than
    guess which of the two the caller meant.
    """
    local = {b.name: [i.hex() for i in b.target_ids] for b in repo.bookmarks()}
    created: dict[str, CommitId] = {}

    def ensure_new(name: str) -> None:
        shown = symbol(name)
        hint = f"Use 'jj bookmark move' to move it, and 'jj git push -b {shown}' to push it"
        if name in created:
            raise PushRefused(f"Bookmark already exists: {shown}", hints=[hint])
        try:
            ensure_new_name(repo, name, exists_hint=hint)
        except BookmarkExists as e:
            raise PushRefused(e.message, hints=e.hints) from None

    if request.changes:
        commits = list({commit.id.hex(): commit for expression in request.changes
                        for commit in repo.revset(settings, expression)}.values())
        if not commits:
            raise PushRefused("Empty revision set")
        template = settings.get_string("templates.git_push_bookmark") or ""
        names = [change_bookmark_name(template, commit) for commit in commits]
        for name, commit in zip(names, commits, strict=True):
            # A bookmark already on the commit is what `changes` asked for.
            if local.get(name) != [commit.id.hex()]:
                ensure_new(name)
                tell(Notice(Level.STATUS, f"Creating bookmark {symbol(name)} for revision "
                                          f"{commit.change_id.reverse_hex()[:_ID_LENGTH]}"))
            created[name] = commit.id
    parsed = [_parse_named(spec) for spec in request.named]
    for name, commit in [(name, single_commit(repo, settings, revision))
                         for name, revision in parsed]:
        ensure_new(name)
        created[name] = commit.id
    return created


_TEMPLATE_TERM: Final = re.compile(
    r"""\s*(?:"(?P<text>[^"\\]*)"|'(?P<raw>[^']*)'"""
    r"""|(?P<id>change_id|commit_id)(?:\.short\(\s*(?P<length>\d*)\s*\))?)\s*(?P<more>\+\+|$)""")


def change_bookmark_name(template: str, commit: Commit) -> str:
    """The name `--change` gives the bookmark for `commit`.

    `template` is jj's `templates.git_push_bookmark`. Of jj's template
    language this reads what names a branch: strings, `change_id` and
    `commit_id` with `.short(N)`, joined by ``++``. Anything else is
    refused, since a guess would publish a wrong name.
    """
    name, at = "", 0
    while at < len(template) or not name:
        term = _TEMPLATE_TERM.match(template, at)
        if term is None or (term["more"] and term.end() == len(template)):
            if not template.strip():
                raise PushRefused("Empty bookmark name generated")
            raise PushRefused(
                f"Cannot read templates.git_push_bookmark: {template}", hints=[
                    "Join strings, `change_id.short()` and `commit_id.short()` with `++`, "
                    "or name the bookmark with `--named NAME=REVISION`."])
        if term["id"]:
            text = (commit.change_id.reverse_hex() if term["id"] == "change_id"
                    else commit.id.hex())
            length = term["length"]
            name += text if length is None else text[:int(length or _ID_LENGTH)]
        else:
            name += term["raw"] if term["text"] is None else term["text"]
        at = term.end()
        if not term["more"]:
            break
    if not name:
        raise PushRefused("Empty bookmark name generated")
    return name


def _parse_named(spec: str) -> tuple[str, str]:
    """`NAME=REVISION`, split at the first `=`."""
    hints = ["For example, `--named myfeature=@` is valid syntax"]
    name, sep, revision = spec.partition("=")
    if not sep:
        raise PushRefused(f"Argument '{spec}' must include '=' and have the form NAME=REVISION",
                          hints=hints, is_usage=True)
    if not name or not revision:
        raise PushRefused(f"Argument '{spec}' must have the form NAME=REVISION, with both NAME "
                          "and REVISION non-empty", hints=hints, is_usage=True)
    try:
        return parse_ref_symbol(name, "bookmark"), revision
    except JjError as e:
        raise PushRefused(f"Could not parse '{name}' as a bookmark name", causes=[e.message],
                          hints=hints, is_usage=True) from e


@dataclass(frozen=True, slots=True)
class _Rejected:
    """The first commit an update would publish and jj will not."""

    commit: Commit
    reason: str
    hints: tuple[str, ...]

    def refusal(self) -> PushRefused:
        return PushRefused(f"Won't push commit {self.commit.id.hex()[:_ID_LENGTH]} since it "
                           f"{self.reason}", hints=self.hints, commit=self.commit)


class _Validator:
    """jj's guard on what a push may put on the remote.

    It walks every commit an update would newly send -- everything the
    remote's bookmarks and tags do not already reach -- and names the
    first one jj will not send. Each accepted update extends what the
    remote is known to reach, so a later update in the same push does
    not walk the same commits again.
    """

    def __init__(self, repo: ReadonlyRepo, settings: UserSettings, remote: str,
                 request: Request) -> None:
        self.repo = repo
        self.settings = settings
        self.request = request
        self.private = ("" if request.allow_private
                        else settings.get_string("git.private-commits") or "")
        self.known = [i.hex() for ref in [*repo.remote_bookmarks(), *repo.remote_tags()]
                      if ref.remote == remote for i in ref.target_ids]

    def check(self, updates: Iterable[RefUpdate]) -> _Rejected | None:
        heads = [update.after.hex() for update in updates if update.after is not None]
        if not heads:
            return None
        expression = f"({' | '.join([*self.known, 'root()'])})..({' | '.join(heads)})"
        commits = self.repo.revset(self.settings, expression)
        private: Collection[str] = ()
        if self.private and self.private != "none()":
            private = {c.id.hex() for c in self.repo.revset(
                self.settings, self.private, within=[c.id for c in commits])}
        for commit in commits:
            reasons = []
            hints: tuple[str, ...] = ()
            if not commit.description and not self.request.allow_empty:
                reasons.append("has no description")
            if (not commit.author.name or not commit.author.email
                    or not commit.committer.name or not commit.committer.email):
                reasons.append("has no author and/or committer set")
            if commit.has_conflict and not self.request.allow_conflicts:
                reasons.append("has conflicts")
            if commit.id.hex() in private:
                reasons.append("is private")
                hints = (f"Configured git.private-commits: '{self.private}'",)
            if reasons:
                return _Rejected(commit, " and ".join(reasons), hints)
        self.known += heads
        return None


@dataclass(frozen=True, slots=True)
class ToSign:
    """The commits of a push `revsets.git-sign-on-push` names: `commits`
    to sign, and the `immutable` ones jj leaves alone."""

    commits: tuple[Commit, ...] = ()
    immutable: tuple[Commit, ...] = ()


def to_sign(repo: ReadonlyRepo, settings: UserSettings, planned: Plan,
            immutable: str = "immutable()") -> ToSign:
    """What jj signs before `planned` goes out."""
    wanted = settings.get_string("revsets.git-sign-on-push") or "none()"
    if wanted == "none()":
        return ToSign()
    ranges = []
    for push in planned.pushes:
        heads = [update.after.hex() for update in push.updates if update.after is not None]
        known = [i.hex() for ref in repo.remote_bookmarks() if ref.remote == push.remote
                 for i in ref.target_ids]
        if heads:
            ranges.append(f"(({' | '.join(known) or 'none()'})..({' | '.join(heads)}))")
    if not ranges:
        return ToSign()
    sending = repo.revset(settings, " | ".join(ranges))
    commits = repo.revset(settings, wanted, within=[c.id for c in sending])
    fixed = {c.id.hex() for c in repo.revset(settings, immutable, within=[c.id for c in commits])}
    return ToSign(tuple(c for c in commits if c.id.hex() not in fixed),
                  tuple(c for c in commits if c.id.hex() in fixed))


def after_signing(planned: Plan, rewritten: RewrittenSignatures) -> Plan:
    """`planned` with each commit signing replaced."""
    moved = {old.hex(): new.id for old, new in rewritten.targets}
    moved |= {old.hex(): new for old, new in rewritten.reparented}
    return Plan(
        tuple(replace(push, updates=tuple(
            replace(update, after=moved.get(update.after.hex(), update.after))
            if update.after is not None else update
            for update in push.updates)) for push in planned.pushes),
        {name: moved.get(target.hex(), target) for name, target in planned.created.items()})


def send(tx: Transaction, settings: UserSettings, push: RemotePush, options: Sequence[str],
         on_message: Callable[[str, str], object] | None = None) -> GitPushStats:
    """Push to one remote and record what it took in `tx`."""
    def updates(kind: RefKind) -> list[tuple[str, CommitId | None, CommitId | None]]:
        return [(update.name, update.before, update.after)
                for update in push.updates if update.kind is kind]

    stats = tx.git_push_updates(settings, push.remote, updates(RefKind.BOOKMARK), list(options),
                                tags=updates(RefKind.TAG), on_message=on_message)
    # Git answers for every ref it was given. A ref it says nothing about
    # means its answer was not understood, and that is not a success.
    answered = {*stats.pushed, *(name for name, _ in [*stats.rejected, *stats.remote_rejected])}
    unanswered = [update.git_ref for update in push.updates if update.git_ref not in answered]
    if unanswered:
        raise PyjjError(
            f"Git reported nothing for {', '.join(unanswered)}; pushed {stats.pushed}, "
            f"rejected {stats.rejected}, remote rejected {stats.remote_rejected}")
    return stats


def describe_update(repo: ReadonlyRepo, settings: UserSettings, update: RefUpdate) -> str:
    """jj's bracketed summary of one ref update: `move sideways from A
    to B`, `add to B`, `delete from A`. Ids are jj's 12-hex short form.

    The direction is read from the graph, since a sideways or backward
    move drops commits from the remote.
    """
    if update.before is None:
        if update.after is None:
            raise ValueError("an update moves nothing")
        return f"add to {update.after.hex()[:_ID_LENGTH]}"
    if update.after is None:
        return f"delete from {update.before.hex()[:_ID_LENGTH]}"
    old, new = update.before.hex(), update.after.hex()
    if repo.revset(settings, f"{old} & ::{new}"):
        direction = "forward"
    elif repo.revset(settings, f"{new} & ::{old}"):
        direction = "backward"
    else:
        direction = "sideways"
    return f"move {direction} from {old[:_ID_LENGTH]} to {new[:_ID_LENGTH]}"


def git_dir(workspace: Workspace) -> Path:
    """The Git directory every workspace of the repository shares. jj
    writes where it is, relative to the store, in ``git_target``."""
    store = Path(workspace.repo_path, "store")
    return (store / (store / "git_target").read_text(encoding="utf-8")).resolve()


def git_argv(workspace: Workspace) -> list[str]:
    """The start of a `git` command line for the repository behind `workspace`."""
    root = Path(workspace.workspace_root)
    return (["git", "-C", str(root)] if (root / ".git").exists()
            else ["git", "--git-dir", str(git_dir(workspace))])


def run_git_pre_push(workspace: Workspace, repo: ReadonlyRepo, push: RemotePush) -> None:
    """Run the repository's git `pre-push` hook, as `git push` does.

    jj_lib pushes with `--no-verify`. git finds the hook itself, so
    `core.hooksPath` and a worktree's hooks work. A refusal raises
    `PushRefused`.
    """
    root = Path(workspace.workspace_root)
    found = subprocess.run([*git_argv(workspace), "rev-parse", "--git-path", "hooks/pre-push"],
                           capture_output=True, text=True, check=False)
    if found.returncode != 0:
        raise PushRefused(f"Cannot find the git pre-push hook: {found.stderr.strip()}")
    hook = root / found.stdout.strip()
    if not os.access(hook, os.X_OK):
        return
    urls = {name: pushed or fetched for name, fetched, pushed in repo.git_remote_urls()}
    hexed = [(update.git_ref, update.before.hex() if update.before else None,
              update.after.hex() if update.after else None) for update in push.updates]
    width = next((len(sha) for _, old, new in hexed for sha in (old, new) if sha), 40)
    zero = "0" * width
    lines = "".join(f"{ref if new else '(delete)'} {new or zero} {ref} {old or zero}\n"
                    for ref, old, new in hexed)
    done = subprocess.run([str(hook), push.remote, urls.get(push.remote, push.remote)],
                          input=lines, text=True, cwd=root, check=False)
    if done.returncode != 0:
        raise PushRefused(f"The git pre-push hook refused the push (exit {done.returncode}).")


__all__ = [
    "Level", "Notice", "Plan", "PushRefused", "RefKind", "RefUpdate", "RemotePush", "Request",
    "ToSign", "after_signing", "change_bookmark_name", "configured_remotes",
    "describe_update", "description", "git_argv", "git_dir", "plan", "remotes_to_push",
    "run_git_pre_push", "send", "to_sign", "updates_term",
]
