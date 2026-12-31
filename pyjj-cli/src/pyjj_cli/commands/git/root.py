"""git subcommand: git_root."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import read_repo

if TYPE_CHECKING:
    import argparse

def git_root(args: argparse.Namespace) -> int:
    """`jj git root` — show the underlying Git directory."""
    with read_repo(args) as (_settings, ws, _repo):
        own = Path(ws.workspace_root, ".git")
        report.answer("path", str(own.resolve() if own.exists() else pyjj.push.git_dir(ws)))
        return 0
