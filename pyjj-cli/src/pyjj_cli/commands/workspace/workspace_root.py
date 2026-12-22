"""workspace subcommand: workspace_root."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ... import report
from ..common import CommandError, read_repo

if TYPE_CHECKING:
    import argparse

def workspace_root(args: argparse.Namespace) -> int:
    with read_repo(args) as (_settings, ws, _repo):
        name = getattr(args, "name", None)
        if not name:
            report.answer("path", str(ws.workspace_root))
            return 0
        rel = ws.workspace_path(name)
        if rel is None:
            raise CommandError(f"No such workspace: {name}")
        # The store records the path relative to `.jj/repo`.
        report.answer("path", os.path.normpath(os.path.join(ws.repo_path, rel)))
        return 0
