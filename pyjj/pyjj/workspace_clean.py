"""What `pyjj workspace clean` decides, shared by the CLI and
`Repo.clean_workspaces`. jj has no such command.

`policy` reads what to keep from the arguments and the config. `decide`
judges one workspace by it and writes nothing. `keep_in_use` keeps a
directory some process uses. `apply` forgets and deletes what the
decisions chose. Each returns facts: the CLI words them, and `Repo`
hands them back.
"""

from __future__ import annotations

import contextlib
import filecmp
import itertools
import json
import os
import re
import stat
import time
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pathspec
import pyjj_bindings as _bindings

from . import workspaces
from .errors import PyjjError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from pyjj_bindings import CommitId, ReadonlyRepo, Timestamp, UserSettings, Workspace


#: How long `clean` keeps a workspace after its last commit: a duration
#: such as ``7d``. ``--grace`` overrides it.
GRACE_KEY: Final = "pyjj.workspace-clean.grace"
DEFAULT_GRACE: Final = timedelta(days=7)

#: More patterns for untracked files that are rebuilt, in `.gitignore`
#: syntax, on top of `REBUILDABLE`.
REBUILDABLE_KEY: Final = "pyjj.workspace-clean.rebuildable"

#: Untracked files tools make again. A directory with a valid
#: `CACHEDIR.TAG` (cargo, ruff, mypy, pytest) needs no entry, and neither
#: does a link into the Nix store.
REBUILDABLE: Final = (
    "__pycache__/", "*.egg-info/", ".direnv/", ".hypothesis/", ".venv/", "node_modules/",
    ".coverage", "coverage.xml", "coverage.lcov",
)

#: https://bford.info/cachedir/
_CACHEDIR_SIGNATURE: Final = b"Signature: 8a477f597d28d172789f06886806bc55"

#: Untracked files a decision names. The walk stops there, so a large
#: directory costs nothing.
_NAMED: Final = 4

_UNIT_SECONDS: Final = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DURATION_PART: Final = re.compile(r"(\d+)([smhdw])")


def parse_duration(text: str) -> timedelta:
    """`30d`, `2w`, `1w3d12h`: whole numbers, each with one of s m h d w.
    Raises `ValueError` for anything else."""
    parts: list[tuple[str, str]] = _DURATION_PART.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"invalid duration {text!r} (expected e.g. 30d, 2w, 1d12h)")
    return timedelta(seconds=sum(int(n) * _UNIT_SECONDS[u] for n, u in parts))


class SettingError(PyjjError):
    """A `pyjj.workspace-clean` key holds something `clean` cannot use."""


@dataclass(frozen=True, slots=True)
class Policy:
    """What `clean` keeps."""

    #: A workspace whose head is newer stays.
    grace_millis: int
    #: One whose head is older goes, merged or not. `None` keeps
    #: unmerged work whatever its age.
    cutoff_millis: int | None
    #: Remove workspaces holding untracked files too.
    untracked: bool
    #: The untracked files that keep no workspace.
    rebuildable: pathspec.GitIgnoreSpec


def policy(settings: UserSettings, *, older_than: timedelta | None = None,
           grace: timedelta | None = None, untracked: bool = False) -> Policy:
    """The policy these arguments and `settings` ask for.

    Without `grace` the config decides, but never longer than
    `older_than`, which would otherwise select nothing until the
    grace ran out. Raises `SettingError`."""
    if grace is None:
        configured = settings.get_string(GRACE_KEY)
        try:
            grace = DEFAULT_GRACE if configured is None else parse_duration(configured)
        except ValueError as e:
            raise SettingError(f"Invalid value for `{GRACE_KEY}`", causes=[str(e)]) from e
        if older_than is not None:
            grace = min(grace, older_than)
    try:
        rebuildable = pathspec.GitIgnoreSpec.from_lines(
            [*REBUILDABLE, *(settings.get_string_list(REBUILDABLE_KEY) or ())])
    except ValueError as e:
        raise SettingError(f"Invalid value for `{REBUILDABLE_KEY}`", causes=[str(e)]) from e
    now = time.time()
    return Policy(
        grace_millis=int((now - grace.total_seconds()) * 1000),
        cutoff_millis=(None if older_than is None
                       else int((now - older_than.total_seconds()) * 1000)),
        untracked=untracked, rebuildable=rebuildable)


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
    UNTRACKED_FILES = "untracked files"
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
    #: The head's time, for `ACTIVE` and `IDLE`; see `head_time`.
    since: Timestamp | None = None
    #: jj's refusal, for `REFUSED`.
    message: str | None = None
    #: The process using the directory, for `IN_USE`.
    process: Process | None = None
    #: Some of the files jj does not have, for `UNTRACKED_FILES`.
    untracked: tuple[str, ...] = ()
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


