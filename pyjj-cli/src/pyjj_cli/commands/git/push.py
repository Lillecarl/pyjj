"""git subcommand: git_push.

What to push, what to sign first and jj's refusals live in `pyjj.push`,
shared with `pyjj.Repo.push`; this module is the command's argument
handling, reporting and prompts.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import mirror as _mirror
from pyjj import push as _push

from ... import report
from ..common import (
    CommandError,
    Status,
    _commit_summary,
    _finish,
    _hook_args,
    _ignore_immutable,
    _run_hooks,
    _start_transaction,
    prompt_yes_no,
    refuse_no_integrate,
    report_git_message,
    single_revision_error,
    write_tx,
)
from .mirror import mirror

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

#: Config: run the repository's git `pre-push` hook (pyjj-only).
_GIT_PUSH_HOOKS = "pyjj.git-push-hooks"

_LEADS = {_push.Level.WARNING: "Warning: ", _push.Level.HINT: "Hint: ", _push.Level.STATUS: ""}


def _request(args: argparse.Namespace) -> _push.Request:
    return _push.Request(
        bookmarks=tuple(args.bookmarks or ()),
        tags=tuple(args.tags or ()),
        revisions=tuple(args.revisions or ()),
        changes=tuple(args.changes or ()),
        named=tuple(args.named or ()),
        all=args.all_flag,
        tracked=args.tracked,
        deleted=args.deleted,
        allow_empty=args.allow_empty,
        allow_conflicts=args.allow_conflicts,
        allow_private=args.allow_private,
    )


def _teller(status: Status) -> Callable[[_push.Notice], None]:
    def tell(notice: _push.Notice) -> None:
        status.line(_LEADS[notice.level] + notice.text)
        if notice.commit is not None:
            status.commit("  ", notice.commit)
    return tell


def _refused(e: _push.PushRefused, repo: pyjj.raw.ReadonlyRepo,
             settings: pyjj.raw.UserSettings) -> CommandError:
    hints = list(e.hints)
    if e.commit is not None:
        hints.insert(0, f"Rejected commit: {_commit_summary(repo, settings, e.commit)}")
    return CommandError(e.message, hints=hints, exit_code=2 if e.is_usage else 1)


def git_push(args: argparse.Namespace) -> int:
    """`jj git push` -- push bookmarks and tags to Git remotes."""
    refuse_no_integrate("; use --dry-run")
    with write_tx(args) as (settings, ws, repo, tx):
        request = _request(args)
        tell = _teller(Status(repo, settings))
        try:
            remotes = _push.remotes_to_push(repo, settings, args.remotes, tell)
            # A mirror set up wrong is refused before anything is sent.
            mirrors = {remote: _mirror.urls(repo, settings, remote) for remote in remotes}
            planned = _push.plan(repo, settings, remotes, request, tell)
        except _push.PushRefused as e:
            raise _refused(e, repo, settings) from None
        except pyjj.RevisionError as e:
            raise single_revision_error(e, repo, settings) from None
        if not args.dry_run:
            signed = _sign(tx, settings, ws, repo, planned)
            if signed is not None:
                planned, repo = signed
                # The signatures are their own operation, so a push that
                # fails does not throw them away.
                tx = _start_transaction(repo, settings)

        status = Status(repo, settings)
        for push in planned.pushes:
            status.line(f"Changes to push to {pyjj.ref_names.symbol(push.remote)}:")
            for update in push.updates:
                status.line(f"  {update.kind}: {pyjj.ref_names.symbol(update.name)} "
                            f"[{_push.describe_update(repo, settings, update)}]")
        # Before `--dry-run` returns, so a dry run reports a refusal.
        _pre_push(settings, ws, repo, planned, dry_run=args.dry_run)
        if (found := report.current()) is not None:
            rows = found.rows("updates")
            for push in planned.pushes:
                for update in _hook_updates(push):
                    rows.add({
                        "remote": push.remote, "name": update.name, "kind": update.kind,
                        "before": update.old,
                        "after": update.new})
        if args.dry_run:
            for remote, targets in mirrors.items():
                for url in targets:
                    status.line(f"Would then mirror {pyjj.ref_names.symbol(remote)} to "
                                f"{_mirror.redact(url)}")
            status.line("Dry-run requested, not pushing.")
            return 0
        if _needs_confirm(settings, planned.count) and not prompt_yes_no("Continue?", False):
            status.line("Aborting; nothing was changed.")
            return 0

        for name, target in planned.created.items():
            tx.set_bookmark(name, target)
        sent = {}
        for push in planned.pushes:
            sent[push.remote] = _push.send(tx, settings, push, args.push_options or (),
                                           report_git_message)
            _print_push_stats(sent[push.remote])
        all_ok = not any(stats.rejected or stats.remote_rejected for stats in sent.values())
        if all_ok or any(stats.pushed for stats in sent.values()):
            _finish(tx, _push.description(request, planned.pushes), settings, ws, repo,
                    refusable=False)
        _post_push(settings, ws, repo, planned, sent)
        if not all_ok:
            raise CommandError("Failed to push some bookmarks")
        # The remote has the push whatever a mirror does, so a mirror
        # that fails is a warning, and the next push catches up.
        mirror(settings, ws, repo, remotes,
               known={update.before.hex() for push in planned.pushes for update in push.updates
                      if update.before is not None})
        return 0


def _sign(tx: pyjj.raw.Transaction, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
          repo: pyjj.raw.ReadonlyRepo, planned: _push.Plan,
          ) -> tuple[_push.Plan, pyjj.raw.ReadonlyRepo] | None:
    """jj's `sign_commits_before_push`, as its own operation: the plan
    with the signed commits, and the repository that has them. `None`
    when nothing needs a signature."""
    wanted = _push.to_sign(repo, settings, planned,
                           "root()" if _ignore_immutable() else "immutable()")
    if wanted.immutable:
        count = len(wanted.immutable)
        print(f"Warning: Skipped signing {'10+' if count > 10 else count} immutable commits:",
              file=sys.stderr)
        Status(repo, settings).commits(wanted.immutable)
    if not wanted.commits:
        return None
    rewritten = pyjj.signing.rewrite(tx, wanted.commits, "force")

    def report(_rebased: int) -> None:
        status = Status(tx, settings)
        status.line(f"Updated signatures of {len(rewritten.targets)} commits.")
        status.rebased(len(rewritten.reparented))

    signed = _finish(tx, "sign commits before push", settings, ws, repo, report=report)
    return None if signed is None else (_push.after_signing(planned, rewritten), signed)


def _hook_updates(push: _push.RemotePush) -> list[pyjj.PushUpdate]:
    return [pyjj.PushUpdate.from_raw(update) for update in push.updates]


def _pre_push(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
              repo: pyjj.raw.ReadonlyRepo, planned: _push.Plan, *, dry_run: bool) -> None:
    if settings.get_bool(_GIT_PUSH_HOOKS):
        for push in planned.pushes:
            try:
                _push.run_git_pre_push(ws, repo, push)
            except _push.PushRefused as e:
                raise _refused(e, repo, settings) from None
    if pyjj.extensions.has_hooks(pyjj.HookPoint.PRE_PUSH, settings):
        for push in planned.pushes:
            _run_hooks(pyjj.HookPoint.PRE_PUSH, pyjj.PushContext(
                settings, ws, _hook_args(), repo=repo, remote=push.remote,
                updates=_hook_updates(push), dry_run=dry_run))


def _post_push(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
               repo: pyjj.raw.ReadonlyRepo, planned: _push.Plan,
               sent: Mapping[str, pyjj.raw.GitPushStats]) -> None:
    if not pyjj.extensions.has_hooks(pyjj.HookPoint.POST_PUSH, settings):
        return
    for push in planned.pushes:
        stats = sent[push.remote]
        _run_hooks(pyjj.HookPoint.POST_PUSH, pyjj.PushContext(
            settings, ws, _hook_args(), repo=repo, remote=push.remote,
            updates=_hook_updates(push), pushed=list(stats.pushed),
            rejected=[name for name, _ in [*stats.rejected, *stats.remote_rejected]]),
            written=True)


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
            print(f"  {name}{suffix}", file=sys.stderr)
        print(f"Hint: {hint}", file=sys.stderr)
