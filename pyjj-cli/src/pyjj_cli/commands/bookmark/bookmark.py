"""bookmark subcommands: create, set, move, delete, forget, rename, list."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj.ref_names import GIT_REMOTE, symbols

from ..common import (
    CommandError,
    Status,
    _finish,
    _formatter,
    _is_empty,
    _print_ref,
    _ref_list_items,
    _resolve_all,
    _resolve_one,
    _resolve_template,
    _select_refs,
    _sort_ref_items,
    read_repo,
    says,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def bookmark_list(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, repo):
        template = _resolve_template(settings, ws, args, "bookmark_list")
        items = _ref_list_items(repo, settings, args, "bookmark")
        _sort_ref_items(repo, settings, items, args, "bookmark")
        with _formatter(settings) as fmt:
            for ref, tracked in items:
                _print_ref(repo, settings, ref, template, tracked, fmt=fmt)
        return 0


def bookmark_create(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        target = _resolve_one(repo, settings, args.revision)
        for name in args.names:
            pyjj.bookmark_moves.ensure_new(repo, name, exists_hint=(
                "Use `jj bookmark set` to update it."))
        _warn_empty_target(repo, target)
        for name in args.names:
            _warn(pyjj.bookmark_moves.create(tx, settings, name, target.id))
        _finish(tx, f"create bookmark {symbols(args.names)} pointing to commit {target.id.hex()}",
                settings, ws, repo, report=lambda _rebased: Status(tx, settings).commit(
                    f"Created {len(args.names)} bookmarks pointing to ", target))
        return 0


def bookmark_set(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        target = _resolve_one(repo, settings, args.revision)
        created: set[str] = set()
        moved = 0
        backwards = []
        for name in args.names:
            existing = repo.get_bookmark(name)
            old = [] if existing is None else list(existing.target_ids)
            if existing is None and not pyjj.bookmark_moves.is_tracked(repo, name):
                created.add(name)
            elif old != [target.id]:
                moved += 1
            if not _is_fast_forward(repo, settings, old, target.id):
                backwards.append(name)
        _warn_backwards(backwards)
        _warn_empty_target(repo, target)
        for name in args.names:
            if name in created:
                _warn(pyjj.bookmark_moves.create(tx, settings, name, target.id))
            else:
                tx.set_bookmark(name, target.id)

        def report(_rebased: int) -> None:
            status = Status(tx, settings)
            if created:
                status.commit(f"Created {len(created)} bookmarks pointing to ", target)
            if moved:
                status.commit(f"Moved {moved} bookmarks to ", target)

        _finish(tx, _point_description(args.names, target), settings, ws, repo, report=report)
        return 0


def bookmark_move(args: argparse.Namespace) -> int:
    if not args.names and not args.from_:
        raise CommandError("bookmark move requires bookmark names or --from", exit_code=2)
    with write_tx(args) as (settings, ws, repo, tx):
        target = _resolve_one(repo, settings, args.to)
        bookmarks = repo.bookmarks()
        if args.from_:
            sources = {c.id.hex() for c in _resolve_all(repo, settings, args.from_)}
            bookmarks = [b for b in bookmarks if any(i.hex() in sources for i in b.target_ids)]
        if args.names:
            # The names are checked against every bookmark: one that
            # `--from` leaves out still exists.
            matched = _select_refs(args.names, (b.name for b in repo.bookmarks()), "bookmark")
            bookmarks = [b for b in bookmarks if b.name in matched]
        moving = [b for b in bookmarks if list(b.target_ids) != [target.id]]
        if not moving:
            print("No bookmarks to update.", file=sys.stderr)
            return 0
        _warn_backwards([b.name for b in moving if not _is_fast_forward(
            repo, settings, b.target_ids, target.id)])
        _warn_empty_target(repo, target)
        for bookmark in moving:
            tx.set_bookmark(bookmark.name, target.id)

        def report(_rebased: int) -> None:
            Status(tx, settings).commit(f"Moved {len(moving)} bookmarks to ", target)
            if len(moving) > 1 and not args.names:
                print("Hint: Specify bookmark by name to update just one of the bookmarks.",
                      file=sys.stderr)

        _finish(tx, _point_description([b.name for b in moving], target), settings, ws, repo,
                report=report)
        return 0


def bookmark_delete(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        matched = _select_refs(args.names, (b.name for b in repo.bookmarks()), "bookmark")
        if not matched:
            print("No bookmarks to delete.", file=sys.stderr)
            return 0
        for name in matched:
            tx.delete_bookmark(name)
        _finish(tx, f"delete bookmark {symbols(matched)}", settings, ws, repo,
                report=says(f"Deleted {len(matched)} bookmarks."))
        return 0


def bookmark_forget(args: argparse.Namespace) -> int:
    """Drop bookmarks without marking them deleted for the next push.
    Their remote ones stop being tracked, or go too with
    `--include-remotes`."""
    with write_tx(args) as (settings, ws, repo, tx):
        remotes: dict[str, list[str]] = {}
        for ref in repo.remote_bookmarks():
            remotes.setdefault(ref.name, []).append(ref.remote)
        local = {b.name for b in repo.bookmarks()}
        # A name with only remote bookmarks counts too.
        matched = _select_refs(args.names, local | set(remotes), "bookmark")
        if not matched:
            print("No bookmarks to forget.", file=sys.stderr)
            return 0
        forgotten_remote = 0
        for name in matched:
            if name in local:
                tx.delete_bookmark(name)
            for remote in remotes.get(name, ()):
                if args.include_remotes:
                    tx.remove_remote_bookmark(remote, name)
                    forgotten_remote += 1
                elif remote != GIT_REMOTE:
                    # The Git-tracking remote cannot be untracked.
                    tx.git_untrack_remote_bookmark(remote, name)
        counts = ((len(local.intersection(matched)), "local"), (forgotten_remote, "remote"))
        _finish(tx, f"forget bookmark {symbols(matched)}", settings, ws, repo,
                report=says(*(f"Forgot {count} {where} bookmarks."
                              for count, where in counts if count)))
        return 0


def bookmark_rename(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        notices = pyjj.bookmark_moves.rename(
            tx, args.old, args.new, remotes=repo.remote_bookmarks(),
            overwrite=args.overwrite_existing)
        if args.old == args.new:
            return 0
        _finish(tx, pyjj.bookmark_moves.rename_description(args.old, args.new),
                settings, ws, repo)
        _warn(notices)
        return 0


def _point_description(names: Sequence[str], target: pyjj.raw.Commit) -> str:
    return f"point bookmark {symbols(names)} to commit {target.id.hex()}"


def _warn(notices: Sequence[pyjj.bookmark_moves.Notice]) -> None:
    for notice in notices:
        print(f"Warning: {notice.warning}", file=sys.stderr)
        if notice.hint:
            print(f"Hint: {notice.hint}", file=sys.stderr)


def _warn_empty_target(repo: pyjj.raw.ReadonlyRepo, target: pyjj.raw.Commit) -> None:
    """jj warns when a bookmark lands on an empty commit with no
    description: usually `@`, where `@-` was meant."""
    if _is_empty(repo, target) and not target.description:
        print("Warning: Target revision is empty.", file=sys.stderr)


def _warn_backwards(names: Sequence[str]) -> None:
    """jj 0.48 moves a bookmark backwards or sideways with this warning;
    `--allow-backwards` is a hidden no-op."""
    if names:
        print(f"Warning: Moving bookmarks backwards or sideways: {symbols(names)}",
              file=sys.stderr)


def _is_fast_forward(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                     old_ids: Sequence[pyjj.raw.CommitId], new_id: pyjj.raw.CommitId) -> bool:
    """Whether moving a bookmark from `old_ids` to `new_id` only goes
    forward.

    jj allows the move when *any* old target is an ancestor of the new
    one, so resolving a conflicted bookmark onto one of its own sides
    counts as forward. A bookmark that does not exist yet has nowhere to
    go backwards from.
    """
    if not old_ids:
        return True
    union = " | ".join(i.hex() for i in old_ids)
    return bool(repo.revset(settings, f"({union}) & ::{new_id.hex()}"))
