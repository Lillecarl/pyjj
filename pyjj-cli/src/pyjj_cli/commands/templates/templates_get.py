"""templates subcommand: get."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import CommandError, _pyjj_template, read_repo

if TYPE_CHECKING:
    import argparse


def templates_get(args: argparse.Namespace) -> int:
    with read_repo(args) as (settings, ws, _):
        name = getattr(args, "name")
        value = _pyjj_template(settings, name)
        if value is None:
            raise CommandError(f"template '{name}' not found")
        report.answer("value", value)
        return 0
