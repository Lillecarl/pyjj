"""`jj parallelize`'s parent rule, as a pure function.

Ported from `cmd_parallelize` in jj's `cli/src/commands/parallelize.rs`.
Both `pyjj parallelize` and `pyjj.Transaction.parallelize` move commits
by this plan, so the two cannot disagree on a shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["Plan", "plan"]


@dataclass(frozen=True, slots=True)
class Plan:
    """Where each commit goes.

    `parents` maps a commit id to its new parent ids, in order, for the
    targets and for the commits that follow them; every other commit
    keeps its parents. `needs_rewrite` lists the targets whose parents
    change, which are the ones jj checks are mutable.
    """

    parents: dict[str, tuple[str, ...]]
    needs_rewrite: tuple[str, ...]


def plan(targets: Sequence[tuple[str, Sequence[str]]],
         followers: Sequence[tuple[str, Sequence[str]]]) -> Plan:
    """The new parents for `jj parallelize`.

    `targets` are `(commit id, parent ids)` pairs, children before
    parents, the order a revset yields them in. `followers` are the
    commits outside the targets with a parent among them.

    A target takes the parents of each target parent in its place, so
    the targets stop depending on each other. A follower takes, in place
    of each target parent, that target and the targets it descended
    from, so it still contains everything it did.
    """
    target_parents: dict[str, list[str]] = {}
    needs: list[str] = []
    for commit, parents in reversed(targets):
        new: list[str] = []
        for parent in parents:
            if parent in target_parents:
                new.extend(target_parents[parent])
                needs.append(commit)
            else:
                new.append(parent)
        target_parents[commit] = new

    # Ordered sets: a merge's parent order is part of its commit id.
    lineage: dict[str, dict[str, None]] = {}
    for commit, parents in reversed(targets):
        line: dict[str, None] = {}
        for parent in parents:
            line.update(lineage.get(parent, {}))
        line[commit] = None
        lineage[commit] = line

    result = {commit: tuple(dict.fromkeys(new)) for commit, new in target_parents.items()}
    for commit, parents in followers:
        if not any(parent in lineage for parent in parents):
            continue
        new = []
        for parent in parents:
            new.extend(lineage.get(parent, [parent]))
        result[commit] = tuple(dict.fromkeys(new))
    return Plan(parents=result, needs_rewrite=tuple(dict.fromkeys(needs)))
