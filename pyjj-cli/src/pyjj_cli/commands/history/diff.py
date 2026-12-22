"""history subcommand: diff."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import (
    CommandError,
    _cli_fileset,
    _diff_base,
    _parent_commits,
    _print_diff,
    _resolve_one,
    _warn_unmatched_paths,
    _wc_commit,
    diff_record,
    read_repo,
)

if TYPE_CHECKING:
    import argparse

def diff(args: argparse.Namespace) -> int:
    """`jj diff` — compare file contents between revisions."""
    with read_repo(args) as (settings, ws, repo):
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None))
        # Determine from/to commits
        if getattr(args, "revisions", None) is not None:
            # -r mode: aggregate diff across revset (like jj diff -r B::D = from first parent to last)
            # jj's rule: the roots' parents outside the set, merged, to
            # the heads merged.
            union = f"({args.revisions})"
            roots = repo.revset(settings, f"roots({union})")
            if not roots:
                if (found := report.current()) is not None:
                    found.update({"files": [], "diff": ""})
                return 0
            # jj's `check_diff_revset_has_no_gaps`: the diff of a set
            # with a hole in it is not defined.
            gaps = repo.revset(settings, f"(roots({union})..heads({union})) ~ {union}")
            if gaps:
                raise CommandError(
                    "Cannot diff revsets with gaps in.\n"
                    f"Hint: Revision {gaps[0].id.hex()[:12]} would need to be in the set.")
            heads = repo.revset(settings, f"heads({union})")
            parents = list({p.id.hex(): p for root in roots
                            for p in _parent_commits(repo, root)}.values())
            base = pyjj.raw.MergedTree(repo, parents)
            target = heads[0] if len(heads) == 1 else pyjj.raw.MergedTree(repo, heads)
        else:
            from_rev = getattr(args, "from_", None)
            to_rev = getattr(args, "to", None)
            if from_rev is not None or to_rev is not None:
                base = _resolve_one(repo, settings, from_rev) if from_rev else _wc_commit(repo, ws)
                target = _resolve_one(repo, settings, to_rev) if to_rev else _wc_commit(repo, ws)
            else:
                # Default -r @
                target = _wc_commit(repo, ws)
                base = _diff_base(repo, settings, target)
        found = report.current()
        if found is not None:
            found.update(diff_record(args, ws, settings, base, target, paths or None))
        else:
            _print_diff(args, ws, settings, base, target, paths or None)
        # jj warns after the diff, not before it.
        _warn_unmatched_paths(ws, paths, [base, target])
        return 0
