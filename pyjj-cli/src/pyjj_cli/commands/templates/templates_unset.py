"""templates subcommand: unset."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .store import PREFIX, remove

if TYPE_CHECKING:
    import argparse


def templates_unset(args: argparse.Namespace) -> int:
    remove(args, args.name)
    print(f"Unset {PREFIX}.{args.name}")
    return 0
