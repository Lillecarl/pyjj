"""bookmark subcommand: bookmark."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _commit_summary,
    _finish,
    _formatter,
    _is_empty,
    _match_names,
    _name_matches,
    _print_ref,
    _ref_list_items,
    _resolve_all,
    _resolve_one,
    _resolve_template,
    _summary_bookmarks,
    _sort_ref_items,
    read_repo,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def bookmark(args: argparse.Namespace) -> int:
    """`jj bookmark` dispatch — create/set/delete/forget/list/move/rename."""
    cmd = getattr(args, "bookmark_command", None)
    # list is read-only, no snapshot needed beyond _load
    if cmd == "list":
        try:
            with read_repo(args) as (_settings, ws, repo):
                template = _resolve_template(_settings, ws, args, "bookmark_list")
                items = _ref_list_items(repo, _settings, args, "bookmark")
                _sort_ref_items(repo, _settings, items, args, "bookmark")
                with _formatter(_settings) as fmt:
                    for ref, tracked in items:
                        _print_ref(repo, _settings, ref, template, tracked,
                                   fmt=fmt)
                return 0
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
    if cmd == "create":
        try:
            with write_tx(args) as (settings, ws, repo, tx):
                target = _resolve_one(repo, settings, args.revision)
                for name in args.names:
                    if repo.get_bookmark(name) is not None:
                        raise CommandError(
                            f"Bookmark already exists: {name} "
                            "(use `bookmark set` to move it)"
                        )
                    tx.set_bookmark(name, target.id)
                _warn_empty_target(repo, target)
                print(f"Created {len(args.names)} bookmarks pointing to "
                      f"{_summary_in(tx, repo, settings, target)}", file=sys.stderr)
                _finish(tx, f"create bookmark {', '.join(args.names)} "
                            f"pointing to commit {target.id.hex()}",
                        settings, ws, repo)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
    if cmd == "set":
        try:
            with write_tx(args) as (settings, ws, repo, tx):
                target = _resolve_one(repo, settings, args.revision)
                names = list(getattr(args, "names", None) or [])
                backwards = []
                for name in names:
                    existing = repo.get_bookmark(name)
                    targets: list[pyjj.raw.CommitId] = list(existing.target_ids) if existing else []
                    if not _is_fast_forward(repo, settings, targets, target.id):
                        backwards.append(name)
                _warn_backwards(backwards)
                _warn_empty_target(repo, target)
                tracked = {r.name for r in repo.remote_bookmarks()
                           if r.tracked and r.remote != "git"}
                created = moved = 0
                for name in dict.fromkeys(names):
                    existing = repo.get_bookmark(name)
                    if existing is None and name not in tracked:
                        created += 1
                    elif existing is None or list(existing.target_ids) != [target.id]:
                        moved += 1
                for name in names:
                    tx.set_bookmark(name, target.id)
                summary = _summary_in(tx, repo, settings, target)
                if created:
                    print(f"Created {created} bookmarks pointing to {summary}",
                          file=sys.stderr)
                if moved:
                    print(f"Moved {moved} bookmarks to {summary}", file=sys.stderr)
                _finish(tx, f"point bookmark {', '.join(names)} to commit "
                            f"{target.id.hex()}", settings, ws, repo)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
    if cmd in ("delete", "forget"):
        try:
            with write_tx(args) as (settings, ws, repo, tx):
                if cmd == "forget":
                    include_remotes = bool(getattr(args, "include_remotes", False))
                    remotes_by_name: dict[str, list[str]] = {}
                    for remote_bm in repo.remote_bookmarks():
                        remotes_by_name.setdefault(remote_bm.name, []).append(
                            remote_bm.remote)
                    forgotten_local = 0
                    forgotten_remote = 0
                    # jj forgets a name with only remote refs too.
                    local = {b.name for b in repo.bookmarks()}
                    matched, unmatched = _match_names(
                        args.names, local | set(remotes_by_name))
                    if unmatched:
                        print("Warning: No matching bookmarks for names: "
                              + ", ".join(unmatched), file=sys.stderr)
                    for name in matched:
                        if name in local:
                            tx.delete_bookmark(name)
                            forgotten_local += 1
                        for remote in remotes_by_name.get(name, []):
                            if include_remotes:
                                tx.remove_remote_bookmark(remote, name)
                                forgotten_remote += 1
                            elif remote != "git":
                                # Plain forget untracks instead of removing;
                                # the git-tracking remote cannot be untracked.
                                tx.git_untrack_remote_bookmark(remote, name)
                    if not matched:
                        print("No bookmarks to forget.", file=sys.stderr)
                        return 0
                    _finish(tx, f"forget bookmark {', '.join(matched)}",
                            settings, ws, repo)
                    if forgotten_local:
                        print(f"Forgot {forgotten_local} local bookmarks.",
                              file=sys.stderr)
                    if forgotten_remote:
                        print(f"Forgot {forgotten_remote} remote bookmarks.",
                              file=sys.stderr)
                    return 0
                matched, unmatched = _match_names(
                    args.names, (b.name for b in repo.bookmarks()))
                if unmatched:
                    print("Warning: No matching bookmarks for names: "
                          + ", ".join(unmatched), file=sys.stderr)
                if not matched:
                    print("No bookmarks to delete.", file=sys.stderr)
                    return 0
                for name in matched:
                    tx.delete_bookmark(name)
                print(f"Deleted {len(matched)} bookmarks.", file=sys.stderr)
                # jj names every bookmark it matched, and says which of the
                # two commands ran -- `delete` and `forget` differ.
                _finish(tx, f"{cmd} bookmark {', '.join(matched)}",
                        settings, ws, repo)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
    if cmd == "rename":
        try:
            with write_tx(args) as (settings, ws, repo, tx):
                notices = pyjj.bookmark_moves.rename(
                    tx, args.old, args.new, remotes=repo.remote_bookmarks(),
                    overwrite=getattr(args, "overwrite_existing", False))
                if args.old == args.new:
                    return 0
                _finish(tx, pyjj.bookmark_moves.rename_description(args.old, args.new),
                        settings, ws, repo)
            for notice in notices:
                print(f"Warning: {notice.warning}", file=sys.stderr)
                if notice.hint:
                    print(f"Hint: {notice.hint}", file=sys.stderr)
        except (pyjj.JjError, pyjj.PyjjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
    if cmd == "move":
        try:
            with write_tx(args) as (settings, ws, repo, tx):
                names = list(getattr(args, "names", None) or [])
                froms = list(getattr(args, "from_", None) or [])
                if not names and not froms:
                    print("Error: bookmark move requires bookmark names or --from",
                          file=sys.stderr)
                    return 2
                target = _resolve_one(repo, settings, args.to)
                source_ids = set()
                if froms:
                    source_ids = {c.id.hex()
                                  for c in _resolve_all(repo, settings, froms)}
                bookmarks = repo.bookmarks()
                if names:
                    # A name is a pattern, so one argument can move a set.
                    matched, unmatched = _match_names(names, (b.name for b in bookmarks))
                    if unmatched:
                        print("Warning: No matching bookmarks for names: "
                              + ", ".join(unmatched), file=sys.stderr)
                    bookmarks = [b for b in bookmarks if b.name in set(matched)]
                to_move = []
                for bookmark in bookmarks:
                    if froms and not any(i.hex() in source_ids
                                         for i in bookmark.target_ids):
                        continue
                    if [i.hex() for i in bookmark.target_ids] == [target.id.hex()]:
                        # Already there. Not an error, and not a move either.
                        continue
                    to_move.append(bookmark)
                if not to_move:
                    print("No bookmarks to update.", file=sys.stderr)
                    return 0
                _warn_backwards([b.name for b in to_move
                                 if not _is_fast_forward(repo, settings,
                                                         b.target_ids, target.id)])
                _warn_empty_target(repo, target)
                for bookmark in to_move:
                    tx.set_bookmark(bookmark.name, target.id)
                print(f"Moved {len(to_move)} bookmarks to "
                      f"{_summary_in(tx, repo, settings, target)}", file=sys.stderr)
                if len(to_move) > 1 and not names:
                    print("Hint: Specify bookmark by name to update just one of "
                          "the bookmarks.", file=sys.stderr)
                _finish(tx, "point bookmark "
                            f"{', '.join(b.name for b in to_move)} to commit "
                            f"{target.id.hex()}", settings, ws, repo)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
    print("usage: pyjj bookmark {create,set,delete,forget,list,move,rename}", file=sys.stderr)
    return 2


def _summary_in(tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo,
                settings: pyjj.raw.UserSettings, target: pyjj.raw.Commit) -> str:
    """`target`'s summary with the bookmarks the transaction gave it, as
    jj's `write_commit_summary` prints it mid-command."""
    names = _summary_bookmarks(repo, tx.bookmarks()).get(target.id.hex(), [])
    return _commit_summary(repo, settings, target, names)


def _warn_empty_target(repo: pyjj.raw.ReadonlyRepo, target: pyjj.raw.Commit) -> None:
    """jj warns when a bookmark lands on an empty commit with no
    description: usually `@`, where `@-` was meant."""
    if _is_empty(repo, target) and not target.description:
        print("Warning: Target revision is empty.", file=sys.stderr)


def _warn_backwards(names: Sequence[str]) -> None:
    """jj 0.48 moves a bookmark backwards or sideways with this warning;
    `--allow-backwards` is a hidden no-op."""
    if names:
        print("Warning: Moving bookmarks backwards or sideways: "
              f"{', '.join(names)}", file=sys.stderr)


def _is_fast_forward(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
    old_ids: Sequence[pyjj.raw.CommitId], new_id: pyjj.raw.CommitId,
) -> bool:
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
