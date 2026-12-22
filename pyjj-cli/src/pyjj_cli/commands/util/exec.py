"""util subcommand: exec — run an external command via jj.

Mirrors `cli/src/commands/util/exec.rs`. Two details matter for parity.
It does not snapshot the working copy: jj reaches for the workspace
*loader*, not the command helper, so running this leaves the repository
exactly as it was. And it exits with the child's own status.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import _workspace_path, apply_config_args

from ..common import CommandError

if TYPE_CHECKING:
    import argparse


def util_exec(args: argparse.Namespace) -> int:
    if not getattr(args, "command_name", None):
        raise CommandError("Command argument is required", exit_code=2)

    env = os.environ.copy()
    try:
        settings = apply_config_args(pyjj.raw.UserSettings())
        ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError):
        # jj only sets the variable when a workspace is found, and runs
        # the command either way.
        pass
    else:
        env["JJ_WORKSPACE_ROOT"] = str(ws.workspace_root)

    try:
        done = subprocess.run([args.command_name, *args.command_args], env=env,
                              stdout=subprocess.PIPE if report.current() else None)
    except OSError as e:
        raise CommandError(f"Failed to execute external command "
                           f"'{args.command_name}': {e}") from e
    if done.stdout is not None:
        sys.stdout.buffer.write(done.stdout)
    return done.returncode
