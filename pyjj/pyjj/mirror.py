"""Client-side mirrors: every push to a remote also reaches its copies.

Config ``pyjj.mirrors.<remote>`` names one Git URL or a list. `sync`
makes each hold the branches and tags the remote itself holds, read from
the remote and not from this repository's last fetch, so a stale clone
moves nothing backwards. It compares states and replays no push: the
first run fills an empty mirror, and any run catches up on one that was
unreachable.

A mirror is a URL and not a jj remote, so it adds no ``main@mirror`` to
the repository. What `sync` reads and wrote stays in Git refs that jj
does not import:

- ``refs/pyjj/mirror-source/<remote>/``: what the remote held;
- ``refs/pyjj/mirror/<id of the URL>/``: what this repository put on
  the mirror. A ref the mirror holds at any other commit moved there on
  its own, for example by the mirror's CI, and `sync` leaves it alone.
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import re
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from .errors import PyjjError
from .push import configured_remotes, git_argv
from .ref_names import symbol

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from pyjj_bindings import ReadonlyRepo, UserSettings, Workspace

CONFIG: Final = "pyjj.mirrors"

#: How long a mirror may take to list its refs. A host that is down
#: would otherwise hold every push for ssh's own two minutes.
PROBE_SECONDS: Final = 30.0

#: Refs in one `git push`: each takes two arguments, and a command line
#: has a limit.
_BATCH: Final = 500

_KINDS: Final = ("heads", "tags")

_log = logging.getLogger("pyjj")


@dataclass(frozen=True, slots=True)
class MirrorUpdate:
    """One Git ref that moves on the mirror. The ids are hex, and `None`
    where the ref is absent."""

    ref: str
    before: str | None
    after: str | None


@dataclass(frozen=True, slots=True)
class Mirrored:
    """What `sync` did to one mirror of `source`.

    `updates` landed, or would in a dry run. `rejected` pairs an update
    with the mirror's reason. `kept` moved on the mirror on its own, so
    it was left alone. `error` says why the mirror was not reached; the
    next sync does what this one could not.
    """

    source: str
    url: str
    updates: tuple[MirrorUpdate, ...] = ()
    rejected: tuple[tuple[MirrorUpdate, str], ...] = ()
    kept: tuple[MirrorUpdate, ...] = ()
    error: str | None = None
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and not self.rejected


@dataclass(frozen=True, slots=True)
class _Planned:
    updates: tuple[MirrorUpdate, ...]
    kept: tuple[MirrorUpdate, ...]
    #: Refs the mirror already holds as the source does.
    same: Mapping[str, str]
    #: Records of refs that are gone from the source and not ours to delete.
    forgotten: tuple[str, ...]


class _GitFailed(PyjjError):
    pass


def redact(text: str) -> str:
    """`text` without the credentials an HTTP URL may carry."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1***@", text)


def urls(repo: ReadonlyRepo, settings: UserSettings, source: str) -> list[str]:
    """The Git URLs `source` is mirrored to.

    A mirror that is also a jj remote is refused: git records a push to
    it as that remote's branches, jj imports them untracked, and an
    untracked remote bookmark makes its commits immutable.
    """
    quoted = source.replace("\\", "\\\\").replace('"', '\\"')
    named = configured_remotes(settings, f'{CONFIG}."{quoted}"') or []
    for name, *addresses in repo.git_remote_urls():
        if any(target == name or target in addresses for target in named):
            raise PyjjError(
                f"{CONFIG}.{source} names the Git remote {symbol(name)}",
                hints=["A mirror is a URL that is not a remote of this repository."
                       if name == source else
                       f"Set it to a URL, and run `jj git remote remove {symbol(name)}`."])
    return list(dict.fromkeys(named))


def sources(repo: ReadonlyRepo, settings: UserSettings) -> list[str]:
    """The remotes that have a mirror."""
    return [name for name in repo.git_remotes() if urls(repo, settings, name)]


