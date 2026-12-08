"""What `jj workspace add` decides, shared by `pyjj workspace add` and
`Repo.add_workspace`.

`add` makes the workspace, ignores `.jj` in a Git worktree and copies
what `.wscopy` names. It returns facts and prints nothing: the CLI
words them as jj does, and `Repo` hands them back as values. Neither
runs the ``workspace_added`` hooks here, because each reports a hook's
refusal its own way.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import pyjj_bindings as _bindings

from . import wscopy
from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyjj_bindings import CommitId, ReadonlyRepo, UserSettings, Workspace

#: `revsets.workspace-add`'s default in jj's bundled config.
DEFAULT_PARENTS: Final = "heads(::@ & immutable())"

#: What a new workspace's sparse patterns start as: the adding
#: workspace's own (`copy`), the whole repository (`full`), or nothing
#: (`empty`). jj's ``--sparse-patterns``.
SparseChoice = Literal["copy", "full", "empty"]


class NoDefaultParents(PyjjError):
    """`revsets.workspace-add` named no commit, or jj could not
    evaluate it. The message is jj's."""


@dataclass(frozen=True, slots=True)
class Added:
    """A workspace `add` made."""

    workspace: Workspace
    repo: ReadonlyRepo
    #: Whether a Git worktree backs it.
    colocated: bool
    #: Its working copy does not sit on the adding workspace's `@`'s
    #: parents, because `revsets.workspace-add` named others.
    moved_off_wc_parents: bool
    #: What `.wscopy` copied, relative, a directory with a trailing `/`.
    copied: tuple[str, ...]
    #: Why `.jj/.gitignore` could not be written, if it could not.
    gitignore_error: OSError | None


def default_parents(repo: ReadonlyRepo, settings: UserSettings) -> list[CommitId]:
    """`revsets.workspace-add`, resolved the way jj's
    `resolve_some_revsets` does: an empty set raises `NoDefaultParents`,
    and so does a revset jj cannot evaluate."""
    expression = settings.get_string("revsets.workspace-add") or DEFAULT_PARENTS
    try:
        commits = repo.revset(settings, expression)
    except _bindings.JjError as e:
        raise NoDefaultParents(getattr(e, "message", str(e))) from e
    if not commits:
        raise NoDefaultParents(f"Revset `{expression}` didn't resolve to any revisions")
    return [c.id for c in commits]


def should_colocate(workspace: Workspace, settings: UserSettings, colocate: bool | None) -> bool:
    """Whether a new workspace gets a Git worktree, as
    `cli/src/commands/workspace/add.rs` decides: `colocate` forces the
    answer, and `None` follows the adding workspace when `git.colocate`
    (default true) allows it."""
    if colocate is not None:
        return colocate
    if not workspace.is_colocated():
        return False
    return settings.get_bool("git.colocate") is not False


def sparse_patterns(sparse: SparseChoice | Sequence[str]) -> list[str] | None:
    """The binding's spelling of `sparse`: `None` copies, `[""]` is
    everything, and a sequence of paths is taken as given."""
    if sparse == "copy":
        return None
    if sparse == "full":
        return [""]
    if sparse == "empty":
        return []
    if isinstance(sparse, str):
        raise ValueError(f"sparse is 'copy', 'full', 'empty' or a list of paths, not {sparse!r}")
    return list(sparse)


def ignore_jj_dir(workspace: Workspace) -> None:
    """Keep a colocated Git worktree from tracking jj's own files, as
    `cli/src/commands/git/mod.rs::maybe_add_gitignore` does. Raises
    `OSError` when the file cannot be written."""
    if workspace.is_colocated():
        Path(workspace.workspace_root, ".jj", ".gitignore").write_text("/*\n")


def add(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings,
        destination: Path, *,
        name: str | None = None, revision_ids: Sequence[CommitId] | None = None,
        description: str | None = None,
        sparse: SparseChoice | Sequence[str] = "copy",
        colocate: bool | None = None, copy_files: bool = True) -> Added:
    """`jj workspace add`: a second working copy at `destination` on
    `workspace`'s repository.

    `repo` is `workspace`'s, and resolves `revsets.workspace-add` when
    `revision_ids` is `None`. `copy_files` copies what the adding
    workspace's `.wscopy` names.
    """
    moved = False
    if revision_ids is None:
        revision_ids = default_parents(repo, settings)
        wc_hex = repo.view().get(workspace.workspace_name)
        if wc_hex is not None:
            wc_parents = repo.get_commit(_bindings.CommitId(wc_hex)).parent_ids
            moved = sorted(i.hex() for i in revision_ids) != sorted(i.hex() for i in wc_parents)
    colocated = should_colocate(workspace, settings, colocate)
    new_ws, new_repo = workspace.add_workspace(
        settings, str(destination), name=name, revision_ids=list(revision_ids),
        description=description, sparse_patterns=sparse_patterns(sparse),
        colocate=colocated)
    error = None
    try:
        ignore_jj_dir(new_ws)
    except OSError as e:
        error = e
    copied: list[str] = []
    if copy_files:
        copied = wscopy.copy(Path(workspace.workspace_root), Path(new_ws.workspace_root))
    return Added(new_ws, new_repo, colocated, moved, tuple(copied), error)
