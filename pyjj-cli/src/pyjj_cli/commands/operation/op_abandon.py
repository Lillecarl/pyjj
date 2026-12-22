"""operation subcommand: op_abandon."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import _workspace_path, refuse_past_operation, settings_for

if TYPE_CHECKING:
    import argparse


def op_abandon(args: argparse.Namespace) -> int:
    """`jj op abandon`. It loads no repository, as jj does not, so it can
    get past one that no longer loads."""
    refuse_past_operation(args)
    settings = settings_for(args)
    pyjj.lifecycle.refuse_read_only(settings)
    ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    stats = ws.op_abandon(args.operation, args.ignore_working_copy)
    if not stats.changed:
        print("Nothing changed.", file=sys.stderr)
        return 0
    print(f"Abandoned {stats.abandoned_count} operations and reparented "
          f"{stats.rewritten_count} descendant operations.", file=sys.stderr)
    unmapped = stats.unmapped_working_copy_operation
    if unmapped is not None:
        heads = ", ".join(head[:12] for head in stats.head_operations)
        print(f"Warning: The working copy operation {unmapped[:12]} is not "
              f"updated because it differs from the repo {heads}.",
              file=sys.stderr)
    return 0
