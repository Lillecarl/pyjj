"""`jj converge`'s automatic path, shared by `pyjj converge` and
`pyjj.Repo.converge`.

jj asks the user where its heuristics cannot decide: which divergent
change to converge, and which author, description or parents to keep.
Here those answers are arguments. Without them, a question jj would ask
is a `ConvergeRefused` that names what is missing, worded as jj words
its `--no-interactive` error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pyjj_bindings as _bindings

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyjj_bindings import (
        CommitId,
        ConvergeTree,
        DivergentChange,
        ReadonlyRepo,
        Signature,
        UserSettings,
    )

__all__ = ["ConvergeRefused", "Solution", "divergent", "only", "solve"]

#: What jj's heuristics may leave open.
Attribute = Literal["author", "description", "parents"]


class ConvergeRefused(PyjjError):
    """jj would have asked. `missing` names the attributes to pass;
    empty when the question was which change to converge."""

    def __init__(self, message: str, *, hint: str | None = None,
                 missing: Sequence[Attribute] = ()) -> None:
        super().__init__(message if hint is None else f"{message}\nHint: {hint}")
        self.message = message
        self.hint = hint
        self.missing = tuple(missing)


@dataclass(frozen=True, slots=True)
class Solution:
    """Everything `Transaction.apply_converge_solution` takes."""

    change: DivergentChange
    author: Signature
    description: str
    parents: list[CommitId]
    tree: ConvergeTree


def divergent(repo: ReadonlyRepo, settings: UserSettings,
              revset: str) -> list[DivergentChange]:
    """The divergent changes among `revset`'s commits, in change-id order."""
    return repo.find_divergent_changes(settings, revset)


def only(found: Sequence[DivergentChange]) -> DivergentChange:
    """The one change to converge. jj asks when there are several."""
    if len(found) != 1:
        raise ConvergeRefused(
            "Cannot automatically choose which change to converge",
            hint="Run `jj converge` in interactive mode, or specify a revset "
                 "that resolves to only one change ID")
    return found[0]


def solve(repo: ReadonlyRepo, change: DivergentChange, *,
          author: Signature | None = None, description: str | None = None,
          parents: Sequence[CommitId] | None = None) -> Solution:
    """Settle the attributes, taking the ones given as decided."""
    graph = _bindings.TruncatedEvolutionGraph(repo, change.commits)
    given = list(parents) if parents is not None else None
    result = graph.converge(author=author, description=description, parents=given)
    missing: list[Attribute] = [
        name for name, part in (("author", result.author),
                                ("description", result.description),
                                ("parents", result.parents))
        if not part.solved]
    if missing:
        raise ConvergeRefused("Could not converge change", missing=missing)
    chosen_author = result.author.value
    chosen_description = result.description.value
    chosen_parents = result.parents.value
    if chosen_author is None or chosen_description is None or chosen_parents is None:
        raise ConvergeRefused("Could not converge change")
    tree = result.tree
    if tree is None:
        # The tree waits on the parents; with those settled it can merge.
        tree = graph.converge(author=chosen_author, description=chosen_description,
                              parents=chosen_parents).tree
    if tree is None:
        raise ConvergeRefused("Failed to converge tree")
    return Solution(change, chosen_author, chosen_description, chosen_parents, tree)
