"""What `jj git push` would send, and whether jj would let it.

`plan` is jj's selection and its refusals, shared by `pyjj git push`
and `Repo.push`: which bookmarks a request names, what each would move
on the remote, and the commits jj will not publish. It reads only; the
caller pushes.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pyjj_bindings import (
        Bookmark,
        CommitId,
        ReadonlyRepo,
        RemoteBookmark,
        UserSettings,
        Workspace,
    )

#: The remote jj falls back to when nothing else names one.
DEFAULT_REMOTE: Final = "origin"

#: The local Git-tracking remote a colocated repository has. It is not a
#: remote anyone pushes to, so it never counts as "the only one".
GIT_REMOTE: Final = "git"

#: The name `--change` gives a bookmark it creates. jj builds it from
#: `templates.git_push_bookmark`, whose default is `"push-" ++
#: change_id.short()`. A template a user changed would need jj's
#: template language, so only the default is supported.
CHANGE_PREFIX: Final = "push-"
CHANGE_ID_LENGTH: Final = 12

#: jj's `revsets.git-push`, named in the warning when it selects nothing.
DEFAULT_PUSH_REVSET: Final = "remote_bookmarks(remote=exact:remote)..@"


class PushRefused(PyjjError):
    """jj will not make this push. Nothing was sent or written."""


class _Skipped(Exception):
    """One ref update jj will not make.

    A bookmark the caller named is a `PushRefused`. One selected in bulk
    is a warning, and that bookmark alone is skipped.
    """


#: `(name, before, after)`: the commit the remote is expected to hold
#: and the one to put there, `None` for absent.
Update = tuple[str, "CommitId | None", "CommitId | None"]


@dataclass(frozen=True)
class Request:
    """What to push, in `jj git push`'s terms.

    With none of `bookmarks`, `revisions`, `changes`, `named`,
    `all`, `tracked` and `deleted`, jj's default applies: the
    bookmarks on ``remote_bookmarks(remote=REMOTE)..@``.
    """

    bookmarks: Sequence[str] = ()
    revisions: Sequence[str] = ()
    changes: Sequence[str] = ()
    named: Sequence[str] = ()
    all: bool = False
    tracked: bool = False
    deleted: bool = False
    allow_empty: bool = False
    allow_conflicts: bool = False
    allow_private: bool = False


@dataclass
class Plan:
    """`updates` to send, and the bookmarks `created` must set first."""

    updates: list[Update] = field(default_factory=list)
    created: dict[str, CommitId] = field(default_factory=dict)


def default_remote(repo: ReadonlyRepo, settings: UserSettings,
                   named: str | None = None) -> str:
    """`named`, else `git.push`, else the only remote, else origin."""
    if named:
        return named
    configured = settings.get_string("git.push")
    if configured:
        return configured
    remotes = [name for name in remote_names(repo) if name != GIT_REMOTE]
    if len(remotes) == 1:
        return remotes[0]
    return DEFAULT_REMOTE


def remote_names(repo: ReadonlyRepo) -> list[str]:
    """Every remote the repository knows; none for a non-git backend."""
    try:
        return repo.git_remotes()
    except Exception:  # noqa: BLE001 -- no git backend
        return []


def description(request: Request, updates: Sequence[Update], remote: str) -> str:
    """The operation description jj gives a push."""
    remotes = f"git remote {remote}"
    if request.all:
        return f"push all bookmarks/tags to {remotes}"
    if request.tracked:
        return f"push all tracked bookmarks/tags to {remotes}"
    if request.deleted:
        return f"push all deleted bookmarks/tags to {remotes}"
    return f"push {updates_term(updates)} to {remotes}"


def updates_term(updates: Sequence[Update]) -> str:
    """jj's `make_updates_term`: `bookmark main`, or `bookmarks a, b`."""
    names = list(dict.fromkeys(name for name, _, _ in updates))
    if len(names) == 1:
        return f"bookmark {names[0]}"
    return "bookmarks " + ", ".join(names)


