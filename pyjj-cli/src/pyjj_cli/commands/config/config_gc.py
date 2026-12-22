"""config subcommand: config_gc."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pyjj

from ..common import CommandError, command, prompt_yes_no

if TYPE_CHECKING:
    import argparse


def _missing(scope: Literal["repo", "workspace"]) -> list[tuple[Path, Path]]:
    """`(config_dir, owner)` for every config directory of `scope` whose
    repository or workspace is gone, by directory name."""
    root = pyjj.raw.configs_root_dir(scope)
    if root is None:
        raise CommandError(f"No {scope} configs directory found")
    if not Path(root).exists():
        return []
    try:
        entries = sorted(Path(root).iterdir())
    except OSError as e:
        raise CommandError(f"Failed to read {root}\nCaused by: {e}") from e
    missing: list[tuple[Path, Path]] = []
    for entry in entries:
        if not entry.is_dir():
            continue
        try:
            owner = pyjj.raw.config_dir_owner(str(entry))
        except pyjj.JjError:
            # jj skips a directory whose metadata it cannot read.
            continue
        try:
            gone = owner is not None and not Path(owner).exists()
        except OSError:
            # jj keeps a config whose owner it cannot check.
            gone = False
        if owner is not None and gone:
            missing.append((entry, Path(owner)))
    return missing


@command
def config_gc(args: argparse.Namespace) -> int:
    """`jj config gc`: offer to delete the config of repositories and
    workspaces that no longer exist."""
    found = {scope: _missing(scope) for scope in ("repo", "workspace")}
    for scope, missing in found.items():
        print(f"Missing {scope} configs ({scope} path no longer exists):", file=sys.stderr)
        if not missing:
            print("  (none)", file=sys.stderr)
        for config_dir, owner in missing:
            print(f"  {config_dir}\n    {scope} path: {owner}", file=sys.stderr)

    config_dirs = [config_dir for missing in found.values() for config_dir, _owner in missing]
    if not config_dirs:
        return 0
    if not prompt_yes_no(f"Delete {len(config_dirs)} missing config directories?", False):
        print("Aborted; nothing was deleted.", file=sys.stderr)
        return 0
    deleted = 0
    for config_dir in config_dirs:
        try:
            pyjj.raw.remove_config_dir(str(config_dir))
        except pyjj.JjError as e:
            print(f"Warning: {e.message}", file=sys.stderr)
        else:
            deleted += 1
    print(f"Deleted {deleted} config directories.", file=sys.stderr)
    return 0
