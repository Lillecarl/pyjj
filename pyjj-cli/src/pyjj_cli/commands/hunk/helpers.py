"""hunk subcommand: spec and message arguments, and selection notes."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj.hunk as hunk_mod

if TYPE_CHECKING:
    import argparse


def _hunk_spec(args: argparse.Namespace, cmd: str, *,
               require_message: bool) -> tuple[hunk_mod.Spec, str | None] | None:
    """The spec (positional, `-` for stdin, or `--spec-file`) and, with
    `require_message`, the message (`-m` or `--stdin`). Prints the refusal
    and returns `None` on bad argv; the caller returns 2."""
    spec_str = getattr(args, "spec", None)
    spec_file = getattr(args, "spec_file", None)
    message = getattr(args, "message", None)
    use_stdin = bool(getattr(args, "stdin", False))
    if spec_file and spec_str is not None:
        print(f"Error: {cmd}: give the spec once, as <spec> or --spec-file", file=sys.stderr)
        return None
    if not spec_file and spec_str is None:
        print(f"Error: {cmd} requires a spec: <spec>, '-' for stdin, or --spec-file",
              file=sys.stderr)
        return None
    if require_message:
        if use_stdin and message is not None:
            print(f"Error: {cmd}: give the message once, as -m or --stdin", file=sys.stderr)
            return None
        if use_stdin and spec_str == "-":
            print(f"Error: {cmd}: stdin cannot hold both the spec and the message; "
                  "use --spec-file or -m", file=sys.stderr)
            return None
        if use_stdin:
            message = sys.stdin.read()
        if not message or not message.strip():
            print(f"Error: {cmd} requires a commit message: -m MESSAGE or --stdin",
                  file=sys.stderr)
            return None
    return hunk_mod.load_spec_from_input(spec_str, spec_file), message


def _print_notes(selection: hunk_mod.Selection) -> None:
    for note in selection.notes:
        print(f"Note: {note}", file=sys.stderr)