def plan(repo: ReadonlyRepo, settings: UserSettings, remote: str, request: Request,
         warn: Callable[[str], None]) -> Plan:
    """What to push, and the bookmarks `--change` and `--named` create.

    jj's selection differs per request kind in two ways: which names it
    looks at, and whether creating or deleting a remote ref is allowed.
    A bookmark the request named outright and jj will not push raises
    `PushRefused`; one it picked in bulk goes to `warn` and is skipped.
    """
    local: dict[str, Bookmark | _Created] = {b.name: b for b in repo.bookmarks()}
    remotes = {b.name: b for b in repo.remote_bookmarks() if b.remote == remote}
    names = sorted(set(local) | set(remotes))
    validator = _Validator(repo, settings, remote, request)
    result = Plan()
    seen: set[str] = set()

    def take(name: str, allow_new: bool, allow_delete: bool, strict: bool) -> None:
        if name in seen:
            return
        seen.add(name)
        try:
            update = _classify(name, remote, local.get(name),
                               remotes.get(name), allow_new, allow_delete)
            if update is not None:
                refusal = validator.refusal(update[2])
                if refusal is not None:
                    raise _Skipped(refusal)
        except _Skipped as refusal:
            if strict:
                raise PushRefused(str(refusal)) from None
            warn(str(refusal))
            return
        if update is not None:
            result.updates.append(update)

    if request.all:
        for name in names:
            take(name, True, request.deleted, strict=False)
    elif request.tracked:
        for name in names:
            if name in remotes and remotes[name].tracked:
                take(name, False, request.deleted, strict=False)
    elif request.deleted:
        for name in names:
            if name not in local:
                take(name, False, True, strict=False)
    else:
        result.created = _create_bookmarks(request, repo, settings, local, remotes)
        for name, target in result.created.items():
            local[name] = _Created(name, target)
            take(name, True, False, strict=True)
        unmatched = [name for name in dict.fromkeys(
                         n for n in map(exact_name, request.bookmarks) if n is not None)
                     if name not in local and not (name in remotes and remotes[name].tracked)]
        if unmatched:
            warn(f"No matching bookmarks for names: {', '.join(unmatched)}")
        for name in names:
            if not any(matches(name, pattern) for pattern in request.bookmarks):
                continue
            # A name with no local bookmark and an untracked remote one
            # is not a deleted bookmark, so it is not pushed at all.
            if name not in local and not (name in remotes and remotes[name].tracked):
                continue
            take(name, not _has_tracked_remote(repo, name), True, strict=True)
        for name in _by_revisions(request, repo, settings, remote, local, warn):
            take(name, False, False, strict=False)
    return result


def describe_update(repo: ReadonlyRepo, settings: UserSettings,
                    before: CommitId | None, after: CommitId | None) -> str:
    """jj's bracketed summary of one ref update: `move sideways from A
    to B`, `add to B`, `delete from A`. Ids are jj's 12-hex short form.

    The direction is read from the graph, since a sideways or backward
    move drops commits from the remote.
    """
    if before is None:
        if after is None:
            raise ValueError("an update moves nothing")
        return f"add to {after.hex()[:12]}"
    if after is None:
        return f"delete from {before.hex()[:12]}"
    old, new = before.hex(), after.hex()
    if repo.revset(settings, f"{old} & ::{new}"):
        direction = "forward"
    elif repo.revset(settings, f"{new} & ::{old}"):
        direction = "backward"
    else:
        direction = "sideways"
    return f"move {direction} from {old[:12]} to {new[:12]}"


def run_git_pre_push(workspace: Workspace, repo: ReadonlyRepo, remote: str,
                     updates: Sequence[Update]) -> None:
    """Run the repository's git `pre-push` hook, as `git push` does.

    jj_lib pushes with `--no-verify`. git finds the hook itself, so
    `core.hooksPath` and a worktree's hooks work. A refusal raises
    `PushRefused`.
    """
    root = Path(workspace.workspace_root)
    git = (["git", "-C", str(root)] if (root / ".git").exists()
           else ["git", "--git-dir", str(Path(workspace.repo_path, "store", "git"))])
    found = subprocess.run([*git, "rev-parse", "--git-path", "hooks/pre-push"],
                           capture_output=True, text=True, check=False)
    if found.returncode != 0:
        raise PushRefused(f"Cannot find the git pre-push hook: {found.stderr.strip()}")
    hook = root / found.stdout.strip()
    if not os.access(hook, os.X_OK):
        return
    urls = {name: push or fetch for name, fetch, push in repo.git_remote_urls()}
    hexed = [(name, before.hex() if before else None, after.hex() if after else None)
             for name, before, after in updates]
    width = next((len(sha) for _, old, new in hexed for sha in (old, new) if sha), 40)
    zero = "0" * width
    lines = "".join(
        f"{f'refs/heads/{name}' if new else '(delete)'} {new or zero} "
        f"refs/heads/{name} {old or zero}\n"
        for name, old, new in hexed)
    done = subprocess.run([str(hook), remote, urls.get(remote, remote)],
                          input=lines, text=True, cwd=root, check=False)
    if done.returncode != 0:
        raise PushRefused(f"The git pre-push hook refused the push (exit {done.returncode}).")


