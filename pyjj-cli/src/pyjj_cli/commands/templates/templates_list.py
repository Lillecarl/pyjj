"""templates subcommand: list."""

from __future__ import annotations

import argparse

from ..config.config_list import config_list
from .store import PREFIX


def templates_list(args: argparse.Namespace) -> int:
    """`config list` over the templates alone."""
    return config_list(argparse.Namespace(**{**vars(args), "name": PREFIX, "template": None}))
