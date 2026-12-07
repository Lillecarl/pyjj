"""git subcommand: git_push."""

from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _finish,
    _hook_args,
    _run_hooks,
    command,
    prompt_yes_no,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

#: Config: run the repository's git `pre-push` hook (pyjj-only).
_GIT_PUSH_HOOKS = "pyjj.git-push-hooks"

#: The remote jj falls back to when nothing else names one.
_DEFAULT_REMOTE = "origin"

#: The local Git-tracking remote a colocated repository has. It is not a
#: remote anyone pushes to, so it never counts as "the only one".
_GIT_REMOTE = "git"

#: The name `--change` gives a bookmark it creates. jj builds it from
#: `templates.git_push_bookmark`, whose default is `"push-" ++
#: change_id.short()`. A template a user changed would need jj's
#: template language, which pyjj-cli renders with Jinja, so only the
#: default is supported.
_CHANGE_PREFIX = "push-"
_CHANGE_ID_LENGTH = 12


class _Refused(Exception):
    """One ref update jj will not make.

    A bookmark the user named is an error. One selected in bulk is a
    warning, and that bookmark alone is skipped.
    """


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_push(args: argparse.Namespace) -> int:
    """`jj git push` -- push bookmarks to a Git remote."""
    with write_tx(args) as (settings, ws, repo, tx):
        remote = _remote(args, repo, settings)
        updates, created = _updates(args, repo, settings, remote)
        dry_run = getattr(args, "dry_run", False)
        if not updates:
            # jj 0.48 reaches the dry-run line with nothing to report; a
            # real run ends in the empty transaction's "Nothing changed."
            print("Dry-run requested, not pushing." if dry_run else "Nothing changed.",
                  file=sys.stderr)
            return 0
        # jj writes the whole report to stderr, as status. On stdout it
        # came out after any error, and `| tail` showed a refused push
        # ending in `Move forward bookmark main`.
        print(f"Changes to push to {remote}:", file=sys.stderr)
        for name, before, after in updates:
            print(f"  {_update_term(before, after)} bookmark {name}", file=sys.stderr)
        hook_updates = [pyjj.PushUpdate(name, before.hex() if before else None,
                                        after.hex() if after else None)
                        for name, before, after in updates]
        # Both before `--dry-run` returns, so a dry run reports a refusal.
        if settings.get_bool(_GIT_PUSH_HOOKS):
            _run_git_pre_push(ws, repo, remote, hook_updates)
        if pyjj.extensions.has_hooks(pyjj.HookPoint.PRE_PUSH, settings):
            _run_hooks(pyjj.HookPoint.PRE_PUSH, pyjj.PushContext(
                settings, ws, _hook_args(), repo=repo, remote=remote,
                updates=hook_updates, dry_run=dry_run))
        if dry_run:
            # jj stops before it writes anything, so a bookmark that
            # `--change` or `--named` would have created stays uncreated.
            print("Dry-run requested, not pushing.", file=sys.stderr)
            return 0
        if _needs_confirm(settings, len(updates)) and not prompt_yes_no("Continue?", False):
            print("Aborting; nothing was changed.", file=sys.stderr)
            return 0
        for name, target in created.items():
            tx.set_bookmark(name, target)
        stats = tx.git_push_updates(
            settings, remote, updates,
            list(getattr(args, "push_options", None) or []))
        _print_push_stats(stats)
        # Git answers for every ref it was given. A ref in none of the
        # three lists means its answer was not understood, and treating
        # that as success records nothing and exits 0.
        answered = {name for name in stats.pushed}
        answered |= {name for name, _ in [*stats.rejected, *stats.remote_rejected]}
        unanswered = [name for name, _, _ in updates
                      if f"refs/heads/{name}" not in answered]
        if unanswered:
            print("Error: Git reported nothing for "
                  + ", ".join(f"refs/heads/{name}" for name in unanswered)
                  + f"; pushed {stats.pushed}, rejected {stats.rejected}, "
                  f"remote rejected {stats.remote_rejected}", file=sys.stderr)
            return 1
        all_ok = not stats.rejected and not stats.remote_rejected
        if all_ok or stats.pushed:
            _finish(tx, _push_description(args, updates, remote),
                    settings, ws, repo, refusable=False)
        if pyjj.extensions.has_hooks(pyjj.HookPoint.POST_PUSH, settings):
            _run_hooks(pyjj.HookPoint.POST_PUSH, pyjj.PushContext(
                settings, ws, _hook_args(), repo=repo, remote=remote,
                updates=hook_updates, pushed=list(stats.pushed),
                rejected=[name for name, _ in [*stats.rejected, *stats.remote_rejected]]),
                written=True)
        if not all_ok:
            print("Error: Failed to push some bookmarks", file=sys.stderr)
            return 1
        return 0


