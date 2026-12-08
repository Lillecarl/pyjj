"""git subcommand: git_push.

What to push and jj's refusals live in `pyjj.push`, shared with
`pyjj.Repo.push`; this module is the command's argument handling,
reporting and prompts.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import push as _push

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

#: Config: run the repository's git `pre-push` hook (pyjj-only).
_GIT_PUSH_HOOKS = "pyjj.git-push-hooks"


def _request(args: argparse.Namespace) -> _push.Request:
    return _push.Request(
        bookmarks=tuple(getattr(args, "bookmarks", None) or ()),
        revisions=tuple(getattr(args, "revisions", None) or ()),
        changes=tuple(getattr(args, "changes", None) or ()),
        named=tuple(getattr(args, "named", None) or ()),
        all=getattr(args, "all_flag", False),
        tracked=getattr(args, "tracked", False),
        deleted=getattr(args, "deleted", False),
        allow_empty=getattr(args, "allow_empty", False),
        allow_conflicts=getattr(args, "allow_conflicts", False),
        allow_private=getattr(args, "allow_private", False),
    )


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_push(args: argparse.Namespace) -> int:
    """`jj git push` -- push bookmarks to a Git remote."""
    with write_tx(args) as (settings, ws, repo, tx):
        remote = _push.default_remote(repo, settings, getattr(args, "remote", None))
        request = _request(args)
        try:
            planned = _push.plan(repo, settings, remote, request, _warn)
        except _push.PushRefused as e:
            raise CommandError(str(e)) from None
        updates = planned.updates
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
            print(f"  {_push.update_term(before, after)} bookmark {name}", file=sys.stderr)
        hook_updates = [pyjj.PushUpdate(name, before.hex() if before else None,
                                        after.hex() if after else None)
                        for name, before, after in updates]
        # Both before `--dry-run` returns, so a dry run reports a refusal.
        if settings.get_bool(_GIT_PUSH_HOOKS):
            try:
                _push.run_git_pre_push(ws, repo, remote, updates)
            except _push.PushRefused as e:
                raise CommandError(str(e)) from None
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
        for name, target in planned.created.items():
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
            _finish(tx, _push.description(request, updates, remote),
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
