"""pyjj-cli rewrite command: split."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

from ..common import (
    _changed_files,
    _check_rewritable,
    _cli_fileset,
    _finish,
    _parent_commits,
    _prepare_insertion,
    _resolve_one,
    _rev,
    _run_bulk_editor,
    _run_diff_tool,
    _selection_is_empty,
    _split_changed,
    _warn_unmatched_paths,
    command,
    complete_newline,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable

    import pyjj

@command
def split(args: argparse.Namespace) -> int:
    try:
        with write_tx(args) as (settings, ws, repo, tx):
            parallel = getattr(args, "parallel", False)
            ontos = ((getattr(args, "ontos", None) or [])
                     + (getattr(args, "destinations", None) or []))
            afters = getattr(args, "insert_afters", None) or []
            befores = getattr(args, "insert_befores", None) or []
            # A placement flag sends the selected half somewhere else, so it
            # cannot also make the two halves siblings. Worded like clap,
            # which reports these conflicts (lowercase `error:`, usage,
            # `--help` trailer).
            moving = bool(ontos or afters or befores)
            if moving and parallel:
                placed = ("--onto <REVSETS>" if ontos
                          else "--insert-after <REVSETS>" if afters
                          else "--insert-before <REVSETS>")
                print(f"error: the argument '--parallel' cannot be used with "
                      f"'{placed}'", file=sys.stderr)
                print("\nUsage: jj split --parallel <FILESETS>...",
                      file=sys.stderr)
                print("\nFor more information, try '--help'.",
                      file=sys.stderr)
                return 2
            if ontos and (afters or befores):
                other = ("--insert-after <REVSETS>" if afters
                         else "--insert-before <REVSETS>")
                print(f"error: the argument '--onto <REVSETS>' cannot be used "
                      f"with '{other}'", file=sys.stderr)
                print("\nUsage: jj split --onto <REVSETS> <FILESETS>...",
                      file=sys.stderr)
                print("\nFor more information, try '--help'.",
                      file=sys.stderr)
                return 2

            target = _resolve_one(repo, settings, _rev(args, "revision"))

            _check_rewritable(tx, settings, [target])
            new_parent_ids: list[pyjj.raw.CommitId] = []
            new_child_ids: list[pyjj.raw.CommitId] = []
            if moving:
                # The commits that followed the insertion point get
                # rebased, so they have to be rewritable. Both guards
                # live in `_prepare_insertion`, which raises into the
                # `CommandError` tail below -- same text, same exit 1.
                new_parent_ids, new_child_ids = _prepare_insertion(
                    tx, repo, settings, ontos, afters, befores)
            paths = _cli_fileset(settings, ws, args.paths_pos)
            if paths:
                # The parents count too: a path the target deletes is in
                # them and not in the target.
                _warn_unmatched_paths(
                    ws, paths, [*_parent_commits(repo, target), target])
                first_builder = tx.split_selected(target, paths)
            else:
                # The diff-editor path: select changes by editing the right
                # directory. Upstream order applies the diff selection first,
                # then the description.
                parent = repo.get_commit(target.parent_ids[0])
                before, after = _split_changed(
                    _changed_files(repo, settings, parent, target))
                if not before and not after:
                    # jj runs no editor on an empty diff, and splits an
                    # empty commit into two empty commits.
                    print("Warning: Empty diff - won't run diff editor.",
                          file=sys.stderr)
                    selections: dict[str, bytes | None] = {}
                elif not args.tool:
                    print("Error: no diff editor specified; pass --tool",
                          file=sys.stderr)
                    return 2
                else:
                    selections = _run_diff_tool(settings, args.tool, before, after)
                if not before and not after:
                    # An empty diff is a full selection too; jj checks
                    # that first.
                    print("Warning: All changes have been selected, so the "
                          "original revision will become empty.", file=sys.stderr)
                elif _selection_is_empty(selections, before):
                    print("Warning: No changes have been selected, so the new "
                          "revision will be empty.", file=sys.stderr)
                first_builder = tx.split_selected_edited(target, selections)

            forced_editor = getattr(args, "editor", False)
            if args.message is None or forced_editor:
                # Since jj 0.46 both halves share one editor session: two
                # `JJ: describe` sections in one buffer, not one session per
                # half. The seeds are what each half would keep untouched --
                # `-m` (completed) for the selected changes, the revision's
                # own description for the remainder.
                first_seed = (complete_newline(args.message)
                              if args.message is not None
                              else target.description)
                edited = _run_bulk_editor(settings, [
                    ("1", "Enter a description for the selected changes.",
                     first_seed),
                    ("2", "Enter a description for the remaining changes.",
                     target.description),
                ])
                first_description = edited["1"]
                second_description = edited["2"]
            else:
                first_description = complete_newline(args.message)
                second_description = target.description

            if moving:
                # The half that stays where `target` was keeps its change id,
                # and the half that moves takes a fresh one. Clearing the
                # rewrite source leaves the remainder as the only commit that
                # claims to rewrite `target`, so descendants and bookmarks
                # follow it rather than the commit that left.
                first_builder = (first_builder
                                 .clear_rewrite_source()
                                 .generate_new_change_id())
            first = first_builder.set_description(first_description).write(repo)
            if not first.diff(target):
                print("Warning: All changes have been selected, so the original "
                      "revision will become empty.", file=sys.stderr)
            elif first.is_empty(repo):
                print("Warning: No changes have been selected, so the new "
                      "revision will be empty.", file=sys.stderr)
            if parallel:
                second = (tx.split_remainder_parallel(target, first)
                          .set_description(second_description).write(repo))
                # Whatever followed the split now sits on both halves, first
                # one first -- a merge's parent order is part of its id.
                children = repo.revset(settings, f"children({target.id.hex()})")
                if children:
                    tx.move_commits(target_commit_ids=[c.id for c in children],
                                    target_root_ids=[],
                                    new_parent_ids=[first.id, second.id],
                                    new_child_ids=[])
            else:
                second = (tx.split_remainder(target, first,
                                             new_change_id=not moving)
                          .set_description(second_description).write(repo))
            if target.id.hex() == repo.view().get(ws.workspace_name):
                tx.set_wc_commit(ws.workspace_name, second.id)
            legacy = settings.get_bool("split.legacy-bookmark-behavior")
            if not moving and legacy is False:
                # Descendants still go onto the remainder, but jj leaves the
                # target's bookmarks on the selected half. Pointing them
                # there first keeps the rebase from moving them.
                for bookmark in repo.bookmarks():
                    if [t.hex() for t in bookmark.target_ids] == [target.id.hex()]:
                        tx.set_bookmark(bookmark.name, first.id)
            if moving:
                # jj settles the descendants onto the remainder first, then
                # moves the selected half away -- which pulls the remainder
                # back down onto the parents `target` used to have. Doing it
                # in the other order would move a commit whose descendants
                # still hang off the old one.
                #
                # A placement revision that is itself a descendant of `target`
                # has a new commit id by then, so it is tracked by change id,
                # which a rebase preserves.
                parent_changes = _change_ids(repo, new_parent_ids)
                child_changes = _change_ids(repo, new_child_ids)
                tx.rebase_descendants(delete_abandoned_bookmarks=False)
                tx.move_commits(
                    target_commit_ids=[first.id], target_root_ids=[],
                    new_parent_ids=_by_change_ids(tx, settings, parent_changes),
                    new_child_ids=_by_change_ids(tx, settings, child_changes))
            _finish(tx, f"split commit {target.id.hex()}", settings, ws, repo, trial=args)
    except subprocess.CalledProcessError as e:
        print(f"Error: diff editor exited with status {e.returncode}",
              file=sys.stderr)
        return 1
    return 0


def _change_ids(repo: pyjj.raw.ReadonlyRepo, commit_ids: Iterable[pyjj.raw.CommitId]):
    """The change id behind each commit id, in order."""
    return [repo.get_commit(commit_id).change_id.reverse_hex()
            for commit_id in commit_ids]


def _by_change_ids(tx: pyjj.raw.Transaction, settings: pyjj.raw.UserSettings, change_hexes: Iterable[str]):
    """Back to commit ids, after a rebase may have moved them. The query
    runs against the transaction, which is the only place the rebased
    commits exist yet."""
    ids: list[pyjj.raw.CommitId] = []
    for change_hex in change_hexes:
        ids.extend(tx.revset(settings, change_hex))
    return ids
