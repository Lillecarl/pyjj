"""hunk subcommand: hunk_list."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import pyjj.hunk as hunk_mod
import yaml

from ..common import (
    _cli_paths,
    _resolve_one,
    command,
    read_repo,
)

if TYPE_CHECKING:
    import argparse


def _status(before: bytes | None, after: bytes | None) -> str:
    if before is None:
        return "added"
    if after is None:
        return "removed"
    return "modified"


def _under(path: str, prefix: str) -> bool:
    return not prefix or path == prefix or path.startswith(prefix.rstrip("/") + "/")


def _text_lines(hunk: hunk_mod.Hunk, width: int) -> list[str]:
    """The hunk's changed lines, each with its own line number: removed
    lines numbered as in the parent, added lines as in the revision."""
    rows = [f"  hunk {hunk.index} {hunk.type} {hunk_mod.short_hunk_id(hunk.id)}"]
    for sign, span, block in (("-", hunk.old, hunk.removed), ("+", hunk.new, hunk.added)):
        for number, line in zip(span.numbers, hunk_mod.split_lines(block), strict=True):
            text = line.decode().removesuffix("\n")
            tail = "" if line.endswith(b"\n") else "  (no newline at end of file)"
            rows.append(f"    {sign}{number:>{width}} {text}{tail}")
    return rows


@command(catch=(ValueError,))
def hunk_list(args: argparse.Namespace) -> int:
    """`pyjj hunk list [-r REV] [--format json|yaml|text] [PATHS...]`."""
    with read_repo(args) as (settings, ws, repo):
        target = _resolve_one(repo, settings, args.revision)
        prefixes = _cli_paths(ws, args.paths)
        contents = hunk_mod.collect_file_contents_for_commit(repo, target)
        if prefixes:
            unmatched = [p for p in prefixes if not any(_under(path, p) for path in contents)]
            if unmatched:
                print("Warning: no changes in: " + ", ".join(unmatched), file=sys.stderr)
            contents = {path: pair for path, pair in contents.items()
                        if any(_under(path, p) for p in prefixes)}
        files: list[tuple[str, str, list[hunk_mod.Hunk] | None]] = []
        for path, (before, after) in sorted(contents.items()):
            old, new = before or b"", after or b""
            binary = hunk_mod.is_binary(old) or hunk_mod.is_binary(new)
            files.append((path, _status(before, after),
                          None if binary else hunk_mod.get_hunks(old, new)))
        if args.format == "text":
            for path, status, hunks in files:
                if hunks is None:
                    print(f"{status[0].upper()} {path} (binary: select with action keep or reset)")
                    continue
                print(f"{status[0].upper()} {path} ({len(hunks)} hunks)")
                last = max((h.old.start + h.old.lines for h in hunks), default=1)
                last = max([last, *(h.new.start + h.new.lines for h in hunks)])
                for hunk in hunks:
                    print("\n".join(_text_lines(hunk, len(str(last)))))
            return 0
        output: dict[str, Any] = {"files": [
            {"path": path, "status": status, "hunks": [], "binary": True} if hunks is None
            else {"path": path, "status": status, "hunks": [h.to_json() for h in hunks]}
            for path, status, hunks in files]}
        if args.format == "yaml":
            print(yaml.safe_dump(output, sort_keys=False))
        else:
            print(json.dumps(output, indent=2))
        return 0