def _needs_confirm(settings: pyjj.raw.UserSettings, count: int) -> bool:
    """`git.confirm-before-push`: `never` (default), `always`, or
    `on-multiple`, which asks only when more than one ref moves."""
    choice = settings.get_string("git.confirm-before-push") or "never"
    if choice not in ("never", "always", "on-multiple"):
        raise CommandError(
            f"Invalid type or value for git.confirm-before-push: {choice}")
    return choice == "always" or (choice == "on-multiple" and count > 1)


def _run_git_pre_push(ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo, remote: str,
                      updates: Sequence[pyjj.PushUpdate]) -> None:
    """Run the repository's git `pre-push` hook, as `git push` does.

    jj pushes with `--no-verify`, so a repository's hook never runs
    under jj; `pyjj.git-push-hooks` opts in. The hook gets git's
    arguments (remote, URL) and stdin lines, runs in the workspace
    root, and its non-zero exit refuses the push. `--git-path` honours
    `core.hooksPath` and finds a worktree's hooks.
    """
    root = Path(ws.workspace_root)
    git = (["git", "-C", str(root)] if (root / ".git").exists()
           else ["git", "--git-dir", str(Path(ws.repo_path, "store", "git"))])
    found = subprocess.run([*git, "rev-parse", "--git-path", "hooks/pre-push"],
                           capture_output=True, text=True)
    if found.returncode != 0:
        raise CommandError(f"Cannot find the git pre-push hook: {found.stderr.strip()}")
    hook = root / found.stdout.strip()
    if not os.access(hook, os.X_OK):
        return
    urls = {name: push or fetch for name, fetch, push in repo.git_remote_urls()}
    width = next((len(sha) for u in updates for sha in (u.old, u.new) if sha), 40)
    zero = "0" * width
    lines = "".join(
        f"{f'refs/heads/{u.name}' if u.new else '(delete)'} {u.new or zero} "
        f"refs/heads/{u.name} {u.old or zero}\n"
        for u in updates)
    done = subprocess.run([str(hook), remote, urls.get(remote, remote)],
                          input=lines, text=True, cwd=root)
    if done.returncode != 0:
        raise CommandError(f"The git pre-push hook refused the push (exit {done.returncode}).")


def _print_push_stats(stats: pyjj.raw.GitPushStats) -> None:
    """jj's `print_push_stats`, word for word."""
    for refs, heading, hint in (
        (stats.rejected,
         "The following references unexpectedly moved on the remote:",
         "Try fetching from the remote, then make the bookmark point to "
         "where you want it to be, and push again."),
        (stats.remote_rejected,
         "The remote rejected the following updates:",
         "Try checking if you have permission to push to all the bookmarks."),
    ):
        if not refs:
            continue
        print(f"Warning: {heading}", file=sys.stderr)
        for name, reason in refs:
            suffix = f" (reason: {reason})" if reason else ""
            print(f"  {_ref_symbol(name)}{suffix}", file=sys.stderr)
        print(f"Hint: {hint}", file=sys.stderr)


