"""operation subcommand: next_commit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import command
from .movement import move

if TYPE_CHECKING:
    import argparse


@command
def next_commit(args: argparse.Namespace) -> int:
    """`jj next [OFFSET]`: move the working copy forward.

    Without `--edit` the new working copy is a child of the commit
    `offset` steps ahead of `@`'s parents, skipping `@` itself, so from
    a side branch `next` lands on the other line. With `--edit` the
    working copy becomes the descendant `offset` steps ahead of `@`.
    `--conflict` goes on to the nearest conflicted descendant.
    """
    return move(args, "next")
