"""history subcommand: status."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import (
    PROG,
    _bookmarks_by_commit,
    _cli_fileset,
    _commit_context,
    _commit_summary_spans,
    _conflict_spans,
    _formatter,
    _summary_bookmarks,
    _summary_spans,
    _ui_path_formatter,
    _warn_unmatched_paths,
    _wc_commit,
    _write_lines,
    conflict_records,
    file_records,
    last_snapshot,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

    from ...formatter import Formatter


def status(args: argparse.Namespace) -> int:
    """`jj status` — the working copy, its parents, and what changed."""
    with read_repo(args) as (settings, ws, repo):
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None))
        if ws.workspace_name not in repo.view():
            # A forgotten workspace: jj reports it rather than failing.
            if (found := report.current()) is not None:
                found.set("working_copy", None)
            print("No working copy.")
            return 0
        wc = _wc_commit(repo, ws)
        parents = [repo.get_commit(pid) for pid in wc.parent_ids]
        _warn_unmatched_paths(ws, paths, [wc])

        # Against the parents *merged*, not the first one. A merge that
        # resolves nothing changes nothing, and diffing against one parent
        # would report everything the others contributed.
        to_ui_path = _ui_path_formatter(ws)
        entries = wc.diff_from_parents(repo, paths or None)
        bookmarks = _summary_bookmarks(repo)

        def summary(commit: pyjj.raw.Commit, working_copy: bool):
            """One commit, under the labels jj gives a bare summary."""
            base = "commit working_copy" if working_copy else "commit"
            return [(text, f"{base} {labels}".strip()) for text, labels
                    in _commit_summary_spans(repo, settings, commit,
                                             bookmarks.get(commit.id.hex(), []))]

        snapshot = last_snapshot()
        untracked = [path for path in (snapshot.untracked if snapshot else [])
                     if not paths or paths.matches(path)]

        found = report.current()
        if found is not None:
            names = _bookmarks_by_commit(repo)

            def context(commit: pyjj.raw.Commit) -> dict[str, object]:
                return _commit_context(repo, settings, commit, names.get(commit.id.hex(), []))

            found.update({
                "workspace": ws.workspace_name,
                "working_copy": context(wc),
                "parents": [context(parent) for parent in parents],
                "files": file_records(entries),
                "untracked": untracked,
                "conflicts": conflict_records(wc),
                "conflicted_bookmarks": [b.name for b in repo.bookmarks() if b.has_conflict],
            })
            return 0

        with _formatter(settings) as fmt:
            changes = _summary_spans(entries, to_ui_path)
            if changes:
                fmt.write("Working copy changes:\n")
                _write_lines(fmt, changes, "diff summary")
            if untracked:
                fmt.write("Untracked paths:\n")
                for shown in _collapsed_untracked(wc, untracked):
                    fmt.write(f"? {to_ui_path(shown.rstrip('/'))}"
                              f"{'/' if shown.endswith('/') else ''}", "diff", "untracked")
                    fmt.write("\n")
            if not changes and not untracked:
                fmt.write("The working copy has no changes.\n")

            fmt.write("Working copy  (@) : ")
            _write_lines(fmt, [summary(wc, True)])
            for parent in parents:
                fmt.write("Parent commit (@-): ")
                _write_lines(fmt, [summary(parent, False)])

            conflicts: list[list[tuple[str, str]]] = (
                _conflict_spans(wc, to_ui_path) if wc.has_conflict else [])
            if conflicts:
                # jj writes a warning's heading as its own span, so the word
                # `Warning:` is bright while the sentence is only bold.
                fmt.write("Warning: ", "warning", "heading")
                fmt.write("There are unresolved conflicts at these paths:",
                          "warning")
                fmt.sync()
                fmt.write("\n")
                _write_lines(fmt, conflicts)
            _write_conflicted_bookmarks(fmt, repo)
        return 0


def _collapsed_untracked(wc: pyjj.raw.Commit, untracked: list[str]) -> list[str]:
    """jj's `visit_collapsed_untracked_files`: a path, or its highest
    directory that `@` does not have, ending in `/`, once."""
    shown: list[str] = []
    for path in untracked:
        if shown and shown[-1].endswith("/") and path.startswith(shown[-1]):
            continue
        parts = path.split("/")[:-1]
        missing = next((prefix for prefix in ("/".join(parts[:n]) for n in range(1, len(parts) + 1))
                        if wc.file_kind(prefix) != "dir"), None)
        shown.append(f"{missing}/" if missing is not None else path)
    return shown


def _write_conflicted_bookmarks(fmt: Formatter, repo: pyjj.raw.ReadonlyRepo) -> None:
    """jj's closing warnings for conflicted local and remote bookmarks."""
    local = [pyjj.ref_names.symbol(b.name) for b in repo.bookmarks() if b.has_conflict]
    remote = [b.symbol for b in repo.remote_bookmarks() if b.has_conflict]
    for names, what, hint in (
        (local, "bookmarks", f"Use `{PROG} bookmark list` to see details. Use "
                             f"`{PROG} bookmark set <name> -r <rev>` to resolve."),
        (remote, "remote bookmarks", f"Use `{PROG} bookmark list` to see details. "
                                     "Resolve by fetching an updated bookmark from the remote."),
    ):
        if not names:
            continue
        fmt.write("Warning: ", "warning", "heading")
        fmt.write(f"These {what} have conflicts:", "warning")
        fmt.sync()
        fmt.write("\n")
        for name in names:
            fmt.write("  ")
            fmt.write(name, "bookmark")
            fmt.write("\n")
        fmt.write("Hint: ", "hint", "heading")
        fmt.write(hint, "hint")
        fmt.sync()
        fmt.write("\n")
