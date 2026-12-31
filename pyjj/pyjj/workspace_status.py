"""How a workspace stands: how far behind trunk, how old, and whose.

jj's `workspace list` shows where each workspace is and what its `@`
holds. A workspace nobody works in then looks like any other. `read`
adds what tells them apart, for the CLI and for scripts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import workspace_owner
from .fast_forward import trunk_bookmark
from .workspace_clean import head_time

if TYPE_CHECKING:
    from pyjj_bindings import ReadonlyRepo, Timestamp, UserSettings, Workspace

    from .workspace_owner import Owner


@dataclass(frozen=True, slots=True)
class Status:
    """`trunk` is the name of `trunk()` and `behind` how many of its
    commits the workspace lacks, both `None` in a repository without
    one. `changed` is the newer commit time of `@` and its parents."""

    trunk: str | None
    behind: int | None
    changed: Timestamp
    owner: Owner | None


def read(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings, name: str) -> Status:
    """The status of workspace `name` of `workspace`'s repository."""
    trunk = behind = None
    if repo.revset(settings, "trunk() ~ root()"):
        trunk = trunk_bookmark(settings) or "trunk()"
        behind = len(repo.revset(settings, f"::trunk() ~ ::{repo.view()[name]}"))
    root = workspace.workspace_path(name)
    return Status(trunk, behind, head_time(repo, name),
                  None if root is None else workspace_owner.read(Path(root)))


__all__ = ["Status", "read"]
