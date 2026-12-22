"""pyjj-cli rewrite command: rebase."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    Status,
    _check_rewritable,
    _commit_location,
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
        if not (revisions or sources or branches):
            # jj's default is `-b @`, which moves the roots of @'s branch
            # relative to the destination -- not `-s @`, which would move
            # only @ itself.
            branches = ["@"]
        target_commit_ids: list[pyjj.raw.CommitId]
        target_root_ids: list[pyjj.raw.CommitId]
        if revisions:
            targets = _resolve_all(repo, settings, revisions)
            target_commit_ids = [c.id for c in targets]
            target_root_ids = []
        elif sources:
            roots = _resolve_in_arg_order(repo, settings, sources)
            target_root_ids = [c.id for c in roots]
            target_commit_ids = []
        else:  # branches
            # `-b` names any commit in a branch; the commits that actually
            # move are the roots of that branch relative to the
            # destination. Those roots need the destination, so they are
            # computed once it is known, below.
            target_root_ids = []
            target_commit_ids = []

        # Before the placement's own guards, as jj does.
        _check_rewritable(tx, settings, target_commit_ids + target_root_ids)
        location = _commit_location(tx, repo, settings, args, "rebased commits")
        if location is None:
            print("Error: no destination specified (use -d, -o, -A or -B)", file=sys.stderr)
            return 2
        new_parent_ids, new_child_ids = location

        if branches:
            target_root_ids = _branch_roots(repo, settings, branches, new_parent_ids)
            _check_rewritable(tx, settings, target_root_ids)
        if not (target_commit_ids or target_root_ids):
            print("No revisions to rebase.", file=sys.stderr)
            return 0

        if args.ontos or args.destinations:
            _check_destinations(repo, settings, target_commit_ids,
                                target_root_ids, new_parent_ids)

        stats = tx.move_commits(
            target_commit_ids=target_commit_ids, target_root_ids=target_root_ids,
            new_parent_ids=new_parent_ids, new_child_ids=new_child_ids,
            skip_emptied=getattr(args, "skip_emptied", False),
            # jj abandons a divergent commit the destination already holds
            # with identical contents, unless this asks it not to.
            keep_divergent=getattr(args, "keep_divergent", False),
            simplify_parents=getattr(args, "simplify_parents", False))
        if not getattr(args, "dry_run", False):
            if stats.abandoned_divergent:
                status = Status(repo, settings)
                status.line(f"Abandoned {len(stats.abandoned_divergent)} divergent commits "
                            "that were already present in the destination:")
                status.commits(stats.abandoned_divergent)
            _print_move_commits_stats(stats)
        _finish(tx, _description(target_commit_ids, target_root_ids), settings, ws, repo, trial=args)
        return 0


def _description(commit_ids: list[pyjj.raw.CommitId], root_ids: list[pyjj.raw.CommitId]) -> str:
    if len(root_ids) == 1:
        return f"rebase commit {root_ids[0].hex()} and descendants"
    if root_ids:
        return f"rebase {len(root_ids)} commits and their descendants"
    first, *others = commit_ids
    return f"rebase commit {first.hex()}" + (f" and {len(others)} more" if others else "")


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
