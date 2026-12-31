"""What jj does around every command: find the workspace, read its
config, take the working copy in, and, after a write, bring Git and the
files on disk in line.

`pyjj.session` and the command line both run these steps, so a script and
a command leave a repository in the same state. Each function names the
jj function it stands for, all of them in `cli/src/cli_util.rs`.

The steps say what they did through `Events`. A library caller gets the
problems as log records; the command line words every step as jj does.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pyjj_bindings as _bindings

from . import extensions, workspace_owner
from .errors import PyjjError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pyjj_bindings import (
        CheckoutStats,
        Commit,
        CommitId,
        GitExportStats,
        GitImportStats,
        ReadonlyRepo,
        SnapshotStats,
        Transaction,
        UserSettings,
        Workspace,
    )

    #: Adds a caller's own layers to settings: called with no workspace
    #: before one is found, then with it.
    Layers = Callable[[UserSettings, Workspace | None], UserSettings]

_log = logging.getLogger("pyjj")

#: Config, pyjj's own: this workspace mirrors a revision, and no command
#: writes from it. Set it in the workspace: ``config set --workspace``.
READ_ONLY: Final = "pyjj.read-only"


class ReadOnlyWorkspace(PyjjError):
    """A write from a workspace `pyjj.read-only` marks. Nothing was
    written."""


class Events:
    """What the steps did, one method an event, in the order they happen.

    This one logs what a caller should hear about and drops the rest.
    """

    #: The command line to record on the operations written.
    command: str | None = None
    #: False leaves each operation out of the operation log, as
    #: `--no-integrate-operation` does.
    integrate: bool = True
    #: False leaves the files on disk and Git's refs alone, as
    #: `--ignore-working-copy` does.
    update_working_copy: bool = True

    def operations_merged(self, rebased: int) -> None:
        """Concurrent operations became one, rebasing `rebased` commits."""

    def recovered(self, checked_out: CommitId | None) -> None:
        """A stale working copy was updated to `checked_out`."""
        if checked_out is not None:
            _log.warning("the working copy was stale; updated it to %s",
                         checked_out.hex()[:12])

    def left_unrecorded(self) -> None:
        """A read-only workspace has changes on disk, left out of `@`."""
        _log.warning("this workspace is read-only, and has changes on disk "
                     "that are not in @")

    def snapshotted(self, stats: SnapshotStats, repo: ReadonlyRepo) -> None:
        """The working copy went into `@`; `repo` is the result."""
        for path, reason in sorted(stats.refused.items()):
            _log.warning("refused to snapshot %s: %s", path, reason)

    def git_imported(self, stats: GitImportStats) -> None:
        """Git's refs came in. Called with empty stats too."""
        for name in stats.failed_ref_names:
            _log.warning("failed to import the Git ref %s", name)

    def git_import_written(self, rebased: int) -> None:
        """The import changed something, and is about to be written."""

    def git_import_done(self) -> None:
        """That operation is written."""

    def advanced(self) -> None:
        """`@` became immutable, so a new commit is on top of it."""
        _log.warning("the working-copy commit became immutable; "
                     "a new commit is on top of it")

    def git_head_reset(self, failure: str | None) -> None:
        if failure is not None:
            _log.warning("%s", failure)

    def git_exported(self, stats: GitExportStats) -> None:
        for symbol, reason in (*stats.failed_bookmarks, *stats.failed_tags):
            _log.warning("failed to export %s to Git: %s", symbol, reason)

    def checked_out(self, repo: ReadonlyRepo, commit: Commit, stats: CheckoutStats) -> None:
        """The files on disk now follow `commit`, the new `@`."""
        if stats.skipped_files:
            _log.warning("%d files were not updated on disk: they conflict "
                         "with changes there", stats.skipped_files)

    def written(self, old: ReadonlyRepo, new: ReadonlyRepo) -> None:
        """The operation is written and the working copy follows it."""


def workspace_dir(path: str) -> str:
    """The workspace around `path` (`find_workspace_dir`): a command works
    anywhere inside one, not only at its root. `path` itself when there is
    none, for the load to fail on."""
    start = Path(path).resolve()
    for candidate in (start, *start.parents):
        if (candidate / ".jj").is_dir():
            return str(candidate)
    return str(start)


def with_identity(settings: UserSettings, workspace: Workspace | None) -> UserSettings:
    """The `Layers` of a caller with no command line: only what the
    identity hooks answer. No answer leaves the settings alone, since a
    rebuild restarts the change-id sequence."""
    identity = extensions.identity_config(settings, workspace) if workspace else []
    return settings.with_command_args(identity) if identity else settings


def settings_at(root: str, layers: Layers = with_identity) -> UserSettings:
    """Settings with the repo and workspace config of the workspace at
    `root`; the load's own error when there is no workspace.

    Built twice on purpose, as jj does. That config lives under the
    user's config directory behind an id the repository holds, so
    finding it takes a loaded workspace. Load the workspace again with
    the result: it keeps the settings it is loaded with.
    """
    probe = _bindings.Workspace.load(layers(_bindings.UserSettings(), None), root)
    return layers(_bindings.UserSettings.for_repo(probe.repo_path, probe.workspace_root), probe)


def settings_or_user(root: str, layers: Layers = with_identity) -> UserSettings:
    """`settings_at`, or the user's own config where there is no workspace."""
    try:
        return settings_at(root, layers)
    except _bindings.JjError:
        return layers(_bindings.UserSettings(), None)


def is_read_only(settings: UserSettings) -> bool:
    return settings.get_bool(READ_ONLY) is True


