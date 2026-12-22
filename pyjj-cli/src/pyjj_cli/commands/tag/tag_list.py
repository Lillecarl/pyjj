"""tag subcommand: tag_list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import ref_list

if TYPE_CHECKING:
    import argparse


def tag_list(args: argparse.Namespace) -> int:
    return ref_list(args, "tag")
