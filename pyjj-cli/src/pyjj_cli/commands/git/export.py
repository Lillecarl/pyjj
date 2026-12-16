"""git subcommand: git_export."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _finish,
    command,
    print_error,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_export(args: argparse.Namespace) -> int:
    """`jj git export` — update the underlying Git repo with changes from the repo."""
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            tx.git_export_refs()
        except pyjj.JjError as e:
            print_error(e)
            return 1
        _finish(tx, "export git refs", settings, ws, repo)
        return 0