class _Created:
    """A local bookmark `--change` or `--named` is about to create. It
    does not exist in the repository yet, so classification reads it
    from here rather than from the view."""

    has_conflict: bool = False
    removed_ids: Sequence[CommitId] = ()

    def __init__(self, name: str, target: CommitId) -> None:
        self.name = name
        self.target_ids = [target]


def _by_revisions(request: Request, repo: ReadonlyRepo, settings: UserSettings, remote: str,
                  local: dict[str, Bookmark | _Created],
                  warn: Callable[[str], None]) -> list[str]:
    """The bookmarks jj adds from `revisions`, or from its default revset.

    The default is `remote_bookmarks(remote=<remote>)..@`, narrowed to
    the commits a bookmark or a tag points at: the work this workspace
    has built on top of what the remote already holds.
    """
    if request.revisions:
        expressions = [f"({expr}) & (bookmarks() | tags())" for expr in request.revisions]
    elif request.bookmarks or request.changes or request.named:
        # The request named its bookmarks outright, so the default
        # revset does not run at all.
        return []
    else:
        expressions = [f'remote_bookmarks(remote=exact:"{remote}")..@'
                       " & (bookmarks() | tags())"]
    targets = set()
    for expression in expressions:
        for commit in repo.revset(settings, expression):
            targets.add(commit.id.hex())
    if not targets and not request.revisions:
        text = settings.get_string("revsets.git-push") or DEFAULT_PUSH_REVSET
        warn(f"No bookmarks/tags found in revsets.git-push: {text} (remote={remote})")
    return [name for name, bookmark in sorted(local.items())
            if any(i.hex() in targets for i in bookmark.target_ids)]


def _create_bookmarks(request: Request, repo: ReadonlyRepo, settings: UserSettings,
                      local: dict[str, Bookmark | _Created],
                      remotes: dict[str, RemoteBookmark]) -> dict[str, CommitId]:
    """The bookmarks `changes` and `named` create, name to target.

    Neither moves a bookmark that already exists: jj refuses rather
    than guessing which of the two the caller meant.
    """
    created: dict[str, CommitId] = {}
    for expression in request.changes:
        for commit in repo.revset(settings, expression):
            name = CHANGE_PREFIX + commit.change_id.reverse_hex()[:CHANGE_ID_LENGTH]
            _ensure_new(name, commit.id, local, remotes, reuse=True)
            created[name] = commit.id
    for spec in request.named:
        name, target = _parse_named(spec, repo, settings)
        _ensure_new(name, target, local, remotes, reuse=False)
        created[name] = target
    return created


def _ensure_new(name: str, target: CommitId, local: dict[str, Bookmark | _Created],
                remotes: dict[str, RemoteBookmark], reuse: bool) -> None:
    """`reuse` is whether an existing bookmark already at `target` is
    allowed. `changes` names a revision, so a bookmark that already
    says the same thing is what it asked for; `named` names the
    bookmark itself, so any existing one is a collision."""
    existing = local.get(name)
    if existing is not None:
        if reuse and [i.hex() for i in existing.target_ids] == [target.hex()]:
            return
        raise PushRefused(f"Bookmark already exists: {name}")
    if name in remotes and remotes[name].tracked:
        raise PushRefused(f"Tracked remote bookmarks exist for deleted bookmark: {name}")


def _parse_named(spec: str, repo: ReadonlyRepo, settings: UserSettings) -> tuple[str, CommitId]:
    """`NAME=REVISION`, split at the first `=`."""
    name, sep, revision = spec.partition("=")
    if not sep or not name or not revision:
        raise PushRefused(
            f"Argument '{spec}' must have the form NAME=REVISION, with both "
            "NAME and REVISION non-empty")
    commits = repo.revset(settings, revision)
    if len(commits) != 1:
        raise PushRefused(f"Revset '{revision}' resolved to {len(commits)} revisions")
    return name, commits[0].id


def matches(name: str, pattern: str) -> bool:
    """jj's string patterns, as far as a bookmark name needs them: a
    bare pattern is a glob, and the three prefixes name the rest."""
    tests: tuple[tuple[str, Callable[[str, str], bool]], ...] = (
        ("exact:", lambda n, p: n == p),
        ("glob:", fnmatch.fnmatchcase),
        ("substring:", lambda n, p: p in n),
    )
    for prefix, test in tests:
        if pattern.startswith(prefix):
            return test(name, _unquote(pattern[len(prefix):]))
    return fnmatch.fnmatchcase(name, pattern)


