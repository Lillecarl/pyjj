"""git subcommand: git_import."""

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
def git_import(args: argparse.Namespace) -> int:
    """`jj git import` — update repo with changes from the underlying Git repo."""
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            tx.git_import_refs()
        except pyjj.JjError as e:
            print_error(e)
            return 1
        _finish(tx, "import git refs", settings, ws, repo, fast_forward_only=False)
        return 0
