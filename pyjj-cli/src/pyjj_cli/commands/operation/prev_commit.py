"""operation subcommand: prev_commit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import command
from .movement import move

if TYPE_CHECKING:
    import argparse


@command
def prev_commit(args: argparse.Namespace) -> int:
    """`jj prev [OFFSET]`: move the working copy backward.

    Without `--edit` the new working copy is a child of the ancestor
    `offset` steps behind `@`'s parents; with `--edit` the working copy
    becomes the ancestor `offset` steps behind `@`. `--conflict` goes on
    to the nearest conflicted ancestor.
    """
    return move(args, "prev")