def exact_name(pattern: str) -> str | None:
    """The one name `pattern` can match, or `None` when it can match
    several. jj warns about these when they match nothing."""
    for prefix in ("exact:", "glob:"):
        if pattern.startswith(prefix):
            text = _unquote(pattern[len(prefix):])
            return text if prefix == "exact:" or not any(c in text for c in "*?[") else None
    if pattern.startswith("substring:") or any(c in pattern for c in "*?["):
        return None
    return pattern


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _has_tracked_remote(repo: ReadonlyRepo, name: str) -> bool:
    """Whether a real remote tracks this bookmark. jj uses it to decide
    that a bookmark the caller named may create a remote ref.

    The local Git-tracking remote does not count. Every exported
    bookmark has a `name@git`, so counting it would mean jj never
    created a remote bookmark from a name.
    """
    return any(b.name == name and b.tracked and b.remote != GIT_REMOTE
               for b in repo.remote_bookmarks())


def _classify(name: str, remote: str, local: Bookmark | _Created | None,
              remote_ref: RemoteBookmark | None, allow_new: bool,
              allow_delete: bool) -> Update | None:
    """jj's `classify_ref_push_action`, plus the two refusals around it.

    `None` when the remote already holds what the local bookmark holds.
    """
    tracked = remote_ref is not None and remote_ref.tracked
    local_target = _target(local)
    remote_target = _target(remote_ref) if tracked else ((), ())
    if local_target == remote_target:
        return None
    if local is not None and local.has_conflict:
        raise _Skipped(f"Bookmark {name} is conflicted")
    if tracked and remote_ref is not None and remote_ref.has_conflict:
        raise _Skipped(f"Bookmark {name}@{remote} is conflicted")
    if remote_ref is not None and not tracked:
        raise _Skipped(f"Non-tracking remote bookmark {name}@{remote} exists")
    # A tracked remote bookmark can be absent: `bookmark track NAME
    # --remote R` before R has NAME. Tracking it already said "create
    # it", so jj pushes it without --allow-new.
    before = (remote_ref.target_ids[0]
              if tracked and remote_ref is not None and remote_ref.target_ids else None)
    after = local.target_ids[0] if local is not None else None
    if before is None and not allow_new and not tracked:
        raise _Skipped(f"Refusing to create new remote bookmark {name}@{remote}")
    if after is None and not allow_delete:
        raise _Skipped(f"Refusing to push deleted bookmark {name}")
    return (name, before, after)


def _target(ref: Bookmark | RemoteBookmark | _Created | None
            ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A ref's whole target, comparable: what it points at and, for a
    conflicted one, what it moved away from."""
    if ref is None:
        return ((), ())
    return (tuple(i.hex() for i in ref.target_ids),
            tuple(i.hex() for i in getattr(ref, "removed_ids", ())))


class _Validator:
    """jj's guard on what a push may put on the remote.

    It walks every commit an update would newly send -- everything the
    remote's bookmarks and tags do not already reach; since jj 0.48 an
    immutable commit is checked like any other -- and names the
    first one jj will not send. Each accepted update extends what the
    remote is known to reach, so a later update in the same push does
    not walk the same commits again.
    """

    def __init__(self, repo: ReadonlyRepo, settings: UserSettings, remote: str,
                 request: Request) -> None:
        self.repo = repo
        self.settings = settings
        self.allow_empty = request.allow_empty
        self.allow_conflicts = request.allow_conflicts
        self.private = ("" if request.allow_private
                        else settings.get_string("git.private-commits") or "")
        self.known = [i.hex() for b in [*repo.remote_bookmarks(), *repo.remote_tags()]
                      if b.remote == remote for i in b.target_ids]

    def refusal(self, after: CommitId | None) -> str | None:
        """Why this update cannot be pushed, or `None`."""
        if after is None:
            return None
        reached = " | ".join([*self.known, "root()"])
        expression = f"({reached})..({after.hex()})"
        private_ids = set()
        if self.private and self.private != "none()":
            private_ids = {c.id.hex() for c in self.repo.revset(
                self.settings, f"({expression}) & ({self.private})")}
        for commit in self.repo.revset(self.settings, expression):
            reasons = []
            if not commit.description and not self.allow_empty:
                reasons.append("has no description")
            if (not commit.author.name or not commit.author.email
                    or not commit.committer.name or not commit.committer.email):
                reasons.append("has no author and/or committer set")
            if commit.has_conflict and not self.allow_conflicts:
                reasons.append("has conflicts")
            if commit.id.hex() in private_ids:
                reasons.append("is private")
            if reasons:
                return (f"Won't push commit {commit.id.hex()[:12]} since it "
                        + " and ".join(reasons))
        self.known.append(after.hex())
        return None
