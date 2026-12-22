"""config subcommand: config_get."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import CommandError, settings_for

if TYPE_CHECKING:
    import argparse

def config_get(args: argparse.Namespace) -> int:
    settings = settings_for(args)
    val = settings.get_value_text(args.name)
    if val is None:
        raise CommandError(f"config {args.name} not set")
    report.answer("value", val)
    return 0
