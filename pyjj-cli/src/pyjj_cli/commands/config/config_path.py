"""config subcommand: config_path."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import CommandError
from .config_set import _scope, _workspace_root
from pyjj.config_files import config_path

if TYPE_CHECKING:
    import argparse


def config_path_command(args: argparse.Namespace) -> int:
    """`jj config path --repo|--user|--workspace`."""
    scope = _scope(args)
    if scope is None:
        raise CommandError("No config target given; pass --user, --repo or --workspace", exit_code=2)
    root = _workspace_root(args) if scope != "user" else None
    # jj creates the scope here rather than reporting nothing.
    report.answer("path", str(config_path(root, scope, create=True)))
    return 0
