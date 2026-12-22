"""hunk subcommand: spec and message arguments, and selection notes."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj.hunk as hunk_mod

from ..common import CommandError

if TYPE_CHECKING:
    import argparse


def _hunk_spec(args: argparse.Namespace, cmd: str, *,
               require_message: bool) -> tuple[hunk_mod.Spec, str]:
    """The spec (positional, `-` for stdin, or `--spec-file`) and, with
    `require_message`, the message (`-m` or `--stdin`), else an empty one."""
    spec_str = getattr(args, "spec", None)
    spec_file = getattr(args, "spec_file", None)
    message = getattr(args, "message", None)
    use_stdin = bool(getattr(args, "stdin", False))
    if not spec_file and spec_str is None:
        raise CommandError(f"{cmd} requires a spec: <spec>, '-' for stdin, or --spec-file",
                           exit_code=2)
    if require_message:
        if use_stdin and spec_str == "-":
            raise CommandError(f"{cmd}: stdin cannot hold both the spec and the message; "
                               "use --spec-file or -m", exit_code=2)
        if use_stdin:
            message = sys.stdin.read()
        if not message or not message.strip():
            raise CommandError(f"{cmd} requires a commit message: -m MESSAGE or --stdin",
                               exit_code=2)
    return hunk_mod.load_spec_from_input(spec_str, spec_file), message or ""


def _print_notes(selection: hunk_mod.Selection) -> None:
    for note in selection.notes:
        print(f"Note: {note}", file=sys.stderr)