def head_time(repo: ReadonlyRepo, name: str) -> Timestamp:
    """The newer committer time of workspace `name`'s `@` and its parents.
    An empty `@` can be days older than the work committed under it."""
    head = repo.get_commit(_bindings.CommitId(repo.view()[name]))
    return max((c.committer.timestamp
                for c in (head, *(repo.get_commit(i) for i in head.parent_ids))),
               key=lambda stamp: stamp.millis_since_epoch)


def _is_cache(directory: Path) -> bool:
    try:
        with (directory / "CACHEDIR.TAG").open("rb") as tag:
            return tag.read(len(_CACHEDIR_SIGNATURE)) == _CACHEDIR_SIGNATURE
    except OSError:
        return False


def _loses_nothing(path: Path, twin: Path) -> bool:
    """Whether deleting `path` loses no content: a link into the Nix
    store, a socket or a pipe, or the same file as `twin`."""
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = os.readlink(path)
            return target.startswith("/nix/store/") or (
                twin.is_symlink() and os.readlink(twin) == target)
        if not stat.S_ISREG(mode):
            return True
        return (twin.is_file() and not twin.is_symlink()
                and filecmp.cmp(path, twin, shallow=False))
    except OSError:
        return False


def untracked_files(workspace: Workspace, main: Path,
                    rebuildable: pathspec.GitIgnoreSpec) -> Iterator[str]:
    """The files under `workspace` that only its directory holds, as
    paths relative to it: jj does not have them, `main` holds no
    identical one, and nothing rebuilds them. A directory that cannot be
    read is listed itself, with a trailing ``/``."""
    root = Path(workspace.workspace_root)
    tracked = set(workspace.tracked_files())
    unreadable: list[str] = []

    def refused(error: OSError) -> None:
        unreadable.append(f"{Path(error.filename).relative_to(root).as_posix()}/")

    for top, dirs, files in os.walk(root, onerror=refused):
        here = Path(top).relative_to(root)
        links = [name for name in dirs if Path(top, name).is_symlink()]
        kept = []
        for name in sorted(set(dirs).difference(links)):
            rel = (here / name).as_posix()
            if rel in (".jj", ".git") or rebuildable.match_file(f"{rel}/"):
                continue
            if not _is_cache(root / rel):
                kept.append(name)
        dirs[:] = kept
        for name in sorted([*files, *links]):
            rel = (here / name).as_posix()
            if (rel == ".git" or rel in tracked or rebuildable.match_file(rel)
                    or _loses_nothing(root / rel, main / rel)):
                continue
            yield rel
    yield from unreadable


def decide(repo: ReadonlyRepo, settings: UserSettings, workspace: Workspace, name: str,
           policy: Policy) -> Decision:
    """What `clean` does with workspace `name`, seen from `workspace`."""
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
    stamp = head_time(repo, name)
    if stamp.millis_since_epoch > policy.grace_millis:
        return Decision(name, path, Action.KEEP, Reason.ACTIVE, since=stamp)
    if not repo.revset(settings, unmerged_revset(name)):
        chosen = Decision(name, path, Action.REMOVE, Reason.MERGED)
    elif changes_in_trunk(repo, settings, name):
        chosen = Decision(name, path, Action.REMOVE, Reason.CHANGES_IN_TRUNK)
    elif policy.cutoff_millis is not None and stamp.millis_since_epoch < policy.cutoff_millis:
        chosen = Decision(name, path, Action.REMOVE, Reason.IDLE, since=stamp,
                          archive=archive(repo, settings, name))
    else:
        return Decision(name, path, Action.KEEP, Reason.UNMERGED)
    if not policy.untracked:
        # `<main>/.jj/repo`
        main = Path(os.path.realpath(workspace.repo_path)).parents[1]
        found = tuple(itertools.islice(
            untracked_files(other, main, policy.rebuildable), _NAMED))
        if found:
            return Decision(name, path, Action.KEEP, Reason.UNTRACKED_FILES, untracked=found)
    return chosen


def decide_all(repo: ReadonlyRepo, settings: UserSettings, workspace: Workspace,
               policy: Policy) -> list[Decision]:
    """`decide` for every workspace, by name, then `keep_in_use`."""
    decisions = [decide(repo, settings, workspace, name, policy)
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
