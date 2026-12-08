"""User extensions: Python files that pick an identity, add workflows
or hook into commands.

The config key `pyjj.extensions` lists the files, `~` expanded:

    [pyjj]
    extensions = ["~/.config/pyjj/identity.py"]

Each file is imported once per process. It registers what it offers
with `@identity`, a hook decorator (`HookPoint`) or by subclassing
`Workflow`.

**Identity is decided when a repository loads.** jj_lib takes the
author, committer and signing key from the settings a repository was
loaded with, and ignores any passed later. So the hooks run between
the repo config layers and the load, and their answer becomes a
`--config` layer under the command line's own: an explicit `--config
user.email=...` still wins.

Repo config cannot name an extension a clone brought along: jj keeps
repo config outside the repository, behind `secure_config`'s id.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final

import pyjj_bindings as _bindings
from typing_extensions import override

# Modules, not names: `session` imports this before it defines its
# errors, and `objects` and `repo` import `session`.
from . import repo as _repo
from . import session as _session
from . import view_diff

if TYPE_CHECKING:
    from pyjj_bindings import ReadonlyRepo, Transaction, UserSettings, Workspace

    from . import objects as _objects
    from .objects import Commit
    from .repo import PendingRepo, Repo
    from .view_diff import BookmarkChange


class ExtensionError(Exception):
    """An extension failed to load, or one of its hooks raised."""


@dataclass(frozen=True)
class Identity:
    """Who commits and signs. `None` leaves a field to the config."""

    name: str | None = None
    email: str | None = None
    signing_key: str | None = None
    signing_backend: str | None = None
    sign_behavior: str | None = None

    def config(self) -> dict[str, object]:
        keys = {
            "user.name": self.name,
            "user.email": self.email,
            "signing.key": self.signing_key,
            "signing.backend": self.signing_backend,
            "signing.behavior": self.sign_behavior,
        }
        return {key: value for key, value in keys.items() if value is not None}


class _RepoContext:
    """Fields every hook context shares. `settings` and `workspace` are
    the binding objects; the repositories a context carries are
    `pyjj.Repo` views, read-only, with `.raw` for the bindings."""

    def __init__(self, settings: UserSettings, workspace: Workspace,
                 command: Sequence[str] | None) -> None:
        self.settings = settings
        self.workspace = workspace
        #: The pyjj command line, or `None` inside a script's block.
        self.command = list(command) if command is not None else None

    def _release(self) -> None:
        """Called when the dispatch returns: drop what may not outlive it."""

    @property
    def workspace_root(self) -> Path:
        return Path(self.workspace.workspace_root)

    @property
    def workspace_name(self) -> str:
        return self.workspace.workspace_name

    @property
    def repo_path(self) -> Path:
        return Path(self.workspace.repo_path)

    @cached_property
    def remotes(self) -> dict[str, str]:
        """Git remote name to fetch URL. Empty for a non-git backend."""
        try:
            urls = self.workspace.load_at_head().git_remote_urls()
        except Exception:  # noqa: BLE001 -- no git backend
            return {}
        return {name: fetch for name, fetch, _push in urls}


class IdentityContext(_RepoContext):
    """What an identity hook gets to decide from."""

    def __init__(self, settings: UserSettings, workspace: Workspace) -> None:
        super().__init__(settings, workspace, None)


IdentityHook = Callable[[IdentityContext], "Identity | Mapping[str, object] | None"]

_IDENTITY_HOOKS: list[IdentityHook] = []
_WORKFLOWS: dict[str, type[Workflow]] = {}
_LOADED: set[Path] = set()


class HookRefusal(ExtensionError):
    """A hook refused the command. Nothing was written."""

    def __init__(self, hook: str, reason: str) -> None:
        self.hook = hook
        self.reason = reason
        self.message = f"Refused by extension hook {hook}: {reason}"
        super().__init__(self.message)


class HookPoint(StrEnum):
    BEFORE_WRITE = "before_write"
    AFTER_WRITE = "after_write"
    PRE_PUSH = "pre_push"
    POST_PUSH = "post_push"
    WORKSPACE_ADDED = "workspace_added"


#: Hooks that may refuse by returning a string. The rest only observe.
REFUSING: Final = frozenset({HookPoint.BEFORE_WRITE, HookPoint.PRE_PUSH})

_HOOKS: dict[HookPoint, list[Callable[..., object]]] = {point: [] for point in HookPoint}
_RUNNING = False


class WriteContext(_RepoContext):
    """A transaction about to be written (`before_write`), or just
    written (`after_write`).

    `base` is the repository the transaction started from, a read-only
    `pyjj.Repo`. `after` is what the write leaves: a `pyjj.PendingRepo`
    before it, and a read-only `pyjj.Repo` at the new operation after
    it. Both read alike, so one hook body serves both points.
    `refusable` is false where the write records what a remote already
    did (fetch, import, pull, track, push): a refusal there only warns.

    The pending view ends when the hooks return. Read what you need
    inside the hook; a `Commit` kept from it keeps its fields.
    """

    def __init__(
        self,
        settings: UserSettings,
        workspace: Workspace,
        command: Sequence[str] | None,
        *,
        description: str,
        base: ReadonlyRepo,
        after: Transaction | ReadonlyRepo,
        refusable: bool,
    ) -> None:
        super().__init__(settings, workspace, command)
        self.description = description
        self.refusable = refusable
        self._raw_base = base
        self._raw_after: Transaction | ReadonlyRepo | None = after

    def _after_binding(self) -> Transaction | ReadonlyRepo:
        if self._raw_after is None:
            raise _session.PyjjError("the pending write this context showed has been "
                            "judged; read what you need inside the hook")
        return self._raw_after

    @cached_property
    def base(self) -> Repo:
        return _repo.Repo._pinned(self.workspace, self.settings, self._raw_base)

    @cached_property
    def after(self) -> PendingRepo | Repo:
        after = self._after_binding()
        if isinstance(after, _bindings.Transaction):
            return _repo.PendingRepo(after, self._raw_base, self.workspace, self.settings)
        return _repo.Repo._pinned(self.workspace, self.settings, after)

    @override
    def _release(self) -> None:
        if isinstance(self._raw_after, _bindings.Transaction):
            self._raw_after = None
            pending = self.__dict__.get("after")
            if pending is not None:
                pending._release()

    @cached_property
    def bookmark_changes(self) -> list[BookmarkChange]:
        return view_diff.bookmark_changes(self._raw_base, self._after_binding())

    @cached_property
    def _written_hidden(self) -> tuple[list[Commit], list[Commit]]:
        written, hidden = view_diff.written_and_hidden(
            self._after_binding(), self._raw_base, self.settings)
        # Hidden commits are not visible after the write, so they read
        # through the base.
        return ([self.after._commit(c) for c in written],
                [self.base._commit(c) for c in hidden])

    @property
    def written(self) -> list[Commit]:
        """Commits that became visible: new ones and rewritten ones."""
        return self._written_hidden[0]

    @property
    def hidden(self) -> list[Commit]:
        """Commits that stopped being visible: rewritten or abandoned."""
        return self._written_hidden[1]


@dataclass(frozen=True, slots=True)
class PushUpdate:
    """One bookmark a push sends: commit ids as hex, `None` for absent
    on that side. A context's are `CommitId`, which is a `str`."""

    name: str
    old: str | None
    new: str | None


