"""`jj simplify-parents`, shared by the CLI and `pyjj.Transaction`.

A parent that another parent already reaches adds nothing to the graph,
so it goes. jj walks the targets and their descendants once, parents
first: a simplified commit and every commit after it is reparented, its
tree kept, and written once.

Dropping a redundant edge keeps every ancestry relation, so the plan can
be made against the repository as it was before the walk.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence, Sized

    from pyjj_bindings import Commit, CommitId, ReadonlyRepo, Transaction, UserSettings

__all__ = ["Outcome", "description", "plan", "reparent"]


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the walk wrote: each moved commit by its old commit id hex,
    parents first; how many targets lost edges, and how many edges."""

    written: dict[str, Commit]
    simplified: int
    edges: int


def description(num_targets: int) -> str:
    """jj's operation description. It counts every target, simplified
    or not."""
    return f"simplify {num_targets} commits"


def plan(targets: Sequence[Commit],
         evaluate: Callable[[str], Sized]) -> dict[str, list[CommitId]]:
    """The parents each target keeps, for the targets that lose one.

    `evaluate` runs a revset against the state the targets are in.
    """
    kept: dict[str, list[CommitId]] = {}
    for commit in targets:
        parents = list(commit.parent_ids)
        if len(parents) < 2:
            continue
        keep = [p for p in parents
                if not evaluate(f"{p.hex()} & ::({_others(p, parents)})")]
        if len(keep) < len(parents):
            kept[commit.id.hex()] = keep
    return kept


def _others(parent: CommitId, parents: Sequence[CommitId]) -> str:
    return "|".join(p.hex() for p in parents if p != parent)


def reparent(tx: Transaction, settings: UserSettings, repo: ReadonlyRepo,
             walk: Sequence[Commit], parents: Mapping[str, Sequence[CommitId]]) -> Outcome:
    """Give each commit in `walk` the parents `parents` names for it, or
    its own, and write it once if they moved.

    `walk` is the targets and their descendants, children first, as
    ``descendants(targets)`` yields them. Parents are named by their
    ids before the walk; each is mapped to its rewritten version.
    """
    written: dict[str, Commit] = {}
    simplified = edges = 0
    for commit in reversed(walk):
        old = list(commit.parent_ids)
        chosen = list(parents.get(commit.id.hex(), old))
        new = [written[p.hex()].id if p.hex() in written else p for p in chosen]
        if new == old:
            continue
        if len(chosen) < len(old):
            simplified += 1
            edges += len(old) - len(chosen)
        builder = tx.rewrite_commit(settings, commit).set_parents(new)
        written[commit.id.hex()] = builder.write(repo)
    return Outcome(written, simplified, edges)
