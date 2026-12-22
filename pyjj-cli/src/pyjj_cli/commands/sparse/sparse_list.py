"""sparse subcommand: sparse_list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import report
from ..common import read_repo

if TYPE_CHECKING:
    import argparse

def sparse_list(args: argparse.Namespace) -> int:
    with read_repo(args) as (_settings, ws, _repo):
        patterns = ws.sparse_patterns()
        if (found := report.current()) is not None:
            found.set("patterns", [p or "." for p in patterns])
            return 0
        for p in patterns:
            print(p if p else ".")
        return 0
