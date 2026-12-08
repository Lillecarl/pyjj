"""`jj next` and `jj prev`: where they go, shared by the CLI and
`pyjj.Transaction`.

jj states each move as one revset over the working copy and its start,
which is `@` itself when editing and `@`'s parents otherwise. These
functions build that revset in jj's own language, so the CLI and the
Pythonic layer evaluate the same expression.
"""

from __future__ import annotations

from typing import Literal

__all__ = ["Direction", "description", "not_found", "start", "target"]

Direction = Literal["next", "prev"]


def start(wc: str, *, edit: bool) -> str:
    """Where the walk starts: `@`, or its parents when not editing."""
    return f"{wc}" if edit else f"parents({wc})"


def _steps(expression: str, step: str, count: int) -> str:
    for _ in range(count):
        expression = f"({expression}){step}"
    return expression


def target(direction: Direction, wc: str, *, offset: int = 1, edit: bool,
           conflict: bool = False) -> str:
    """The revset of commits the move may land on. One commit is a
    move; several make jj ask which; none is `not_found`.

    `wc` is the working-copy commit's id. ``next`` without `edit` skips
    `@` itself on the first step, so from a side branch it lands on the
    other line. With `conflict`, the move goes on to the nearest
    conflicted commit at or past that point.
    """
    origin = start(wc, edit=edit)
    if direction == "prev":
        nth = _steps(origin, "-", offset)
    elif edit:
        nth = _steps(origin, "+", offset)
    else:
        nth = _steps(f"children({origin}) ~ {wc}", "+", offset - 1)
    if not conflict:
        return nth
    if direction == "next":
        return f"roots(descendants({nth}) & conflicts())"
    return f"heads(ancestors({nth}) & conflicts())"


def description(direction: Direction, current: str, landed: str, *, edit: bool) -> str:
    """jj's operation description, from full commit id hexes."""
    return f"{direction}: {current[:12]} -> {'editing ' if edit else ''}{landed[:12]}"


def not_found(direction: Direction, *, offset: int, edit: bool, conflict: bool) -> str:
    """jj's error when the target revset is empty."""
    match direction, edit, conflict:
        case "next", True, True:
            return "The working copy has no descendants with conflicts"
        case "next", True, False:
            return f"No descendant found {offset} commit(s) forward from the working copy"
        case "next", False, True:
            return "The working copy parent(s) have no other descendants with conflicts"
        case "next", False, False:
            return (f"No other descendant found {offset} commit(s) forward from the "
                    "working copy parent(s)")
        case "prev", True, True:
            return "The working copy has no ancestors with conflicts"
        case "prev", True, False:
            return f"No ancestor found {offset} commit(s) back from the working copy"
        case "prev", False, True:
            return "The working copy parent(s) have no ancestors with conflicts"
        case _:
            return f"No ancestor found {offset} commit(s) back from the working copy parents(s)"