def sync(workspace: Workspace, repo: ReadonlyRepo, settings: UserSettings, source: str, *,
         known: Collection[str] = (), force: bool = False,
         dry_run: bool = False) -> tuple[Mirrored, ...]:
    """Make every mirror of `source` hold its branches and tags.

    A ref on the mirror moves when it is absent, when this repository put
    it where it is, when its commit is one `source` held (`known`, as
    hex), or when the move is a fast-forward. Any other is `kept`, unless
    `force`. A ref leaves the mirror only when `source` dropped it and
    this repository put it there: a branch the mirror's own CI made stays.

    A mirror that fails is reported in its `Mirrored`, and raises nothing.
    """
    targets = urls(repo, settings, source)
    if not targets:
        return ()
    git = _Git(git_argv(workspace), Path(workspace.workspace_root))
    fetch_url = next(url for name, url, _push in repo.git_remote_urls() if name == source)
    # Two pushes at once would each read the other's half-done state.
    with (_locked(Path(workspace.repo_path) / "pyjj-mirror.lock"),
          ThreadPoolExecutor(max_workers=len(targets) + 1) as pool):
        prefix = f"refs/pyjj/mirror-source/{source}/"
        previous = git.refs(prefix)
        reading = pool.submit(git.read_source, fetch_url, prefix)
        listing = [(url, pool.submit(git.list_mirror, url)) for url in targets]
        done = []
        for url, listed in listing:
            try:
                held = reading.result()
                mirror = listed.result()
                done.append(_sync_one(git, source, url, held, mirror,
                                      known={*known}, previous=previous,
                                      force=force, dry_run=dry_run))
            except _GitFailed as e:
                done.append(Mirrored(source, redact(url), error=e.message, dry_run=dry_run))
        return tuple(done)


def log_failures(results: Iterable[Mirrored]) -> None:
    """Warn on the `pyjj` logger, for a caller with no terminal."""
    for result in results:
        if result.error is not None:
            _log.warning("could not mirror %s to %s: %s", result.source, result.url, result.error)
        for update, reason in result.rejected:
            _log.warning("mirror %s rejected %s: %s", result.url, update.ref, reason)
        for update in result.kept:
            _log.warning("mirror %s moved %s on its own; left alone", result.url, update.ref)


def _sync_one(git: _Git, source: str, url: str, held: Mapping[str, str],
              mirror: Mapping[str, str], *, known: set[str], previous: Mapping[str, str],
              force: bool, dry_run: bool) -> Mirrored:
    prefix = f"refs/pyjj/mirror/{hashlib.sha256(url.encode()).hexdigest()[:16]}/"
    recorded = git.refs(prefix)

    def ours(ref: str, there: str) -> bool:
        return (force or there in known or there in (recorded.get(ref), previous.get(ref))
                or git.is_ancestor(there, held[ref]))

    planned = _plan(held, mirror, recorded, ours)
    if dry_run:
        return Mirrored(source, redact(url), planned.updates, kept=planned.kept, dry_run=True)
    refused = git.push(url, planned.updates)
    landed = tuple(update for update in planned.updates if update.ref not in refused)
    now = {**planned.same, **{update.ref: update.after for update in landed}}
    git.record(prefix, {**now, **dict.fromkeys(planned.forgotten)}, recorded)
    return Mirrored(source, redact(url), landed,
                    tuple((update, refused[update.ref]) for update in planned.updates
                          if update.ref in refused), planned.kept)


