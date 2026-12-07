"""util subcommand: backend name — which storage format the repo uses.

Mirrors `cli/src/commands/util/backend/name.rs`. Like `util exec`, jj
reaches for the no-snapshot helper here, so this leaves the working copy
alone.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ...commands.common import CommandError, _workspace_path, apply_config_args

if TYPE_CHECKING:
    import argparse


def util_backend_name(args: argparse.Namespace) -> int:
    try:
        settings = apply_config_args(pyjj.raw.UserSettings())
        ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
        repo = ws.load_at_head()
    except (pyjj.JjError, pyjj.WorkspaceLoadError, pyjj.RepoLoadError,
            CommandError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1
    print(repo.backend_name)
    return 0