def _ref_symbol(name: str) -> str:
    """A git ref as jj names it: `refs/heads/main` is `main`."""
    for prefix in ("refs/heads/", "refs/tags/"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def _push_description(args: argparse.Namespace,
                      updates: Sequence[tuple[str, object, object]],
                      remote: str) -> str:
    """The operation description jj gives a push."""
    remotes = f"git remote {remote}"
    if getattr(args, "all_flag", False):
        return f"push all bookmarks/tags to {remotes}"
    if getattr(args, "tracked", False):
        return f"push all tracked bookmarks/tags to {remotes}"
    if getattr(args, "deleted", False):
        return f"push all deleted bookmarks/tags to {remotes}"
    return f"push {_updates_term(updates)} to {remotes}"


def _updates_term(updates: Sequence[tuple[str, object, object]]) -> str:
    """jj's `make_updates_term`: `bookmark main`, or `bookmarks a, b`."""
    names = list(dict.fromkeys(name for name, _, _ in updates))
    if len(names) == 1:
        return f"bookmark {names[0]}"
    return "bookmarks " + ", ".join(names)


def _remote(args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings) -> str:
    """`--remote`, else `git.push`, else the only remote, else origin."""
    named = getattr(args, "remote", None)
    if named:
        return named
    configured = settings.get_string("git.push")
    if configured:
        return configured
    remotes = [name for name in _remote_names(repo) if name != _GIT_REMOTE]
    if len(remotes) == 1:
        return remotes[0]
    return _DEFAULT_REMOTE


def _remote_names(repo: pyjj.raw.ReadonlyRepo) -> list[str]:
    """Every remote the repository knows."""
    try:
        return repo.git_remotes()
    except Exception:
        return []


def _update_term(before: pyjj.raw.CommitId | None, after: pyjj.raw.CommitId | None) -> str:
    if before is None:
        return "Add"
    if after is None:
        return "Delete"
    return "Move forward"


def _updates(args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, remote: str):
    """What to push, as `[(name, before, after)]`, and the bookmarks
    `--change` and `--named` have to create first.

    `before` is the commit the remote is expected to hold and `after`
    the one to put there, both as `CommitId` or `None`. This is jj's
    selection, which differs per flag in two ways: which names it looks
    at, and whether creating or deleting a remote ref is allowed.
    """
    local: dict[str, pyjj.raw.Bookmark | _Created] = {b.name: b for b in repo.bookmarks()}
    remotes = {b.name: b for b in repo.remote_bookmarks() if b.remote == remote}
    names = sorted(set(local) | set(remotes))
    deleted = getattr(args, "deleted", False)
    validator = _Validator(args, repo, settings, remote)
    created: dict[str, pyjj.raw.CommitId] = {}
    updates: list[tuple[str, pyjj.raw.CommitId | None, pyjj.raw.CommitId | None]] = []
    seen: set[str] = set()

    def take(name: str, allow_new: bool, allow_delete: bool, strict: bool) -> None:
        """Classify one name, and keep it if there is anything to push.

        `strict` is whether the reader named this bookmark. jj refuses
        the whole command when a bookmark it was told to push cannot be,
        and warns and skips when it picked the bookmark itself.
        """
        if name in seen:
            return
        seen.add(name)
        try:
            update = _classify(name, remote, local.get(name),
                               remotes.get(name), allow_new, allow_delete)
            if update is not None:
                refusal = validator.refusal(update[2])
                if refusal is not None:
                    raise _Refused(refusal)
        except _Refused as refusal:
            if strict:
                raise CommandError(str(refusal)) from None
            print(f"Warning: {refusal}", file=sys.stderr)
            return
        if update is not None:
            updates.append(update)

    if getattr(args, "all_flag", False):
        for name in names:
            take(name, True, deleted, strict=False)
    elif getattr(args, "tracked", False):
        for name in names:
            if name in remotes and remotes[name].tracked:
                take(name, False, deleted, strict=False)
    elif deleted:
        for name in names:
            if name not in local:
                take(name, False, True, strict=False)
    else:
        created = _create_bookmarks(args, repo, settings, local, remotes)
        for name, target in created.items():
            local[name] = _Created(name, target)
            take(name, True, False, strict=True)
        patterns = list(getattr(args, "bookmarks", None) or [])
        for name in names:
            if not any(_matches(name, pattern) for pattern in patterns):
                continue
            # A name with no local bookmark and an untracked remote one
            # is not a deleted bookmark, so it is not pushed at all.
            if name not in local and not (name in remotes
                                          and remotes[name].tracked):
                continue
            take(name, not _has_tracked_remote(repo, name), True, strict=True)
        for name in _by_revisions(args, repo, settings, remote, local):
            take(name, False, False, strict=False)

    return updates, created


class _Created:
    """A local bookmark `--change` or `--named` is about to create. It
    does not exist in the repository yet, so classification reads it
    from here rather than from the view."""

    has_conflict: bool = False
    removed_ids: Sequence[pyjj.raw.CommitId] = ()

    def __init__(self, name: str, target: pyjj.raw.CommitId):
        self.name = name
        self.target_ids = [target]


def _by_revisions(args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, remote: str, local: dict[str, pyjj.raw.Bookmark | _Created]) -> list[str]:
    """The bookmarks jj adds from `-r`, or from its default revset.

    The default is `remote_bookmarks(remote=<remote>)..@`, narrowed to
    the commits a bookmark or a tag points at: the work this workspace
    has built on top of what the remote already holds.
    """
    revisions = list(getattr(args, "revisions", None) or [])
    explicit = (revisions or getattr(args, "bookmarks", None)
                or getattr(args, "changes", None)
                or getattr(args, "named", None))
    if revisions:
        expressions = [f"({expr}) & (bookmarks() | tags())"
                       for expr in revisions]
    elif explicit:
        # `-b`, `--change` or `--named` named the bookmarks outright, so
        # the default revset does not run at all.
        return []
    else:
        expressions = [f'remote_bookmarks(remote=exact:"{remote}")..@'
                       " & (bookmarks() | tags())"]
    targets = set()
    for expression in expressions:
        for commit in repo.revset(settings, expression):
            targets.add(commit.id.hex())
    return [name for name, bookmark in sorted(local.items())
            if any(i.hex() in targets for i in bookmark.target_ids)]


def _create_bookmarks(args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, local: dict[str, pyjj.raw.Bookmark | _Created], remotes: dict[str, pyjj.raw.RemoteBookmark]):
    """The bookmarks `--change` and `--named` create, name to target.

    Neither moves a bookmark that already exists: jj refuses rather
    than guessing which of the two the reader meant.
    """
    created: dict[str, pyjj.raw.CommitId] = {}
    for expression in getattr(args, "changes", None) or []:
        for commit in repo.revset(settings, expression):
            name = (_CHANGE_PREFIX
                    + commit.change_id.reverse_hex()[:_CHANGE_ID_LENGTH])
            _ensure_new(name, commit.id, local, remotes, reuse=True)
            created[name] = commit.id
    for spec in getattr(args, "named", None) or []:
        name, target = _parse_named(spec, repo, settings)
        _ensure_new(name, target, local, remotes, reuse=False)
        created[name] = target
    return created


def _ensure_new(
    name: str,
    target: pyjj.raw.CommitId,
    local: dict[str, pyjj.raw.Bookmark | _Created],
    remotes: dict[str, pyjj.raw.RemoteBookmark],
    reuse: bool,
) -> None:
    """`reuse` is whether an existing bookmark already at `target` is
    allowed. `--change` names a revision, so a bookmark that already
    says the same thing is what it asked for; `--named` names the
    bookmark itself, so any existing one is a collision."""
    existing = local.get(name)
    if existing is not None:
        if reuse and [i.hex() for i in existing.target_ids] == [target.hex()]:
            return
        raise CommandError(f"Bookmark already exists: {name}")
    if name in remotes and remotes[name].tracked:
        raise CommandError(
            f"Tracked remote bookmarks exist for deleted bookmark: {name}")


def _parse_named(spec: str, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings):
    """`--named NAME=REVISION`, split at the first `=`."""
    name, sep, revision = spec.partition("=")
    if not sep or not name or not revision:
        raise CommandError(
            f"Argument '{spec}' must have the form NAME=REVISION, with both "
            "NAME and REVISION non-empty")
    commits = repo.revset(settings, revision)
    if len(commits) != 1:
        raise CommandError(
            f"Revset '{revision}' resolved to {len(commits)} revisions")
    return name, commits[0].id


def _matches(name: str, pattern: str) -> bool:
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


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _has_tracked_remote(repo: pyjj.raw.ReadonlyRepo, name: str) -> bool:
    """Whether a real remote tracks this bookmark. jj uses it to decide
    that a `-b` the reader typed may create a remote ref.

    The local Git-tracking remote does not count. Every exported
    bookmark has a `name@git`, so counting it would mean jj never
    created a remote bookmark from `-b`.
    """
    return any(b.name == name and b.tracked and b.remote != _GIT_REMOTE
               for b in repo.remote_bookmarks())


def _classify(
    name: str,
    remote: str,
    local: pyjj.raw.Bookmark | _Created | None,
    remote_ref: pyjj.raw.RemoteBookmark | None,
    allow_new: bool,
    allow_delete: bool,
):
    """jj's `classify_ref_push_action`, plus the two refusals around it.

    Returns `(name, before, after)`, or `None` when the remote already
    holds what the local bookmark holds.
    """
    tracked = remote_ref is not None and remote_ref.tracked
    local_target = _target(local)
    remote_target = _target(remote_ref) if tracked else ((), ())
    if local_target == remote_target:
        return None
    if local is not None and local.has_conflict:
        raise _Refused(f"Bookmark {name} is conflicted")
    if tracked and remote_ref is not None and remote_ref.has_conflict:
        raise _Refused(f"Bookmark {name}@{remote} is conflicted")
    if remote_ref is not None and not tracked:
        raise _Refused(f"Non-tracking remote bookmark {name}@{remote} exists")
    # A tracked remote bookmark can be absent: `bookmark track NAME
    # --remote R` before R has NAME. Tracking it already said "create
    # it", so jj pushes it without --allow-new.
    before = remote_ref.target_ids[0] if tracked and remote_ref is not None \
        and remote_ref.target_ids else None
    after = local.target_ids[0] if local is not None else None
    if before is None and not allow_new and not tracked:
        raise _Refused(f"Refusing to create new remote bookmark {name}@{remote}")
    if after is None and not allow_delete:
        raise _Refused(f"Refusing to push deleted bookmark {name}")
    return (name, before, after)


def _target(ref: pyjj.raw.Bookmark | pyjj.raw.RemoteBookmark | _Created | None):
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

    def __init__(self, args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, remote: str):
        self.repo = repo
        self.settings = settings
        self.allow_empty = getattr(args, "allow_empty", False)
        self.allow_conflicts = getattr(args, "allow_conflicts", False)
        self.private = ("" if getattr(args, "allow_private", False)
                        else settings.get_string("git.private-commits") or "")
        self.known = [i.hex() for b in [*repo.remote_bookmarks(), *repo.remote_tags()]
                      if b.remote == remote for i in b.target_ids]

    def refusal(self, after: pyjj.raw.CommitId | None):
        """Why this update cannot be pushed, or `None`."""
        if after is None:
            return None
        reached = " | ".join(self.known + ["root()"])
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
                    or not commit.committer.name
                    or not commit.committer.email):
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
