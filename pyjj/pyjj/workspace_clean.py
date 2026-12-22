"""What `pyjj workspace clean` decides, shared by the CLI and
`Repo.clean_workspaces`. jj has no such command.

`decide` judges one workspace and writes nothing. `keep_in_use` keeps a
directory some process uses. `apply` forgets and deletes what the
decisions chose. Each returns facts: the CLI words them, and `Repo`
hands them back.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

from . import workspaces

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pyjj_bindings import CommitId, ReadonlyRepo, Timestamp, UserSettings, Workspace


class Action(StrEnum):
    """What `clean` does with a workspace."""

    REMOVE = "remove"
    FORGET = "forget"
    KEEP = "keep"


class Reason(StrEnum):
    """Why `clean` chose its `Action`."""

    CURRENT = "current workspace"
    NO_RECORDED_PATH = "no recorded path"
    DIRECTORY_MISSING = "directory missing"
    HOLDS_REPOSITORY = "holds the repository"
    UNRECORDED_CHANGES = "unrecorded changes"
    REFUSED = "refused"
    ACTIVE = "active"
    MERGED = "merged"
    CHANGES_IN_TRUNK = "changes in trunk"
    IDLE = "idle"
    UNMERGED = "unmerged"
    IN_USE = "in use"
    NO_PROC = "no /proc"


@dataclass(frozen=True, slots=True)
class Process:
    """A process and the paths it uses: its working directory, its
    executable and its open files."""

    pid: int
    command: str
    paths: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    """What `clean` does with one workspace, and why."""

    name: str
    #: The workspace's directory, `None` when the store records none.
    path: Path | None
    action: Action
    reason: Reason
    #: The working-copy commit's committer time, for `ACTIVE` and `IDLE`.
    since: Timestamp | None = None
    #: jj's refusal, for `REFUSED`.
    message: str | None = None
    #: The process using the directory, for `IN_USE`.
    process: Process | None = None
    #: The bookmarks that name the work going away with the workspace:
    #: work `trunk()` lacks and no bookmark points at.
    archive: Mapping[str, CommitId] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """Whether `clean` could not judge the workspace, as opposed to
        judging that it stays."""
        return self.reason in (Reason.NO_RECORDED_PATH, Reason.REFUSED, Reason.NO_PROC)


def unmerged_revset(name: str) -> str:
    """Commits workspace `name` holds that `trunk()` lacks.

    The working-copy commit itself is left out while it is empty and
    undescribed: that is the state `workspace add` and `new` leave, and
    it carries nothing to lose.
    """
    wc = f"{json.dumps(name)}@"
    return f'(::{wc} ~ ::trunk()) ~ ({wc} & empty() & description(exact:""))'


def changes_in_trunk(repo: ReadonlyRepo, settings: UserSettings, name: str) -> bool:
    """Whether trunk() holds every change the workspace makes since it
    forked, as other commits: a squash- or rebase-merge. One tree merge,
    costing the paths the work changed, however many commits it spans."""
    trunk = repo.resolve_single(settings, "trunk()")
    if not trunk.parent_ids:
        return False
    wc = f"{json.dumps(name)}@"
    forks = repo.revset(settings, f"heads(::{wc} & ::trunk())")
    if len(forks) != 1:
        return False
    tip = repo.resolve_single(settings, wc)
    return repo.contains_changes(trunk, forks[0], tip)


def archive(repo: ReadonlyRepo, settings: UserSettings, name: str) -> dict[str, CommitId]:
    """An ``archive/<name>`` bookmark for the tip of what workspace `name`
    holds and `trunk()` lacks. The commits stay visible without one, but
    nothing says where they came from. A tip some bookmark already names
    gets none, and an older archive of the same name is left alone."""
    bookmarks = repo.bookmarks()
    taken = {b.name for b in bookmarks}
    named = {i for b in bookmarks for i in b.target_ids}
    marks: dict[str, CommitId] = {}
    for tip in repo.revset(settings, f"heads({unmerged_revset(name)})"):
        if tip.id in named:
            continue
        base = mark = f"archive/{name}"
        count = 1
        while mark in taken:
            count += 1
            mark = f"{base}-{count}"
        taken.add(mark)
        marks[mark] = tip.id
    return marks


def decide(repo: ReadonlyRepo, settings: UserSettings, workspace: Workspace, name: str,
           cutoff_millis: int | None, grace_millis: int) -> Decision:
    """What `clean` does with workspace `name`, seen from `workspace`.

    A working copy changed after `grace_millis` stays. One last changed
    before `cutoff_millis` goes, merged or not."""
    if name == workspace.workspace_name:
        return Decision(name, Path(workspace.workspace_root), Action.KEEP, Reason.CURRENT)
    recorded = workspace.workspace_path(name)
    if recorded is None:
        # Not the same as a missing directory: the store cannot say where
        # it is, and `workspace remove` refuses it for that reason.
        return Decision(name, None, Action.KEEP, Reason.NO_RECORDED_PATH)
    if not os.path.exists(recorded):
        return Decision(name, Path(recorded), Action.FORGET, Reason.DIRECTORY_MISSING,
                        archive=archive(repo, settings, name))
    path = Path(os.path.realpath(recorded))
    if workspaces.holds_repository(workspace, name):
        return Decision(name, path, Action.KEEP, Reason.HOLDS_REPOSITORY)
    try:
        other = workspaces.removal_target(settings, workspace, name).workspace
        if other.has_unrecorded_changes(settings):
            return Decision(name, path, Action.KEEP, Reason.UNRECORDED_CHANGES)
    except (workspaces.RemoveRefused, _bindings.JjError) as e:
        return Decision(name, path, Action.KEEP, Reason.REFUSED,
                        message=getattr(e, "message", str(e)))
    stamp = repo.get_commit(_bindings.CommitId(repo.view()[name])).committer.timestamp
    if stamp.millis_since_epoch > grace_millis:
        return Decision(name, path, Action.KEEP, Reason.ACTIVE, since=stamp)
    if not repo.revset(settings, unmerged_revset(name)):
        return Decision(name, path, Action.REMOVE, Reason.MERGED)
    if changes_in_trunk(repo, settings, name):
        return Decision(name, path, Action.REMOVE, Reason.CHANGES_IN_TRUNK)
    if cutoff_millis is not None and stamp.millis_since_epoch < cutoff_millis:
        return Decision(name, path, Action.REMOVE, Reason.IDLE, since=stamp,
                        archive=archive(repo, settings, name))
    return Decision(name, path, Action.KEEP, Reason.UNMERGED)


def decide_all(repo: ReadonlyRepo, settings: UserSettings, workspace: Workspace,
               cutoff_millis: int | None, grace_millis: int) -> list[Decision]:
    """`decide` for every workspace, by name, then `keep_in_use`."""
    decisions = [decide(repo, settings, workspace, name, cutoff_millis, grace_millis)
                 for name in sorted(repo.view())]
    return keep_in_use(decisions)


def processes() -> list[Process] | None:
    """Every readable process with the paths it is using. `None` where
    `/proc` is missing, since then nothing can be ruled out. Processes
    of other users are unreadable and so invisible here."""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    found: list[Process] = []
    me = os.getpid()
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        links = [entry / "cwd", entry / "exe"]
        with contextlib.suppress(OSError):
            links.extend((entry / "fd").iterdir())
        paths: list[Path] = []
        for link in links:
            with contextlib.suppress(OSError):  # exited, or not ours
                paths.append(Path(os.readlink(link)))
        if paths:
            command = ""
            with contextlib.suppress(OSError):
                command = (entry / "comm").read_text().strip()
            found.append(Process(int(entry.name), command, tuple(paths)))
    return found


def _user_of(root: Path, procs: list[Process]) -> Process | None:
    for process in procs:
        if any(path == root or root in path.parents for path in process.paths):
            return process
    return None


def keep_in_use(decisions: Sequence[Decision]) -> list[Decision]:
    """`decisions` with every removal of a directory some process uses
    turned into a keep. Forgetting a missing directory is never blocked.
    Reads `/proc` only when something would be removed."""
    if not any(d.action is Action.REMOVE for d in decisions):
        return list(decisions)
    procs = processes()
    guarded: list[Decision] = []
    for d in decisions:
        if d.action is not Action.REMOVE or d.path is None:
            guarded.append(d)
        elif procs is None:
            guarded.append(replace(d, action=Action.KEEP, reason=Reason.NO_PROC, since=None,
                                   archive={}))
        elif (user := _user_of(d.path, procs)) is not None:
            guarded.append(replace(d, action=Action.KEEP, reason=Reason.IN_USE, since=None,
                                   process=user, archive={}))
        else:
            guarded.append(d)
    return guarded


def apply(settings: UserSettings, workspace: Workspace,
          decisions: Sequence[Decision]) -> tuple[list[workspaces.Unlinked],
                                                  dict[Path, OSError | None]]:
    """Forget every workspace `decisions` removes or forgets, in one
    operation that also sets their archive bookmarks, then delete the
    removed directories. Returns the unlinked
    Git worktrees and each deleted directory with the error that kept it.

    Pass the decisions through `keep_in_use` once more just before: a
    process may have entered a directory since `decide_all`."""
    chosen = [d for d in decisions if d.action is not Action.KEEP]
    if not chosen:
        return [], {}
    names = [d.name for d in chosen]
    unlinked = workspaces.forget(workspace, settings, names,
                                 description=workspaces.removal_description(names),
                                 forget_store=True,
                                 bookmarks={mark: tip for d in chosen
                                            for mark, tip in d.archive.items()})
    roots = [d.path for d in chosen if d.action is Action.REMOVE and d.path is not None]
    return unlinked, workspaces.delete_roots(roots)