def _commit_id(hexed: str | None) -> _objects.CommitId | None:
    return None if hexed is None else _repo.CommitId(hexed)


class PushContext(_RepoContext):
    """A push about to be sent (`pre_push`) or just sent (`post_push`).

    `repo` is a read-only `pyjj.Repo`, so ``ctx.repo[update.new]`` reads
    the commit a bookmark is about to point at. `updates` is what goes to
    `remote`. A bookmark that `--change` or `--named` creates is in
    `updates` but not yet in `repo`. After the push, `pushed` and
    `rejected` hold the ref names git reported.
    """

    def __init__(
        self,
        settings: UserSettings,
        workspace: Workspace,
        command: Sequence[str] | None,
        *,
        repo: ReadonlyRepo,
        remote: str,
        updates: Sequence[PushUpdate],
        dry_run: bool = False,
        pushed: Sequence[str] = (),
        rejected: Sequence[str] = (),
    ) -> None:
        super().__init__(settings, workspace, command)
        self._raw_repo = repo
        self.remote = remote
        self.updates = [PushUpdate(u.name, _commit_id(u.old), _commit_id(u.new))
                        for u in updates]
        self.dry_run = dry_run
        self.pushed = list(pushed)
        self.rejected = list(rejected)

    @cached_property
    def repo(self) -> Repo:
        return _repo.Repo._pinned(self.workspace, self.settings, self._raw_repo)


class WorkspaceAddedContext(_RepoContext):
    """A workspace `workspace add` just created and checked out.

    The shared fields describe the new workspace; `source_root` is the
    workspace the command ran in.
    """

    def __init__(
        self,
        settings: UserSettings,
        workspace: Workspace,
        command: Sequence[str] | None,
        *,
        source_root: Path,
    ) -> None:
        super().__init__(settings, workspace, command)
        self.source_root = source_root

    @cached_property
    def repo(self) -> Repo:
        """The new workspace's repository, read-only."""
        return _repo.Repo._pinned(self.workspace, self.settings,
                                  self.workspace.load_at_head())


def _register(point: HookPoint) -> Callable[[Callable[..., object]], Callable[..., object]]:
    def register(hook: Callable[..., object]) -> Callable[..., object]:
        _HOOKS[point].append(hook)
        return hook

    register.__doc__ = f"Register a `{point}` hook. Usable as a decorator or on a lambda."
    return register


before_write = _register(HookPoint.BEFORE_WRITE)
after_write = _register(HookPoint.AFTER_WRITE)
pre_push = _register(HookPoint.PRE_PUSH)
post_push = _register(HookPoint.POST_PUSH)
workspace_added = _register(HookPoint.WORKSPACE_ADDED)


