"""Which other workspaces of a repository a write reaches.

Workspaces share one view and one operation log, so a write in one can
move the commits another builds on, or take back what another did. The
refusals that name those workspaces ask here.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

from .ref_names import symbol

if TYPE_CHECKING:
    from pyjj_bindings import Operation, ReadonlyRepo, UserSettings


def building_on(repo: ReadonlyRepo, settings: UserSettings, commits: str,
                workspace: str) -> list[str]:
    """The workspaces beside `workspace` whose `@` descends from one of
    `commits`, a revset."""
    others = {name: commit for name, commit in repo.view().items() if name != workspace}
    if not others:
        return []
    held = {commit.id.hex() for commit in repo.revset(
        settings, f"({commits}):: & ({' | '.join(sorted(set(others.values())))})")}
    return sorted(symbol(name) for name, commit in others.items() if commit in held)


def operations_since(repo: ReadonlyRepo, target: Operation, workspace: str) -> dict[str, int]:
    """How many operations each other workspace wrote after `target`.
    Operations that belong to no workspace are nobody's."""
    mine = symbol(workspace)
    return dict(Counter(
        operation.workspace_name for operation in repo.operations_since(target)
        if operation.workspace_name is not None and operation.workspace_name != mine))


def check_restore(repo: ReadonlyRepo, target: Operation, workspace: str) -> None:
    """Refuse to restore `target` when that takes back what another
    workspace did since: jj's rule for `undo`, held for every operation
    a restore drops."""
    lost = operations_since(repo, target, workspace)
    if not lost:
        return
    total = sum(lost.values())
    raise _bindings.CrossWorkspaceError(
        f"Refusing to restore operation {target.id[:12]} because it would take back "
        f"{total} operation{'' if total == 1 else 's'} of other workspaces: "
        + ", ".join(f"{name} ({count})" for name, count in sorted(lost.items())))
