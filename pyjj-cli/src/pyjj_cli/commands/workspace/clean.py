"""workspace subcommand: clean. pyjj's own; jj has no such command."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj.ref_names import symbol
from pyjj.workspace_clean import (
    Action,
    Decision,
    Reason,
    SettingError,
    apply,
    decide_all,
    keep_in_use,
    policy,
)

from ..common import (
    ConfigFailure,
    _format_timestamp,
    _workspace_path,
    check_working_copy_writable,
    settings_for,
)
from .remove import report_deleted
from .workspace_forget import report_unlinked

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


def wording(d: Decision) -> str:
    """The reason `clean` prints for `d`."""
    if d.reason is Reason.NO_RECORDED_PATH:
        return "no recorded path; use `workspace forget`"
    if d.reason is Reason.REFUSED:
        return d.message or "refused"
    if d.reason is Reason.ACTIVE and d.since is not None:
        return f"active since {_format_timestamp(d.since)}, within --grace"
    if d.reason is Reason.IDLE and d.since is not None:
        return f"idle since {_format_timestamp(d.since)}"
    if d.reason is Reason.IN_USE and d.process is not None:
        return f"in use by pid {d.process.pid} ({d.process.command})"
    if d.reason is Reason.NO_PROC:
        return "cannot tell whether it is in use (no /proc)"
    if d.reason is Reason.UNTRACKED_FILES:
        return f"{d.reason}: {', '.join(d.untracked)}"
    return str(d.reason)


def as_json(d: Decision) -> dict[str, object]:
    return {"name": d.name, "path": None if d.path is None else str(d.path),
            "action": d.action, "reason": wording(d),
            "archive": {mark: tip.hex() for mark, tip in d.archive.items()}}


def workspace_clean(args: argparse.Namespace) -> int:
    check_working_copy_writable(args)
    settings = settings_for(args)
    # No snapshot: the current workspace is never a candidate, and
    # nothing is written until --force.
    ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    repo = ws.load_at_head()
    try:
        keep = policy(settings, older_than=args.older_than, grace=args.grace,
                      untracked=args.untracked)
    except SettingError as e:
        raise ConfigFailure(e.message, causes=e.causes) from e
    decisions = decide_all(repo, settings, ws, keep)
    force = getattr(args, "force", False)
    if force:
        # A process may have entered since the first scan.
        decisions = keep_in_use(decisions)
    chosen = [d for d in decisions if d.action is not Action.KEEP]
    deleted: dict[Path, OSError | None] = {}
    if force and chosen:
        unlinked, deleted = apply(settings, ws, chosen)
        report_unlinked(unlinked)
    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "applied": force and bool(chosen),
            "workspaces": [as_json(d) for d in decisions],
            "failed": {str(root): str(error) for root, error in deleted.items() if error},
        }))
        return 0
    for d in decisions:
        if d.failed:
            print(f"Warning: Skipping workspace '{d.name}': {wording(d)}", file=sys.stderr)
        elif d.reason is Reason.UNTRACKED_FILES:
            print(f"Kept workspace {d.name} ({wording(d)}).", file=sys.stderr)
    if any(d.reason is Reason.UNTRACKED_FILES for d in decisions):
        print("Hint: Removing a workspace deletes the files jj does not have. Pass "
              "--untracked to remove those workspaces too.", file=sys.stderr)
    if not chosen:
        print("Nothing changed.", file=sys.stderr)
        return 0
    if not force:
        for d in chosen:
            where = "" if d.path is None else f" \"{d.path}\""
            print(f"Would {d.action} workspace {d.name}{where} ({wording(d)}).")
            for mark in d.archive:
                print(f"Would keep its unmerged work as bookmark {symbol(mark)}.")
        print("Hint: Pass --force to remove them.", file=sys.stderr)
        return 0
    for d in chosen:
        if d.action is Action.FORGET:
            print(f"Forgot workspace {d.name} ({wording(d)}).")
        for mark in d.archive:
            print(f"Kept the unmerged work of {d.name} as bookmark {symbol(mark)}.")
    report_deleted(deleted)
    return 0
