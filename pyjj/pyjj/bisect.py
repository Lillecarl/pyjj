"""`jj bisect run`'s search, shared by the CLI and `pyjj.Repo.bisect`.

`pyjj.raw.Bisector` holds the search state. This module drives it: the
checks jj makes on the range's ends first, then one candidate at a time
until the bisector is done. Evaluating a revision is the caller's: the
CLI checks it out and runs a command, `Repo.bisect` can also call a
Python function.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

import pyjj_bindings as _bindings

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pyjj_bindings import Bisector, Commit

__all__ = ["ABORT_STATUS", "SKIP_STATUS", "Candidate", "Check", "Evaluation",
           "PreconditionFailed", "Result", "evaluation_for", "search", "steps"]

Evaluation = Literal["good", "bad", "skip", "abort"]

#: The exit status that skips a revision, as ``git bisect run`` has it.
SKIP_STATUS: Final = 125
#: The exit status that aborts the search: the shell's "command not found".
ABORT_STATUS: Final = 127


def evaluation_for(status: int) -> Evaluation:
    """What a command's exit status says about a revision."""
    if status == 0:
        return "good"
    if status == SKIP_STATUS:
        return "skip"
    if status == ABORT_STATUS:
        return "abort"
    return "bad"


@dataclass(frozen=True, slots=True)
class Check:
    """A range end evaluated before the search: jj assumes it is
    `expected`, and the search is wrong if it is not."""

    commit: Commit
    expected: Evaluation


@dataclass(frozen=True, slots=True)
class Candidate:
    """A revision the search picked, with jj's estimate of how many
    are left to test after it."""

    commit: Commit
    lower: int
    #: `None` when skips leave the count open.
    upper: int | None


class PreconditionFailed(PyjjError):
    """A range end did not evaluate the way the search assumes."""

    def __init__(self, check: Check, actual: Evaluation) -> None:
        self.check = check
        self.actual = actual
        super().__init__(
            f"{check.commit.id.hex()[:12]} was expected to be {check.expected}, "
            f"but was {actual}")


@dataclass(frozen=True, slots=True)
class Result:
    """How the search ended: ``found``, ``found-despite-skips``,
    ``indeterminate`` (nothing bad in the range) or ``abort``. `commits`
    are the first bad (or, searching for good, good) revisions;
    `possibly` the ones skips left undecided."""

    outcome: str
    commits: tuple[Commit, ...]
    possibly: tuple[Commit, ...]


def steps(lower: int) -> int:
    """jj's "roughly N steps": the bits needed to count past `lower`."""
    count = 0
    while (1 << count) < lower + 1:
        count += 1
    return count


def search(bisector: Bisector, evaluate: Callable[[Check | Candidate], Evaluation], *,
           find_good: bool = False, verify: bool = True) -> Result:
    """Run the search, calling `evaluate` for each revision.

    With `verify`, the range ends are evaluated first, as `Check`
    values; one that disagrees raises `PreconditionFailed`. `find_good`
    searches for the first good revision instead: every evaluation and
    expectation is inverted on the way in.
    """
    if verify:
        for commit, expected in bisector.verify_steps():
            check = Check(commit, _invert(expected) if find_good else _evaluation(expected))
            actual = evaluate(check)
            if actual != check.expected:
                raise PreconditionFailed(check, actual)
    while True:
        step = bisector.next_step()
        if step.kind == "done":
            return Result(step.result or "indeterminate", tuple(step.commits),
                          tuple(step.possibly_bad))
        if step.commit is None:
            raise PyjjError(f"bisection step {step.kind!r} names no revision")
        lower, upper = bisector.remaining_count()
        evaluation = evaluate(Candidate(step.commit, lower, upper))
        bisector.mark(step.commit.id, _invert(evaluation) if find_good else evaluation)


def _invert(evaluation: str) -> Evaluation:
    return _evaluation(_bindings.Bisector.invert(evaluation))


def _evaluation(text: str) -> Evaluation:
    match text:
        case "good" | "bad" | "skip" | "abort":
            return text
        case _:
            raise PyjjError(f"bisect: unknown evaluation {text!r}")