def _plan(held: Mapping[str, str], mirror: Mapping[str, str], recorded: Mapping[str, str],
          ours: Callable[[str, str], bool]) -> _Planned:
    """What moves on a mirror that holds `mirror`, for it to hold `held`."""
    deletes: list[MirrorUpdate] = []
    moves: list[MirrorUpdate] = []
    kept: list[MirrorUpdate] = []
    forgotten: list[str] = []
    for ref, was in recorded.items():
        if ref in held:
            continue
        if mirror.get(ref) == was:
            deletes.append(MirrorUpdate(ref, was, None))
        else:
            forgotten.append(ref)
    for ref, target in held.items():
        there = mirror.get(ref)
        if there == target:
            continue
        update = MirrorUpdate(ref, there, target)
        (moves if there is None or ours(ref, there) else kept).append(update)
    return _Planned((*deletes, *moves), tuple(kept),
                    {ref: target for ref, target in held.items() if mirror.get(ref) == target},
                    tuple(forgotten))


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@dataclass(frozen=True, slots=True)
class _Git:
    """The Git commands a sync runs, in the repository behind the workspace."""

    argv: Sequence[str]
    cwd: Path

    def run(self, *args: str, stdin: str | None = None, seconds: float | None = None,
            answers: Collection[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Run ``git ARGS``. An exit code outside `answers` raises `_GitFailed`.

        Git gets a session of its own, so nothing asks for a password on
        a terminal nobody watches, and a timeout ends its ssh as well.
        """
        command = [*self.argv, *args]
        child = subprocess.Popen(
            command, cwd=self.cwd, text=True, start_new_session=True,
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
        try:
            out, err = child.communicate(stdin, timeout=seconds)
        except subprocess.TimeoutExpired:
            _kill(child)
            raise _GitFailed(f"no answer in {seconds:.0f} seconds") from None
        except BaseException:
            _kill(child)
            raise
        if child.returncode not in answers:
            raise _GitFailed(redact(err.strip()) or f"git {args[0]} exited {child.returncode}")
        return subprocess.CompletedProcess(command, child.returncode, out, err)

    def refs(self, prefix: str) -> dict[str, str]:
        """The refs under `prefix`, by the name they have on a remote."""
        out = self.run("for-each-ref", "--format=%(objectname) %(refname)", prefix).stdout
        rows = (line.split(" ", 1) for line in out.splitlines())
        return {"refs/" + ref.removeprefix(prefix): oid for oid, ref in rows}

    def read_source(self, url: str, prefix: str) -> dict[str, str]:
        """Fetch what the source holds now, objects included. By URL: a
        fetch by name also moves the ``refs/remotes`` that jj imports."""
        self.run("fetch", "--quiet", "--no-tags", "--prune", "--no-write-fetch-head",
                 "--no-recurse-submodules", url,
                 *(f"+refs/{kind}/*:{prefix}{kind}/*" for kind in _KINDS))
        return self.refs(prefix)

    def list_mirror(self, url: str) -> dict[str, str]:
        out = self.run("ls-remote", "--quiet", "--refs", "--heads", "--tags", url,
                       seconds=PROBE_SECONDS).stdout
        rows = (line.split("\t", 1) for line in out.splitlines())
        return {ref: oid for oid, ref in rows}

    def is_ancestor(self, old: str, new: str) -> bool:
        # 128: this repository has no such commit, so `source` never had it.
        done = self.run("merge-base", "--is-ancestor", old, new, answers=(0, 1, 128))
        return done.returncode == 0

    def push(self, url: str, updates: Sequence[MirrorUpdate]) -> dict[str, str]:
        """Push `updates` and return the refs the mirror refused, with why."""
        refused: dict[str, str] = {}
        # Deletions go first and alone: `topic` has to go before
        # `topic/two` can be created.
        for some in ([u for u in updates if u.after is None],
                     [u for u in updates if u.after is not None]):
            for start in range(0, len(some), _BATCH):
                batch = some[start:start + _BATCH]
                done = self.run(
                    "push", "--porcelain", "--no-verify", "--no-follow-tags", "--no-signed",
                    "--recurse-submodules=no",
                    *(f"--force-with-lease={u.ref}:{u.before or ''}" for u in batch),
                    url, *(f"{u.after or ''}:{u.ref}" for u in batch), answers=(0, 1))
                answered = _push_answers(done.stdout)
                if not answered:
                    raise _GitFailed(redact(done.stderr.strip()) or "git push said nothing")
                refused |= {u.ref: reason for u in batch
                            if (reason := answered.get(u.ref, "no answer")) is not None}
        return refused

    def record(self, prefix: str, now: Mapping[str, str | None],
               recorded: Mapping[str, str]) -> None:
        """Remember what the mirror holds from here; `None` forgets."""
        def local(ref: str) -> str:
            return prefix + ref.removeprefix("refs/")

        gone = [f"delete {local(ref)}\n" for ref, oid in now.items()
                if oid is None and ref in recorded]
        moved = [f"update {local(ref)} {oid}\n" for ref, oid in now.items()
                 if oid is not None and recorded.get(ref) != oid]
        # Two transactions, for the same reason `push` has two.
        for lines in (gone, moved):
            if lines:
                self.run("update-ref", "--stdin", stdin="".join(lines))


def _push_answers(porcelain: str) -> dict[str, str | None]:
    """`git push --porcelain`, ref to the reason it was refused, or `None`."""
    found: dict[str, str | None] = {}
    for line in porcelain.splitlines():
        flag, tab, rest = line.partition("\t")
        if not tab or len(flag) != 1:
            continue
        refs, _tab, summary = rest.partition("\t")
        found[refs.rpartition(":")[2]] = summary if flag == "!" else None
    return found


def _kill(child: subprocess.Popen[str]) -> None:
    if child.poll() is None:
        os.killpg(child.pid, signal.SIGKILL)
    child.wait()


__all__ = ["CONFIG", "MirrorUpdate", "Mirrored", "log_failures", "redact", "sources", "sync",
           "urls"]
