"""util subcommand: backend name — which storage format the repo uses.

Mirrors `cli/src/commands/util/backend/name.rs`. Like `util exec`, jj
reaches for the no-snapshot helper here, so this leaves the working copy
alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import _workspace_path, apply_config_args

if TYPE_CHECKING:
    import argparse


def util_backend_name(args: argparse.Namespace) -> int:
    settings = apply_config_args(pyjj.raw.UserSettings())
    ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    repo = ws.load_at_head()
    report.answer("backend", repo.backend_name)
    return 0
