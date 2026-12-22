"""Parser for `pyjj run`.

Mirrors `RunArgs` in `cli/src/commands/run.rs`. As in
jj, the command's own flags need a `--` before them: `pyjj run -- cargo
build --release`.
"""

from __future__ import annotations

import argparse
from typing import Final


SANDBOX_HELP: Final = (
    "Show the command its checkout at the workspace's own path, through "
    "bubblewrap (bwrap), so that build caches holding absolute paths stay "
    "valid. .jj and .git are hidden from it (pyjj-only)")


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("run", help="Run a command across a set of revisions")
    p.add_argument("command", metavar="COMMAND",
                   help="Command to run across all selected revisions")
    p.add_argument("args", nargs="*", metavar="ARGS",
                   help="Arguments to pass to the command")
    p.add_argument("-r", "--revision", "--revisions", dest="revisions",
                   action="append", default=None, metavar="REVSETS",
                   help="The revisions to change")
    # A no-op that exists so `jj run -x <cmd>` reads like `git rebase -x`.
    p.add_argument("-x", dest="exec", action="store_true",
                   help=argparse.SUPPRESS)
    p.add_argument("-j", "--jobs", type=int, default=None,
                   help="How many processes should run in parallel")
    p.add_argument("--root", action="store_true",
                   help="Run the command from the working-copy root in each "
                        "commit instead of from the subdirectory `pyjj run` "
                        "was invoked from")
    p.add_argument("--clean", action="store_true",
                   help="Delete each working copy before running the command")
    p.add_argument("--restore-descendants", dest="restore_descendants",
                   action="store_true",
                   help="Preserve the content (not the diff) when rebasing "
                        "descendants")
    p.add_argument("--ignore-changes", dest="ignore_changes",
                   action="store_true",
                   help="Run the command without rewriting any commits")
    p.add_argument("--keep-changes", dest="keep_changes",
                   action="store_true",
                   help="Keep any changes made by the command, even on failure")
    p.add_argument("--ignore-errors", dest="ignore_errors",
                   action="store_true",
                   help="Continue with remaining revisions when a command fails")
    p.add_argument("--passthrough", dest="passthrough",
                   action="store_true",
                   help="Pass stdout and stderr directly to the terminal")
    p.add_argument("--sparse-patterns", dest="sparse_patterns",
                   choices=("copy", "full", "empty"), default="copy",
                   help="What the command sees in each revision: the "
                        "workspace's sparse patterns (copy, the default), "
                        "the whole tree (full), or nothing (empty)")
    p.add_argument("--sandbox", action="store_true", help=SANDBOX_HELP)
    p.set_defaults(_handler="pyjj_cli.commands.run:run")