def has_hooks(point: HookPoint, settings: UserSettings) -> bool:
    """Whether `point` has a hook, loading extensions first. Lets a
    caller skip building a context nobody reads."""
    load(settings)
    return bool(_HOOKS[point]) and not _RUNNING


def run_hooks(point: HookPoint, context: _RepoContext) -> list[str]:
    """Call every `point` hook with `context`, in registration order.

    At a refusing point, the first string a hook returns raises
    `HookRefusal`, unless `context.refusable` is false; then the reasons
    come back for the caller to warn with. A raising hook is
    `ExtensionError`. Hooks do not run inside a hook: a hook that runs
    a pyjj command would otherwise run itself again.
    """
    global _RUNNING
    if _RUNNING:
        return []
    refusable = point in REFUSING and getattr(context, "refusable", True)
    ignored: list[str] = []
    _RUNNING = True
    try:
        for hook in _HOOKS[point]:
            name = getattr(hook, "__qualname__", repr(hook))
            try:
                answer = hook(context)
            except Exception as e:
                raise ExtensionError(f"{point} hook {name} failed: {e!r}") from e
            if point not in REFUSING or answer is None:
                continue
            if not isinstance(answer, str):
                raise ExtensionError(
                    f"{point} hook {name} returned {answer!r}, not a string or None")
            if refusable:
                raise HookRefusal(name, answer)
            ignored.append(f"{name}: {answer}")
    finally:
        _RUNNING = False
        context._release()
    return ignored


def identity(hook: IdentityHook) -> IdentityHook:
    """Register `hook`. Usable as a decorator or on a lambda.

    Hooks run in registration order; the first that returns something
    other than `None` decides. It returns an `Identity`, or a mapping
    of config keys to values for anything `Identity` does not name.
    """
    _IDENTITY_HOOKS.append(hook)
    return hook


class Workflow:
    """A command of the user's own, run as `pyjj workflow NAME`.

    Subclassing registers it. `add_arguments` declares the arguments on
    an argparse parser, which is also what the shell completes: an
    argument whose metavar is one pyjj-cli knows (`REVSET`, `BOOKMARK`,
    `REMOTE`, ...) completes like pyjj's own, and one carrying a
    `completer` attribute completes with that.
    """

    name: ClassVar[str] = ""
    help: ClassVar[str | None] = None

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if cls.name:
            _WORKFLOWS[cls.name] = cls

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        """Declare this workflow's arguments."""

    def run(self, repo: Repo, args: argparse.Namespace) -> int | None:
        """Do the work. `None` means exit 0."""
        raise NotImplementedError

    def pyjj(self, repo: Repo, *argv: str) -> int:
        """Run a pyjj command in this process, against `repo`.

        `repo` answers from the state it loaded; call `repo.reload()`
        to see what the command wrote.
        """
        # pyjj_cli depends on pyjj, not the reverse; a workflow only
        # runs under the CLI, so the import is safe here and nowhere else.
        from pyjj_cli.__main__ import main  # noqa: PLC0415

        return main(["-R", str(repo.root), *argv])


def workflows() -> dict[str, type[Workflow]]:
    return dict(sorted(_WORKFLOWS.items()))


def load(settings: UserSettings) -> None:
    """Import every file `pyjj.extensions` names that is not loaded yet."""
    for entry in settings.get_string_list("pyjj.extensions") or []:
        path = Path(entry).expanduser().resolve()
        if path in _LOADED:
            continue
        _LOADED.add(path)
        digest = hashlib.sha256(bytes(path)).hexdigest()[:12]
        module_name = f"pyjj_extension_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ExtensionError(f"cannot load extension {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as e:
            del sys.modules[module_name]
            raise ExtensionError(f"extension {path} failed to load: {e!r}") from e


def identity_config(settings: UserSettings, workspace: Workspace) -> list[tuple[str, str]]:
    """The `--config` pairs the identity hooks pick for `workspace`.

    Empty when no hook answers, so the caller can leave its settings
    untouched: a rebuild reseeds the change-id RNG.
    """
    load(settings)
    if not _IDENTITY_HOOKS:
        return []
    context = IdentityContext(settings, workspace)
    for hook in _IDENTITY_HOOKS:
        try:
            answer = hook(context)
        except Exception as e:
            name = getattr(hook, "__qualname__", repr(hook))
            raise ExtensionError(f"identity hook {name} failed: {e!r}") from e
        if answer is None:
            continue
        values = answer.config() if isinstance(answer, Identity) else dict(answer)
        return [("config", f"{key}={_toml(value)}") for key, value in values.items()]
    return []


def _toml(value: object) -> str:
    # A JSON string is a valid TOML basic string, and the leading quote
    # makes the binding parse it strictly instead of falling back.
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    # isinstance() rejects a subscripted generic, so PathLike stays bare.
    if isinstance(value, str | os.PathLike):  # pyrefly: ignore[implicit-any-type-argument]
        return json.dumps(os.fspath(value))
    raise ExtensionError(f"identity value {value!r} is not a string, number or bool")
