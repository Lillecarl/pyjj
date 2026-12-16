"""pyjj-cli rewrite command: rebase."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _check_rewritable,
    _finish,
    _resolve_all,
    _resolve_in_arg_order,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable

@command
def rebase(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        # Determine source mode: -r (commit_ids), -s (root_ids), -b (branch roots)
        revisions = getattr(args, "revisions", None)
        sources = getattr(args, "sources", None)
        branches = getattr(args, "branches", None)
        # Count how many source modes were given
        mode_count = sum(1 for m in (revisions, sources, branches) if m)
        if mode_count == 0:
            # jj's default is `-b @`, which moves the roots of @'s branch
            # relative to the destination -- not `-s @`, which would move
            # only @ itself.
            branches = ["@"]
            mode_count = 1
        if mode_count > 1:
            print("Error: specify only one of -r, -s, -b", file=sys.stderr)
            return 2
        target_commit_ids: list[pyjj.raw.CommitId]
        target_root_ids: list[pyjj.raw.CommitId]
        if revisions:
            targets = _resolve_all(repo, settings, revisions)
            target_commit_ids = [c.id for c in targets]
            target_root_ids = []
        elif sources:
            roots = _resolve_all(repo, settings, sources)
            target_root_ids = [c.id for c in roots]
            target_commit_ids = []
        else:  # branches
            # `-b` names any commit in a branch; the commits that actually
            # move are the roots of that branch relative to the
            # destination. Those roots need the destination, so they are
            # computed once it is known, below.
            target_root_ids = []
            target_commit_ids = []

        # Destinations: -d/--destination, -o/--onto, -A/--insert-after, -B/--insert-before
        dests = getattr(args, "destinations", None) or []
        ontos = getattr(args, "ontos", None) or []
        afters = getattr(args, "insert_afters", None) or []
        befores = getattr(args, "insert_befores", None) or []

        # Expand -o as alias for -d
        new_parent_ids: list[pyjj.raw.CommitId] = []
        new_child_ids: list[pyjj.raw.CommitId] = []

        # Collect plain destinations (-d / -o)
        plain_dests = list(dests) + list(ontos)
        if plain_dests:
            if afters or befores:
                print("Error: cannot combine -d/-o with -A/-B", file=sys.stderr)
                return 2
            dest_commits = _resolve_in_arg_order(repo, settings, plain_dests)
            new_parent_ids = [c.id for c in dest_commits]
            new_child_ids = []
        elif afters:
            # -A: insert after -> new parents = after, new children = children(after)
            after_commits = _resolve_in_arg_order(repo, settings, afters)
            new_parent_ids = [c.id for c in after_commits]
            # Find children of after commits via revset
            try:
                children_expr = " | ".join(f"children({a})" for a in afters)
                children = repo.revset(settings, children_expr)
                new_child_ids = [c.id for c in children]
            except pyjj.JjError:
                new_child_ids = []
        elif befores:
            # -B: insert before -> new children = before, new parents = parents(before)
            before_commits = _resolve_in_arg_order(repo, settings, befores)
            new_child_ids = [c.id for c in before_commits]
            parents_set: dict[str, pyjj.raw.Commit] = {}
            for c in before_commits:
                for pid in c.parent_ids:
                    try:
                        p = repo.get_commit(pid)
                        parents_set[pid.hex()] = p
                    except pyjj.JjError:
                        pass
            new_parent_ids = [c.id for c in parents_set.values()]
        else:
            print("Error: no destination specified (use -d, -o, -A or -B)", file=sys.stderr)
            return 2

        if branches:
            target_root_ids = _branch_roots(repo, settings, branches, new_parent_ids)
            if not target_root_ids:
                print("Nothing changed.", file=sys.stderr)
                return 0

        if plain_dests:
            _check_destinations(repo, settings, target_commit_ids,
                                target_root_ids, new_parent_ids)

        # `-r` moves the targets themselves; `-s` and `-b` move roots and
        # everything under them. Only one of the two lists is ever set,
        # and jj checks whichever one it is.
        # `-A`/`-B` also rebase whatever followed the insertion point.
        _check_rewritable(
            tx, settings, target_commit_ids + target_root_ids + new_child_ids)
        stats = tx.move_commits(
            target_commit_ids=target_commit_ids, target_root_ids=target_root_ids,
            new_parent_ids=new_parent_ids, new_child_ids=new_child_ids,
            skip_emptied=getattr(args, "skip_emptied", False),
            # jj abandons a divergent commit the destination already holds
            # with identical contents, unless this asks it not to.
            keep_divergent=getattr(args, "keep_divergent", False),
            simplify_parents=getattr(args, "simplify_parents", False))
        if not getattr(args, "dry_run", False):
            _print_move_commits_stats(stats)
        _finish(tx, "rebase commit", settings, ws, repo, trial=args)
        return 0


def _print_move_commits_stats(stats: pyjj.raw.MoveCommitsStats) -> None:
    """jj's `print_move_commits_stats`, on stderr."""
    for count, text in (
        (stats.num_skipped_rebases, "Skipped rebase of {} commits that were already in place."),
        (stats.num_rebased_targets, "Rebased {} commits to destination."),
        (stats.num_rebased_descendants, "Rebased {} descendant commits."),
        (stats.num_abandoned_empty, "Abandoned {} newly emptied commits."),
    ):
        if count:
            print(text.format(count), file=sys.stderr)


def _check_destinations(
        repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
        target_ids: list[pyjj.raw.CommitId], root_ids: list[pyjj.raw.CommitId],
        new_parent_ids: list[pyjj.raw.CommitId]) -> None:
    """jj's refusals for `-o`/`-d`: a commit onto itself, or a root of
    `-s`/`-b` onto its own descendant. Without them the move records an
    operation that changes nothing visible."""
    parents = {p.hex() for p in new_parent_ids}
    for commit_id in target_ids + root_ids:
        if commit_id.hex() in parents:
            raise CommandError(f"Cannot rebase {commit_id.hex()[:12]} onto itself")
    for root in root_ids:
        for parent in new_parent_ids:
            if repo.revset(settings, f"{root.hex()}:: & {parent.hex()}"):
                raise CommandError(f"Cannot rebase {root.hex()[:12]} onto "
                                   f"descendant {parent.hex()[:12]}")


def _branch_roots(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                  branches: Iterable[str], new_parent_ids: Iterable[pyjj.raw.CommitId]):
    """`roots(destination..branch)`: the commits `jj rebase -b` moves.

    A branch commit that is already an ancestor of the destination stays
    where it is, so only the roots of the part that is *not* yet below
    the destination get rebased. Without this, `-b` would behave like
    `-s` and drag the named commit off its own branch.
    """
    branch_expression = " | ".join(f"({b})" for b in branches)
    dest_expression = " | ".join(p.hex() for p in new_parent_ids)
    expression = f"roots(({dest_expression})..({branch_expression}))"
    return [c.id for c in repo.revset(settings, expression)]
