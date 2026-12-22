"""util subcommand: diff."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    DiffOptions,
    _color_words_rows,
    _diff_formats,
    _render_diff,
    _unified_hunk_lines,
    settings_for,
    palette_for,
)

if TYPE_CHECKING:
    import argparse

def util_diff(args: argparse.Namespace) -> int:
    """`jj util diff` -- compare two files on disk.

    The two paths render like one modified file: `--git` prints the
    `diff --git` header with the paths as given and unified hunks (no
    index/mode lines, which need a repository), and the default
    color-words format prints `Modified <after> (<before> =>
    <after>):`. Anything else (a short listing format, an external
    `--tool`) prints nothing -- verified against real jj, which never
    even invokes the tool here and exits 0 silently (unlike in-repo
    `jj diff`, which runs it and reports `Failed to generate diff`).
    Identical files print nothing at all.

    Like jj's own command this never touches the repository: no
    snapshot, no workspace needed, so `settings_for` (not `_load`)
    builds the settings.
    """
    settings = settings_for(args)
    before_path = args.path1
    after_path = args.path2
    try:
        before = Path(before_path).read_bytes()
    except OSError as e:
        raise CommandError(f"Cannot access {before_path}\n"
                           f"Caused by: {e.strerror} (os error {e.errno})") from e
    try:
        after = Path(after_path).read_bytes()
    except OSError as e:
        raise CommandError(f"Cannot access {after_path}\n"
                           f"Caused by: {e.strerror} (os error {e.errno})") from e
    # Formats first: jj errors on a bad `--tool` or conflicting flags
    # even when the files are identical, and only then takes the
    # identical-files early return.
    formats = _diff_formats(settings, args)
    if before == after:
        return 0
    long = next((f for f in formats if f in ("git", "color_words")), None)
    if long is None:
        return 0
    options = DiffOptions.read(settings, args)
    palette = palette_for(settings)
    if long == "git":
        lines = [
            [("diff --git " + (f"a/{before_path} b/{after_path}" if options.git_path_prefix
                               else f"{before_path} {after_path}"), "file_header")],
            [(f"--- {before_path}", "file_header")],
            [(f"+++ {after_path}", "file_header")],
        ]
        # `show_git_diff_texts`: jj looks for no source symbol here.
        lines += _unified_hunk_lines(before, after, options)
        out = _render_diff(lines, palette)
    else:
        if before_path != after_path:
            header = f"Modified {after_path} ({before_path} => {after_path}):"
        else:
            header = f"Modified {after_path}:"
        lines = [[(header, "header")]]
        lines += _color_words_rows(before, after, options, palette is not None, path=after_path)
        out = _render_diff(lines, palette, "diff color_words")
    sys.stdout.flush()
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    return 0