def refuse_read_only(settings: UserSettings) -> None:
    """Every write asks this first. `settings` are the ones of the
    workspace the write runs in."""
    if is_read_only(settings):
        raise ReadOnlyWorkspace(
            f"This workspace is read-only (`{READ_ONLY}`).",
            hints=["Work in a workspace of your own: `pyjj workspace add <path>`."])


def snapshot(
    workspace: Workspace, settings: UserSettings, events: Events, *, at: str | None = None,
) -> tuple[ReadonlyRepo, SnapshotStats | None]:
    """The steps before a command (`workspace_helper`): merge concurrent
    operations, load the repository, recover a stale working copy where
    `snapshot.auto-update-stale` asks for it, take the working copy in,
    then what `git` did to branches and tags.

    `at` loads that operation instead of merging the heads: `"@"` refuses
    several. A read-only workspace is only loaded: no stats, and nothing
    comes in from disk or from Git.
    """
    if is_read_only(settings):
        repo = (load_head(workspace, events) if at is None
                else workspace.load_at_operation(at))
        if workspace.has_unrecorded_changes(settings):
            events.left_unrecorded()
        return repo, None
    # lock_git_import_export: from the load to the end of the snapshot
    with workspace.git_import_export_lock():
        repo = (load_head(workspace, events) if at is None
                else workspace.load_at_operation(at))
        if (settings.get_bool("snapshot.auto-update-stale")
                and workspace.freshness(repo) != "fresh"):
            events.recovered(workspace.recover_stale(settings, events.command)[1])
        repo, stats = workspace.snapshot(settings, events.command, integrate=events.integrate)
        events.snapshotted(stats, repo)
        if workspace.is_colocated():
            repo = _import_export_git_refs(workspace, settings, repo, events)
    return repo, stats


def load_head(workspace: Workspace, events: Events) -> ReadonlyRepo:
    """`resolve_op_heads`: the head, after merging concurrent ones."""
    rebased = workspace.reconcile_operations(events.command)
    if rebased is not None:
        events.operations_merged(rebased)
    return workspace.load_at_head()


def _import_export_git_refs(workspace: Workspace, settings: UserSettings,
                            repo: ReadonlyRepo, events: Events) -> ReadonlyRepo:
    """`import_export_git_refs`: what `git` did to branches and tags since
    the last command comes in, and refs jj moved without exporting go
    out."""
    tx = repo.start_transaction(settings, events.command)
    try:
        events.git_imported(tx.git_import_refs())
        if not tx.has_changes():
            _export_git_refs(tx, workspace, events)
            return tx.commit("export git refs") if tx.has_changes() else repo
        events.git_import_written(tx.rebase_descendants())
        repo = _write_locked(tx, "import git refs", settings, workspace, repo, events)
    finally:
        # An error's traceback keeps this frame, and the transaction may
        # be freed only on the thread that made it.
        del tx
    events.git_import_done()
    return repo


def write(tx: Transaction, description: str, settings: UserSettings, workspace: Workspace,
          base: ReadonlyRepo, events: Events) -> ReadonlyRepo:
    """The steps that end a write (`finish_transaction_locked`): keep `@`
    mutable, export to Git, commit, and update the files on disk when `@`
    moved. Rebase the descendants first.

    An error after the commit carries a note that the operation exists.
    """
    with workspace.git_import_export_lock():
        return _write_locked(tx, description, settings, workspace, base, events)


def _write_locked(tx: Transaction, description: str, settings: UserSettings,
                  workspace: Workspace, base: ReadonlyRepo, events: Events) -> ReadonlyRepo:
    if _advance_if_immutable(tx, settings, workspace, base):
        events.advanced()
    _export_git_refs(tx, workspace, events)
    new = tx.commit(description, integrate=events.integrate)
    workspace_owner.record(Path(workspace.workspace_root))
    try:
        _check_out_if_moved(settings, workspace, base, events)
    except _bindings.JjError as e:
        e.add_note(f"{description}: the operation was written, but the working copy "
                   "on disk was not updated. Run `pyjj workspace update-stale`.")
        raise
    events.written(base, new)
    return new


def _advance_if_immutable(tx: Transaction, settings: UserSettings, workspace: Workspace,
                          base: ReadonlyRepo) -> bool:
    """Put a new commit on `@` when the write made it immutable, by a tag
    on it for one. A revset that does not resolve is ignored, as in jj:
    the next snapshot keeps the working copy mutable anyway."""
    try:
        at = tx.revset(settings, "@ & immutable()")
    except _bindings.JjError:
        return False
    if not at:
        return False
    child = tx.new_commit(settings, [at[0]]).write(base)
    tx.set_wc_commit(workspace.workspace_name, child.id)
    return True


def _export_git_refs(tx: Transaction, workspace: Workspace, events: Events) -> None:
    """Reset HEAD to `@`'s first parent, then export bookmarks and tags,
    in a workspace Git shares (`working_copy_shared_with_git`). Without it
    `<name>@git` stays on the commit a bookmark left."""
    if not events.update_working_copy or not workspace.is_colocated():
        return
    events.git_head_reset(tx.git_reset_head(workspace.workspace_name, workspace.workspace_root))
    events.git_exported(tx.git_export_refs())


def _check_out_if_moved(settings: UserSettings, workspace: Workspace, base: ReadonlyRepo,
                        events: Events) -> None:
    """Without it the next snapshot takes the old files into the new `@`."""
    if not events.update_working_copy:
        return
    # A `Workspace` keeps the working-copy state it was loaded with.
    fresh = _bindings.Workspace.load(settings, workspace.workspace_root)
    repo = fresh.load_at_head()
    now = repo.view().get(fresh.workspace_name)
    if now is None or now == base.view().get(workspace.workspace_name):
        return
    commit = repo.get_commit(_bindings.CommitId(now))
    events.checked_out(repo, commit, fresh.check_out(repo, commit))
