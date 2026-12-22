"""Shared helpers for CLI commands."""

from __future__ import annotations

"""CLI command implementations exercising pyjj bindings."""
import contextlib
import functools
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast, overload

import pyjj
from typing_extensions import override

from ..formatter import Formatter, Line, _labels, render_block, separate

if TYPE_CHECKING:
    import argparse

    from jinja2 import Template

#: The program name a hint tells the user to run.
PROG: Final = "pyjj"

#: A command named in a binding error's hint.
_JJ_COMMAND: Final = re.compile(r"`jj ")

#: How two lines compare: exactly, or across whitespace (`-w`, `-b`).
CompareMode = Literal["exact", "ignore-all-space", "ignore-space-change"]

#: A piece of text and the space-separated labels it prints under.
Span = tuple[str, str]
#: One output line, as spans.
SpanLine = list[Span]
#: Spans as `separate` returns them, with labels written either way.
LooseSpans = list[tuple[str, str | Iterable[str]]]
#: A row of a diff body: plain spans, or spans with a base label of their own.
Row = SpanLine | Line
#: One side of a diff: a commit's tree, or several commits' trees merged.
DiffSide = pyjj.raw.Commit | pyjj.raw.MergedTree
#: How a repo-relative path reads to the user.
UiPath = Callable[[str], str]
#: A path's content before and after, `None` where the path is absent.
FileBytes = dict[str, bytes | None]
#: Word-diff hunks as `(kind, left, right)`.
WordHunks = Iterable[tuple[str, bytes, bytes]]
#: A line's tokens as `(kind, content)`.
Tokens = list[tuple[str, bytes]]
#: `{name: [{remote, tracked, synced, ahead, behind}, ...]}`.
RemoteState = dict[str, list[dict[str, object]]]
#: A local bookmark or tag.
LocalRef = pyjj.raw.Bookmark | pyjj.raw.Tag
#: A repository a summary reads: a loaded one, or a transaction as it
#: stands, whose commits and bookmarks no loaded one has yet.
ReadableRepo = pyjj.raw.ReadonlyRepo | pyjj.raw.Transaction
#: A remote-tracking bookmark or tag.
RemoteRef = pyjj.raw.RemoteBookmark | pyjj.raw.RemoteTag


def complete_newline(s: str) -> str:
    """The real CLI's text_util::complete_newline: append exactly one
    trailing newline to non-empty text lacking one; empty stays empty.
    jj_lib stores descriptions verbatim, so this normalization lives at
    the frontend."""
    if s and not s.endswith("\n"):
        return s + "\n"
    return s

def join_message_paragraphs(paragraphs: Iterable[str]) -> str:
    """The real CLI's description_util::join_message_paragraphs: each -m
    becomes a paragraph completed with a newline, paragraphs separated by
    one blank line."""
    return "\n".join(complete_newline(p) for p in paragraphs)

#: What `command` wraps: a parsed command line in, an exit status out.
Handler = Callable[["argparse.Namespace"], int]


class CommandError(Exception):
    """A refusal of the command's own. `exit_code` is 2 for a command line
    that cannot be right (jj's `cli_error`), else 1 (`user_error`)."""

    def __init__(self, message: str, *, hints: Sequence[str] = (),
                 exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.hints = tuple(hints)
        self.exit_code = exit_code


class TrialStop(Exception):
    """`_finish` declined to commit under `--dry-run`/`--abort-on-conflict`.

    Control flow, not an error: `command` returns `exit_code` without an
    `Error:` line, so it must stay outside the `CommandError` hierarchy.
    """

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@overload
def command(fn: Handler, *, catch: tuple[type[BaseException], ...] = ()) -> Handler: ...
@overload
def command(
    fn: None = None, *, catch: tuple[type[BaseException], ...] = (),
) -> Callable[[Handler], Handler]: ...
def command(
    fn: Handler | None = None, *, catch: tuple[type[BaseException], ...] = (),
) -> Handler | Callable[[Handler], Handler]:
    """Run a command body, mapping known errors to `Error:` + exit 1.

    Every command used to retype the same `try/except` tail: catch the
    error, print `Error: <message>` to stderr, return 1. That tail lives
    here now; bodies just do the work and return their exit code --
    explicit `return 2` usage refusals pass through untouched.

    The base pair `(pyjj.JjError, CommandError)` is always caught.
    `catch` names extra exception types a body can raise besides the
    pair (`OSError` for filesystem touchers, `ValueError` for argument
    plumbing, the workspace-load errors for `_load`-phase failures).
    Anything not listed -- `ConfigArgsError`, `SystemExit`,
    `KeyboardInterrupt` -- propagates exactly as if the body ran
    unwrapped.
    """
    def decorate(fn: Handler) -> Handler:
        @functools.wraps(fn)
        def run(args: argparse.Namespace) -> int:
            try:
                return fn(args)
            except TrialStop as stop:
                return stop.exit_code
            except (pyjj.JjError, CommandError, *catch) as e:
                print_error(e)
                return e.exit_code if isinstance(e, CommandError) else 1
        return run
    return decorate(fn) if fn is not None else decorate


def print_error(e: BaseException) -> None:
    """`Error: <message>` on stderr, then any `Hint:` lines a binding
    error carries. Every caught error prints through here, so no command
    drops the hints jj would print."""
    hinted = isinstance(e, (pyjj.JjError, CommandError, pyjj.bookmark_moves.BookmarkExists))
    print(f"Error: {e.message if hinted else e}", file=sys.stderr)
    if hinted:
        for hint in e.hints:
            print(f"Hint: {_JJ_COMMAND.sub(f'`{PROG} ', hint)}", file=sys.stderr)


class ConfigArgsError(Exception):
    """A `--config`/`--config-file` layer failed to load.

    Raised after the `Config error: ` text is already printed; `main()`
    catches it and returns 1. Control flow, not a message carrier --
    handlers let it propagate rather than catching it alongside
    `CommandError`.
    """


#: The footer jj prints under every config failure.
CONFIG_HELP_FOOTER: Final = ("For help, see https://docs.jj-vcs.dev/latest/config/ "
                             f"or use `{PROG} help -k config`.")


# The `--config`/`--config-file` layers in argv order, set once per
# process next to the recorded argv. Each item is a `(kind, text)`
# pair, `kind` one of `"config"`/`"config-file"`.
_CONFIG_ARGS: list[tuple[str, str]] = []


def set_config_args(config_args: Iterable[tuple[str, str]]) -> None:
    global _CONFIG_ARGS
    _CONFIG_ARGS = list(config_args)


def apply_config_args(settings: pyjj.raw.UserSettings, workspace: pyjj.raw.Workspace | None = None) -> pyjj.raw.UserSettings:
    """Settings with this run's `--config`/`--config-file` layers on top.

    With a `workspace`, the identity hooks of `pyjj.extensions` run too,
    and their answer goes in under the command line's layers. They see
    the settings with those layers already applied, so `--config
    pyjj.extensions=...` loads an extension for one run.

    Every command builds settings through here (via `settings_for` or
    `_load`, or directly where there is no repository yet), so no
    command can quietly miss a layer jj would honour. With neither flag
    given the settings come back untouched -- rebuilding would restart
    the change-id RNG. On failure prints jj's `Config error: ` text and
    raises `ConfigArgsError`, which `main()` turns into exit 1 before
    the command reads or writes anything.
    """
    layers = list(_CONFIG_ARGS)
    try:
        if workspace is not None:
            seen = settings.with_command_args(layers)
            layers = pyjj.extensions.identity_config(seen, workspace) + layers
    except pyjj.extensions.ExtensionError as e:
        print_error(e)
        raise ConfigArgsError from e
    except pyjj.JjError:
        # The command-line layer is at fault; the rebuild below reports it.
        pass
    if layers:
        try:
            settings = settings.with_command_args(layers)
        except pyjj.JjError as e:
            print(f"Config error: {getattr(e, 'message', str(e))}\n{CONFIG_HELP_FOOTER}",
                  file=sys.stderr)
            raise ConfigArgsError from e
    for warning in settings.warnings:
        # Settings are built twice per command (see `_load`); warn once.
        if warning not in _CONFIG_WARNED:
            _CONFIG_WARNED.add(warning)
            print(f"Warning: {warning}", file=sys.stderr)
    # jj reads a path in a revset's fileset (`files("x")`) from its cwd.
    return settings.with_cwd(os.getcwd())


_CONFIG_WARNED: set[str] = set()


def select_fields(selection: str | None, default: Iterable[str], catalogue: Sequence[str]) -> list[str]:
    """Which fields `--dot-fields` asks for, as a list in catalogue order.

    A bare list replaces the default set. A list where every item
    carries `+` or `-` adjusts it instead, which is how you keep the
    cheap fields and add `diff` without naming the others. Mixing the
    two forms is an error: `a,-b` reads as both, and guessing which
    would silently drop a field.

    Raises `CommandError` on an unknown name, naming what is known. A
    typo that quietly emitted nothing is the failure worth preventing.
    """
    if not selection:
        return list(default)
    names = [item.strip() for item in selection.split(",") if item.strip()]
    signed = [name for name in names if name[0] in "+-"]
    if signed and len(signed) != len(names):
        raise CommandError(
            "--dot-fields takes either a plain list or a list of +/- "
            "adjustments, not both")
    chosen = set(default) if signed else set()
    for name in names:
        bare = name[1:] if name[0] in "+-" else name
        if bare not in catalogue:
            raise CommandError(
                f"unknown --dot-fields name {bare!r}; known fields are "
                + ", ".join(catalogue))
        if name[0] == "-":
            chosen.discard(bare)
        else:
            chosen.add(bare)
    return [name for name in catalogue if name in chosen]


def _dot_preamble(
        args: argparse.Namespace,
        default: Iterable[str], catalogue: Sequence[str],
) -> tuple[bool, list[str]] | None:
    """Shared `--dot` gating: field selection, and the
    `--dot-fields requires --dot` guard.

    Returns `(dot, fields)`, or `None` after printing the refusal --
    call sites `return 2` on `None`, the usage exit code.
    """
    dot = getattr(args, "dot", False)
    if dot:
        try:
            fields = select_fields(getattr(args, "dot_fields", None),
                                   default, catalogue)
        except CommandError as e:
            print_error(e)
            return None
        return True, fields
    if getattr(args, "dot_fields", None):
        print("Error: --dot-fields requires --dot", file=sys.stderr)
        return None
    return False, []


def remote_state(repo: pyjj.raw.ReadonlyRepo, kind: str = "bookmark") -> RemoteState:
    """Each local bookmark's remotes: `{name: [{remote, ...}, ...]}`.

    Whether a bookmark still needs pushing is *not* a revset question.
    A commit can be reachable from some remote ref -- through an
    integration branch that was pushed -- while the bookmark naming it
    was never pushed at all, so `heads(..) ~ ::remote_bookmarks()`
    answers a different question and answers it wrongly. The comparison
    is per name, against that name's own remote target, which is what
    this does and what `git push --dry-run` reports.

    `synced` is the one to branch on: false means the push would create
    or move the remote ref.
    """
    refs = (repo.remote_bookmarks() if kind == "bookmark"
            else repo.remote_tags())
    local = {ref.name: ref.target_ids
             for ref in (repo.bookmarks() if kind == "bookmark"
                         else repo.tags())}
    out: RemoteState = {}
    for ref in refs:
        local_ids = local.get(ref.name, [])
        counts = dict((word, count) for word, count, _exact
                      in _tracking_counts(repo, ref.target_ids, local_ids))
        out.setdefault(ref.name, []).append({
            "remote": ref.remote,
            "tracked": ref.tracked,
            "synced": [i.hex() for i in ref.target_ids]
                      == [i.hex() for i in local_ids],
            "ahead": counts.get("ahead", 0),
            "behind": counts.get("behind", 0),
        })
    return out


def unpushed(remotes: RemoteState, name: str, ignore: Sequence[str] = ("git",)) -> bool:
    """Whether pushing `name` would create or move a remote ref.

    Only *tracked* remotes count. An untracked remote ref is another
    fork that happens to be fetched, and jj never pushes to one: kr8s
    carries `main@lilatomic` 31 commits behind its own `main`, which
    read as "needs pushing" until this filtered on `tracked`.

    The `git` remote is a colocated repository's own export, not a
    place anything is published, so it never decides this either.
    """
    entries = [entry for entry in remotes.get(name, [])
               if entry["remote"] not in ignore and entry["tracked"]]
    if not entries:
        return True
    return not all(entry["synced"] for entry in entries)


def dot_attribute(value: object) -> str:
    """One field's value, as the text of a DOT attribute.

    A bool reads as `true`/`false` rather than Python's capitalized
    spelling, and a list of names joins on a space the way a row prints
    it. Everything else is its own string.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return "" if value is None else str(value)


def _run_editor(settings: pyjj.raw.UserSettings, content: str) -> str:
    """Run $EDITOR (or ui.editor) over `content`, then clean it up exactly
    like the real CLI's description_util::edit_description: strip "JJ:"
    comment lines (stopping at "JJ: ignore-rest"), trim blank edges, and
    complete the trailing newline."""
    prepped = content
    if prepped and not prepped.endswith("\n"):
        prepped += "\n"
    last_line = prepped.splitlines()[-1] if prepped.splitlines() else ""
    prepped += "JJ:\n" if last_line.startswith("JJ:") else "\n"
    prepped += 'JJ: Lines starting with "JJ:" (like this one) will be removed.\n'

    edited = _run_editor_raw(settings, prepped)
    return _clean_description_lines(edited.splitlines())


def _run_bulk_editor(
        settings: pyjj.raw.UserSettings, sections: Sequence[tuple[str, str | None, str]],
) -> dict[str, str]:
    """One editor session for several commit descriptions, like jj 0.46's
    `edit_multiple_descriptions` (which `jj split` uses for both halves
    since 0.46 opened a single session instead of one per half).

    `sections` is a list of `(key, intro, description)` triples. Each
    becomes one `JJ: describe <key> -------` section -- `key` only has
    to be unique within the buffer (jj uses the temp commits' short
    hashes; there are no temp commits here to hash) -- with `intro`
    rendered as a `JJ:` line above the seeded description. Returns
    `{key: cleaned description}`, raising `CommandError` with jj's own
    messages when the edited buffer drops a section or confuses a
    header. Section cleanup is `_run_editor`'s (jj's
    `cleanup_description_lines` in both).
    """
    buffer = [
        "JJ: Enter or edit commit descriptions after the `JJ: describe` lines.",
        "JJ: Warning:",
        "JJ: - The text you enter will be lost on a syntax error.",
        "JJ: - The syntax of the separator lines may change in the future.",
        "JJ:",
    ]
    for key, intro, description in sections:
        buffer.append(f"JJ: describe {key} -------")
        body = ([f"JJ: {intro}"] if intro else []) + description.splitlines()
        buffer.extend(body)
        # jj's `append_blank_line`: a section ending in a comment gets a
        # `JJ:` separator, any other a blank line.
        buffer.append("JJ:" if body and body[-1].startswith("JJ:") else "")
    buffer.append('JJ: Lines starting with "JJ:" (like this one) will be removed.')
    edited = _run_editor_raw(settings, "\n".join(buffer) + "\n")

    parsed: list[tuple[str, list[str]]] = []
    for line in edited.splitlines():
        if line.startswith("JJ: describe "):
            # jj trims trailing whitespace and dashes only (its
            # `is_ascii_whitespace`, which also covers vertical tab and
            # form feed); a leading gap stays part of the prefix and
            # matches nothing.
            key = line[len("JJ: describe "):].rstrip(" \t\r\n\x0b\x0c-")
            parsed.append((key, []))
        elif parsed:
            parsed[-1][1].append(line)
        elif line.strip() and not line.startswith("JJ:"):
            raise CommandError(
                f'Found the following line without a commit header: "{line}"'
            )
    wanted = [key for key, _intro, _desc in sections]
    descriptions: dict[str, str] = {}
    duplicates: list[str] = []
    unexpected: list[str] = []
    for key, lines in parsed:
        if key not in wanted:
            unexpected.append(key)
        elif key in descriptions:
            duplicates.append(key)
        else:
            descriptions[key] = _clean_description_lines(lines)
    missing = [key for key in wanted if key not in descriptions]
    if missing:
        raise CommandError(
            "The description for the following commits were not found in "
            f"the edited message: {', '.join(missing)}"
        )
    if duplicates:
        raise CommandError(
            "The following commits were found in the edited message "
            f"multiple times: {', '.join(duplicates)}"
        )
    if unexpected:
        raise CommandError(
            "The following commits were not being edited, but were found "
            f"in the edited message: {', '.join(unexpected)}"
        )
    return descriptions


def _run_editor_raw(settings: pyjj.raw.UserSettings, content: str,
                    suffix: str = ".jjdescription") -> str:
    """Run $EDITOR over `content` and return the edited text verbatim --
    `_run_editor` without the description cleanup, for callers (like
    `_run_bulk_editor`, or `file edit` on raw file bytes) that handle
    the result themselves. The content goes to the temp file exactly
    as given: unlike the description path, no trailing newline is
    forced, the way `jj` materializes a file for editing."""
    editor_cmd = (
        settings.get_string("ui.editor")
        or os.environ.get("JJ_EDITOR")
        or os.environ.get("VISUAL")
        or os.environ.get("EDITOR")
        or "nano"
    )
    argv = shlex.split(editor_cmd)

    with tempfile.NamedTemporaryFile(
        "w", suffix=suffix, encoding="utf-8",
        errors="surrogateescape", delete=False
    ) as f:
        f.write(content)
        path = f.name
    try:
        subprocess.run([*argv, path], check=True)
    except subprocess.CalledProcessError as e:
        # jj's wording, and like jj the file stays for the user to recover.
        name = "description" if suffix == ".jjdescription" else "file"
        raise CommandError(
            f"Failed to edit {name}\n"
            f"Caused by: Editor '{editor_cmd}' exited with exit status: {e.returncode}\n"
            f"Hint: Edited {name} is left in {path}") from None
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        edited = f.read()
    os.unlink(path)
    return edited


def _clean_description_lines(lines: Iterable[str]) -> str:
    """jj's `cleanup_description_lines`, shared by `_run_editor` and the
    bulk parser: stop at `JJ: ignore-rest`, drop `JJ:` comment lines,
    trim blank edges, complete the trailing newline."""
    kept: list[str] = []
    for line in lines:
        if line.startswith("JJ: ignore-rest"):
            break
        if line.startswith("JJ:"):
            continue
        kept.append(line)
    return complete_newline("\n".join(kept).strip("\n"))

# `--ignore-working-copy` -- and `--at-operation`, which implies it --
# decide once per process whether this command may touch the working
# copy. That is what jj models too, so a module-level setting is the
# honest shape: threading one boolean through every command's call to
# `_finish` would say the same thing in forty places.
_IGNORE_WORKING_COPY = False


def set_ignore_working_copy(value: bool) -> None:
    """Called once by `main()` from the parsed globals."""
    global _IGNORE_WORKING_COPY
    _IGNORE_WORKING_COPY = bool(value)


# `--ignore-immutable`, same shape: threading one boolean through every
# rewrite command's guard call would say the same thing in forty places.
_IGNORE_IMMUTABLE = False


def set_ignore_immutable(value: bool) -> None:
    """Called once by `main()` from the parsed globals."""
    global _IGNORE_IMMUTABLE
    _IGNORE_IMMUTABLE = bool(value)


# `--no-integrate-operation`, the inverse: whether what this run writes
# joins the operation log.
_INTEGRATE = True


def set_integrate_operation(value: bool) -> None:
    """Called once by `main()` from the parsed globals."""
    global _INTEGRATE
    _INTEGRATE = bool(value)


def _may_update_working_copy() -> bool:
    """jj's `may_update_working_copy`: whether a write goes on to the files
    on disk and to Git's refs."""
    return _INTEGRATE and not _IGNORE_WORKING_COPY


def check_working_copy_writable(args: argparse.Namespace, *,
                                past_operation: bool = False,
                                hints: Sequence[str] = ()) -> None:
    """jj's check of that name, for a command that is about the files.
    With `past_operation` it may read its repository at one. `hints` say
    what to do instead."""
    if _may_update_working_copy() or (past_operation and _INTEGRATE and args.at_operation is not None):
        return
    if args.at_operation is not None:
        flag = "--at-op"
    elif _IGNORE_WORKING_COPY:
        flag = "--ignore-working-copy"
    else:
        flag = "--no-integrate-operation"
    raise CommandError("This command must be able to update the working copy.",
                       hints=[f"Don't use {flag}.", *hints])


def refuse_no_integrate(advice: str = "") -> None:
    """For a command whose effect outside the repository cannot be left
    out of the operation log."""
    if not _INTEGRATE:
        raise CommandError(f"--no-integrate-operation is not respected{advice}",
                           exit_code=2)


def refuse_past_operation(args: argparse.Namespace) -> None:
    if args.at_operation is not None:
        raise CommandError("--at-op is not respected", exit_code=2)


def refuse_ignored_working_copy(args: argparse.Namespace) -> None:
    if args.ignore_working_copy and args.at_operation is None:
        raise CommandError("--ignore-working-copy is not respected", exit_code=2)


def _ignore_immutable() -> bool:
    """Whether `--ignore-immutable` was passed: the two call sites that
    check inside the binding (absorb, fix) read it here."""
    return _IGNORE_IMMUTABLE


# `--allow-nonff`, pyjj's own: lifts the fast-forward-only guard on a
# published trunk (`pyjj.fast_forward`) for one command.
_ALLOW_NONFF = False


def set_allow_nonff(value: bool) -> None:
    """Called once by `main()` from the parsed globals."""
    global _ALLOW_NONFF
    _ALLOW_NONFF = bool(value)


def _workspace_path(args: argparse.Namespace) -> str:
    """The workspace directory this command should load. `-R` names it
    outright."""
    if args.repository is not None:
        return args.repository
    return workspace_dir(os.getcwd())


def workspace_dir(path: str) -> str:
    """The workspace around `path`: a command works anywhere inside one,
    not only at its root (`find_workspace_dir` in `cli/src/cli_util.rs`).
    `path` itself when there is none, for the caller to fail on."""
    start = Path(path).resolve()
    for candidate in (start, *start.parents):
        if (candidate / ".jj").is_dir():
            return str(candidate)
    return str(start)


def _open(settings: pyjj.raw.UserSettings, args: argparse.Namespace,
          snapshot: bool = True):
    """The repo this command should act on: jj's `workspace_helper` in
    `cli/src/cli_util.rs`, one step a line, each under the name of the jj
    function it stands for. A step jj has and this list lacks is a bug.
    """
    ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))  # load_workspace
    at_op = args.at_operation
    if at_op is not None and at_op != "@":
        return ws, ws.load_at_operation(at_op)  # resolve_operation
    may_snapshot = snapshot and not _IGNORE_WORKING_COPY
    # lock_git_import_export: from the load to the end of the snapshot
    with ws.git_import_export_lock() if may_snapshot else contextlib.nullcontext():
        if at_op is not None:
            # `@` refuses several operation heads, and merges none.
            repo = ws.load_at_operation(at_op)
        else:
            _reconcile_operations(ws)  # resolve_op_heads
            repo = ws.load_at_head()
        if not may_snapshot:
            return ws, repo
        _auto_update_stale(settings, ws, repo)  # recover_stale_working_copy_impl
        # import_git_head, then snapshot_working_copy
        repo, stats = ws.snapshot(settings, _operation_args(), integrate=_INTEGRATE)
        report_snapshot(stats, repo)
        if ws.is_colocated():
            repo = _import_export_git_refs(settings, ws, repo)
    global _SNAPSHOT
    _SNAPSHOT = stats
    report_refused(stats, ws)  # print_snapshot_stats
    return ws, repo


def _reconcile_operations(ws: pyjj.raw.Workspace) -> None:
    rebased = ws.reconcile_operations(_operation_args())
    if rebased is not None:
        print("Concurrent modification detected, resolving automatically.", file=sys.stderr)
        report_rebased_by_merge(rebased)


def report_rebased_by_merge(rebased: int) -> None:
    if rebased:
        print(f"Rebased {rebased} descendant commits onto commits rewritten by "
              "other operation.", file=sys.stderr)


def _auto_update_stale(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                       repo: pyjj.raw.ReadonlyRepo) -> None:
    if settings.get_bool("snapshot.auto-update-stale") and ws.freshness(repo) != "fresh":
        report_recovery(ws.recover_stale(settings, _operation_args())[1])


def report_recovery(checked_out: pyjj.raw.CommitId | None) -> None:
    print("Attempted recovery, but the working copy is not stale."
          if checked_out is None else
          f"Updated working copy to fresh commit {checked_out.hex()[:12]}",
          file=sys.stderr)


def report_snapshot(stats: pyjj.raw.SnapshotStats, repo: pyjj.raw.ReadonlyRepo) -> None:
    """The events of jj's `snapshot_impl`, in its order. `repo` is what the
    snapshot returned."""
    if stats.git_head_reset:
        print("Reset the working copy parent to the new Git HEAD.", file=sys.stderr)
    if stats.wc_immutable:
        print("Warning: The working-copy commit is immutable; a new commit has "
              "been created on top of it.", file=sys.stderr)
    if stats.rebased:
        print(f"Rebased {stats.rebased} descendant commits onto updated working "
              "copy.", file=sys.stderr)
    _report_git_head_reset(stats.git_head_reset_failed)
    if stats.changed or stats.git_head_reset:
        _report_left_out(repo, "Snapshot operation" if stats.changed else "Operation")
    if stats.jj_conflict_files:
        print(f"""Warning: The working copy contains '.jjconflict' files. These files are used by `{PROG}` internally and should not be present in the working copy.
Hint: You may have used a regular `git` command to check out a conflicted commit.
Hint: You can use `{PROG} abandon` to discard the working copy changes.""", file=sys.stderr)


def _report_left_out(repo: pyjj.raw.ReadonlyRepo, kind: str = "Operation") -> None:
    if not _INTEGRATE:
        print(f"{kind} left uncommitted because --no-integrate-operation was "
              f"requested: {repo.operation_id[:12]}", file=sys.stderr)


def _report_git_head_reset(failure: str | None) -> None:
    if failure is not None:
        print(f"Warning: {failure}", file=sys.stderr)


def report_git_message(source: str, text: str) -> None:
    """What git or the remote said during a transfer, as jj relays it."""
    end = text[-1]
    # A progress line is written over: blank out what it leaves behind.
    erase = "" if text == end else "\x1b[K" if sys.stderr.isatty() else " " * 8
    sys.stderr.write(f"{source}: {text[:-1]}{erase}{end}")
    sys.stderr.flush()


def report_fetched(status: Status, stats: pyjj.raw.GitImportStats) -> None:
    """jj's `print_git_import_stats`: each ref a fetch or an import moved."""
    for kind, refs in (("bookmark", stats.changed_remote_bookmarks),
                       ("tag", stats.changed_remote_tags)):
        rows = [(pyjj.ref_names.symbol(ref.name, ref.remote), ref) for ref in refs]
        width = max((len(name) for name, _ref in rows), default=0)
        for name, ref in rows:
            status.line(f"{kind}: {name:{width}} [{ref.change}] "
                        f"{'tracked' if ref.tracked else 'untracked'}")
    if stats.abandoned_commits:
        status.line(f"Abandoned {len(stats.abandoned_commits)} commits that are no "
                    "longer reachable:")
        status.commits(stats.abandoned_commits)
    if stats.rewritten_commits:
        status.line(f"Updated {stats.rewritten_commits} rewritten commits.")
    _report_refs_not_imported(stats)


def report_git_import(stats: pyjj.raw.GitImportStats) -> None:
    """jj's `print_git_import_stats_summary`."""
    if stats.abandoned_commits:
        print(f"Abandoned {len(stats.abandoned_commits)} commits that are no longer "
              "reachable.", file=sys.stderr)
    if stats.rewritten_commits:
        print(f"Updated {stats.rewritten_commits} rewritten commits.", file=sys.stderr)
    _report_refs_not_imported(stats)


def _report_refs_not_imported(stats: pyjj.raw.GitImportStats) -> None:
    if stats.failed_ref_names:
        print("Warning: Failed to import some Git refs:", file=sys.stderr)
        for name in stats.failed_ref_names:
            print(f"  {name}", file=sys.stderr)
    if any(name.startswith("refs/remotes/git/") for name in stats.failed_ref_names):
        print(f"""Hint: Git remote named 'git' is reserved for local Git repository.
Use `{PROG} git remote rename` to give a different name.""", file=sys.stderr)


def report_git_export(stats: pyjj.raw.GitExportStats) -> None:
    """jj's `print_git_export_stats`."""
    for kind, failed in (("bookmarks", stats.failed_bookmarks), ("tags", stats.failed_tags)):
        if failed:
            print(f"Warning: Failed to export some {kind}:", file=sys.stderr)
        for symbol, reason in failed:
            print(f"  {symbol}: {reason}", file=sys.stderr)
    if stats.failed_to_set:
        print("""Hint: Git doesn't allow a branch/tag name that looks like a parent directory of
another (e.g. `foo` and `foo/bar`). Try to rename the bookmarks/tags that failed
to export or their "parent" bookmarks/tags.""", file=sys.stderr)


def _import_export_git_refs(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                            repo: pyjj.raw.ReadonlyRepo) -> pyjj.raw.ReadonlyRepo:
    """jj's `import_export_git_refs`, run after every snapshot of a
    colocated workspace: what `git` did to branches and tags since the
    last command comes in, and refs jj moved without exporting go out."""
    tx = _start_transaction(repo, settings)
    report_git_import(tx.git_import_refs())
    if not tx.has_changes():
        _export_git_refs(tx, ws)
        return tx.commit("export git refs") if tx.has_changes() else repo
    num_rebased = tx.rebase_descendants()
    if num_rebased:
        print(f"Rebased {num_rebased} descendant commits off of commits rewritten "
              "from Git.", file=sys.stderr)
    repo = _finish_locked(tx, "import git refs", settings, ws, repo)
    print("Done importing changes from the underlying Git repo.", file=sys.stderr)
    return repo


# The characters jj leaves unquoted when it records a command line on
# an operation. Anything else makes the whole argument single-quoted.
_ARG_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789,-./:@_"
)


# The argv `main()` was given, which is not always `sys.argv`: the
# parity driver calls `main()` directly. Set once per process.
_OPERATION_ARGV: list[str] = []


def set_operation_args(argv: Iterable[str]) -> None:
    global _OPERATION_ARGV
    _OPERATION_ARGV = list(argv)


# What `--color` asked for, or None when it was not given. Set once per
# process, the same way the recorded argv is.
_COLOR_CHOICE: str | None = None


def set_color_choice(choice: str | None) -> None:
    global _COLOR_CHOICE
    _COLOR_CHOICE = choice


def can_prompt() -> bool:
    """`Ui::can_prompt` in jj's `cli/src/ui.rs`."""
    return sys.stderr.isatty() or os.environ.get("JJ_INTERACTIVE") == "1"


def prompt_yes_no(prompt: str, default: bool | None) -> bool:
    """`Ui::prompt_yes_no`. Without a terminal it answers the default
    and echoes it; with no default it fails, as jj does."""
    hint = {True: "(Yn)", False: "(yN)", None: "(yn)"}[default]
    text = f"{prompt} {hint}"
    if not can_prompt():
        if default is None:
            raise CommandError("Cannot prompt for input since the output is "
                               "not connected to a terminal")
        print(f"{text}: {'y' if default else 'n'}", file=sys.stderr)
        return default
    while True:
        print(f"{text}: ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            raise CommandError("Prompt canceled by EOF")
        answer = line.strip().lower()
        if not answer and default is not None:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        if answer:
            print("unrecognized response", file=sys.stderr)


def use_color(settings: pyjj.raw.UserSettings | None = None) -> bool:
    """Whether to write escape sequences, by jj's rule.

    `--color` wins, then `ui.color`, then `auto`, which means stdout is
    a terminal. jj reads no environment variable here; `NO_COLOR` is
    pyjj-cli's own courtesy, and it can only turn colour off.

    `debug` asks for jj's `<<labels::text>>` markers rather than escape
    sequences. pyjj-cli does not carry the labels yet, so it prints the
    same plain text `never` does rather than pretending.
    """
    choice = _COLOR_CHOICE
    if choice is None and settings is not None:
        try:
            choice = settings.get_string("ui.color")
        except Exception:
            choice = None
    if choice == "always":
        return True
    if choice in ("never", "debug"):
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


def _operation_args() -> str:
    """The command line to record on this run's operations.

    jj writes an `args` attribute on every transaction, and `jj op log`
    prints it under the description. The program name is a constant
    rather than `argv[0]`, the same way jj's own is: the recorded line
    should read as a command anyone can run, not as whatever path this
    process happened to start from.
    """
    parts = ["pyjj"]
    for arg in _OPERATION_ARGV or sys.argv[1:]:
        if arg and all(char in _ARG_SAFE for char in arg):
            parts.append(arg)
        else:
            escaped = arg.replace("'", "\\'")
            parts.append(f"'{escaped}'")
    return " ".join(parts)


def _start_transaction(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings):
    """Open a transaction with this run's command line recorded on it.

    Every write goes through here rather than through
    `repo.start_transaction` directly, so no command can quietly leave
    its operation without provenance.
    """
    return repo.start_transaction(settings, _operation_args())


@contextlib.contextmanager
def write_tx(args: argparse.Namespace):
    """Load the workspace and open its transaction in one step.

    The caller still commits explicitly with `_finish`: the operation
    description usually names what the block did, so it cannot be
    fixed up front. Returning early -- or raising -- before `_finish`
    drops the transaction unwritten, as before; `_finish` inside the
    block commits, and the exit then runs nothing.

    `_check_rewritable` stays explicit right after the open: its
    target set is per-command policy, only its position is uniform.

    Not for `git init`'s direct `tx.commit()` sites, `run`'s and
    `graph apply`'s hand-rolled loads, or `bisect`'s checkout closure:
    those must not reload, since a fresh `_load` would rebuild
    settings and reseed the change-id RNG. They keep
    `_start_transaction` with a comment saying why.
    """
    settings, ws, repo = _load(args)
    yield settings, ws, repo, _start_transaction(repo, settings)


@contextlib.contextmanager
def read_repo(args: argparse.Namespace, snapshot: bool = True):
    """Load the workspace for a command that writes nothing.

    Same `_load` (including its working-copy snapshot) without the
    transaction. Not for the `settings_for` commands (`config get`,
    `config list`, `util diff`, `util snapshot`): those must not
    snapshot on load.
    """
    settings, ws, repo = _load(args, snapshot)
    yield settings, ws, repo


#: This run's snapshot, for `status` to list what it left untracked.
#: `None` when the command took none (`--ignore-working-copy`,
#: `--at-operation`). One command per process, so one snapshot.
_SNAPSHOT: pyjj.raw.SnapshotStats | None = None


def last_snapshot() -> pyjj.raw.SnapshotStats | None:
    return _SNAPSHOT


def report_refused(stats: pyjj.raw.SnapshotStats, ws: pyjj.raw.Workspace) -> None:
    """jj's `print_snapshot_stats`: the files a snapshot would not take,
    and how to make it take them.

    jj prints this for every command that snapshots, since the refused
    file simply does not appear otherwise. jj words each reason; so
    does the binding.
    """
    if not stats.refused:
        return
    to_ui_path = _ui_path_formatter(ws)
    print("Warning: Refused to snapshot some files:", file=sys.stderr)
    for path, reason in sorted(stats.refused.items()):
        print(f"  {to_ui_path(path)}: {reason}", file=sys.stderr)
    size = stats.largest_refused
    if size is None:
        return
    print(f"""Hint: This is to prevent large files from being added by accident. To fix this:
  * Add the file(s) to `.gitignore`
  * Run `{PROG} config set --repo snapshot.max-new-file-size {size}`
    This will increase the maximum file size allowed for new files, in this repository only.
  * Run `{PROG} --config snapshot.max-new-file-size={size} status`
    This will increase the maximum file size allowed for new files, for this command only.""",
          file=sys.stderr)


def settings_for(args: argparse.Namespace):
    """Settings carrying the repo and workspace layers when there is a
    repository to take them from, and the user layers alone when there
    is not.

    A read-only command wants this rather than `_load`, which also
    snapshots the working copy. Building `UserSettings()` directly
    misses the repo layer, which is how `config get` came to report a
    key as unset that `jj config get` printed.
    """
    settings = apply_config_args(pyjj.raw.UserSettings())
    try:
        ws = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    except Exception:  # noqa: BLE001 -- no repository is the normal case
        return settings
    return apply_config_args(
        pyjj.raw.UserSettings.for_repo(ws.repo_path, ws.workspace_root), ws
    )


def _load(args: argparse.Namespace, snapshot: bool = True):
    """Load settings + workspace at the -R path, snapshotting the working
    copy first like nearly every jj workspace command does. `snapshot` is
    false where jj calls `workspace_helper_no_snapshot`.

    Settings are built twice on purpose. Repo and workspace config live
    under the user's config directory behind an id the repository holds,
    so naming them needs a loaded workspace -- and the workspace is
    opened with the config that names it. jj bootstraps the same way.
    Skipping the second build is what made `immutable_heads()` set with
    `config set --repo` have no effect here.
    """
    settings = apply_config_args(pyjj.raw.UserSettings())
    try:
        probe = pyjj.raw.Workspace.load(settings, _workspace_path(args))
    except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError):
        # No workspace to take config from; let `_open` raise the error
        # the caller is written to report.
        return settings, *_open(settings, args, snapshot)
    settings = apply_config_args(
        pyjj.raw.UserSettings.for_repo(probe.repo_path, probe.workspace_root), probe
    )
    ws, repo = _open(settings, args, snapshot)
    return _trunk_fallback(settings, repo), ws, repo


def _trunk_fallback(settings: pyjj.raw.UserSettings,
                    repo: pyjj.raw.ReadonlyRepo) -> pyjj.raw.UserSettings:
    """jj's `try_resolve_trunk_alias`: a `trunk()` alias naming
    something gone (a renamed remote branch) is not fatal. jj warns and
    runs the command with `trunk()` set to `root()`; an alias that does
    not parse is left for the command to report."""
    try:
        repo.revset(settings, "trunk()")
    except pyjj.RevsetEvalError as e:
        print(f"Warning: Failed to resolve `revset-aliases.trunk()`: "
              f"{getattr(e, 'message', e)}\n"
              "The `trunk()` alias is temporarily set to `root()`.\n"
              "Hint: Use `pyjj config edit --repo` to adjust the `trunk()` alias.",
              file=sys.stderr)
        return settings.with_command_args([("config", 'revset-aliases."trunk()"="root()"')])
    except pyjj.JjError:
        pass
    return settings

def _reload(settings: pyjj.raw.UserSettings, args: argparse.Namespace):
    """Re-open the workspace at its current head, reusing `settings`.

    Not `_load()`: that builds a fresh `UserSettings`, and jj_lib seeds a
    new change-id RNG from `debug.randomness-seed` every time one is
    built. A command that reloads mid-run would restart that sequence and
    draw the same change id again, where `jj` -- which builds its
    settings once per process -- draws the next one. Only commands that
    write commits after a reload can tell, but for those it is the
    difference between matching `jj` and not."""
    return _open(settings, args)

def _resolve_all(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, expressions: Sequence[str]) -> list[pyjj.raw.Commit]:
    """Resolve positional REVSETS the way the real CLI does for target
    SETS (describe/abandon/duplicate/...): as ONE union expression, so
    evaluation order -- which drives seeded change-id draws -- matches
    `jj` exactly."""
    if not expressions:
        return []
    if len(expressions) == 1:
        return repo.revset(settings, expressions[0])
    union = " | ".join(f"({expr})" for expr in expressions)
    return repo.revset(settings, union)

def _resolve_in_arg_order(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, expressions: Iterable[str]) -> list[pyjj.raw.Commit]:
    """Resolve expressions where the ARGUMENT ORDER is semantic (parents
    of a new commit, rebases' -d destinations): evaluate each positional
    separately and concatenate, like the real CLI's parent-list handling.
    A commit named twice counts once, at its first place."""
    return list({commit.id.hex(): commit for expr in expressions
                 for commit in repo.revset(settings, expr)}.values())

def _resolve_some(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                  expressions: Iterable[str]) -> list[pyjj.raw.Commit]:
    """jj's `resolve_some_revsets`: `_resolve_in_arg_order`, and at least one."""
    commits = _resolve_in_arg_order(repo, settings, expressions)
    if not commits:
        raise CommandError("Empty revision set")
    return commits

def _resolve_one(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, expression: str) -> pyjj.raw.Commit:
    """jj's `resolve_single_rev`."""
    try:
        return pyjj.session.single_commit(repo, settings, expression)
    except pyjj.RevisionError as e:
        raise single_revision_error(e, repo, settings) from None


def single_revision_error(e: pyjj.RevisionError, repo: pyjj.raw.ReadonlyRepo,
                          settings: pyjj.raw.UserSettings) -> CommandError:
    """jj's `format_multiple_revisions_error`: the first five of the
    commits a revset names where one is wanted."""
    if not e.commits:
        return CommandError(str(e))
    shown = [f"The revset `{e.revision}` resolved to these revisions:",
             *(f"  {_commit_summary(repo, settings, commit)}" for commit in e.commits[:5])]
    if len(e.commits) > 5:
        shown.append("  ...")
    return CommandError(str(e), hints=["\n".join(shown)])

def _wc_commit(repo: pyjj.raw.ReadonlyRepo, ws: pyjj.raw.Workspace):
    """This workspace's `@`; a forgotten workspace has none."""
    hex_id = repo.view().get(ws.workspace_name)
    if hex_id is None:
        raise CommandError(f"Workspace `{ws.workspace_name}` doesn't have a "
                           "working-copy commit")
    return repo.get_commit(pyjj.raw.CommitId(hex_id))

def _checkout_if_moved(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, old_wc_hex: str | None) -> tuple[pyjj.raw.ReadonlyRepo, pyjj.raw.Commit, pyjj.raw.CheckoutStats] | None:
    """Mirror the real CLI's transaction-finish behavior: when the current
    view's working-copy commit differs from `old_wc_hex`, update the
    on-disk working copy to match.

    Returns the head repo, the new working-copy commit and the checkout
    stats when it checked out, for `_report_working_copy`."""
    if not _may_update_working_copy():
        return None
    fresh_ws = pyjj.raw.Workspace.load(settings, ws.workspace_root)
    fresh_repo = fresh_ws.load_at_head()
    new_wc_hex = fresh_repo.view().get(fresh_ws.workspace_name)
    if new_wc_hex is None or new_wc_hex == old_wc_hex:
        return None
    commit = fresh_repo.get_commit(pyjj.raw.CommitId(new_wc_hex))
    return fresh_repo, commit, fresh_ws.check_out(fresh_repo, commit)


def _print_checkout_stats(stats: pyjj.raw.CheckoutStats, commit_hex: str) -> None:
    """jj's `print_checkout_stats`, on stderr."""
    if stats.added_files or stats.updated_files or stats.removed_files:
        print(f"Added {stats.added_files} files, modified "
              f"{stats.updated_files} files, removed "
              f"{stats.removed_files} files", file=sys.stderr)
    if stats.skipped_files:
        short = commit_hex[:12]
        print(f"Warning: {stats.skipped_files} of those updates were "
              f"skipped because there were conflicting changes in the "
              f"working copy.", file=sys.stderr)
        print(f"Hint: Inspect the changes compared to the intended target "
              f"with `jj diff --from {short}`.\n"
              f"Discard the conflicting changes with `jj restore --from "
              f"{short}`.", file=sys.stderr)


class Status:
    """What a write tells its user: jj's `status_formatter`, on stderr.

    Commit summaries read `repo`. Pass the transaction to name the
    commits it wrote, and the repository it started from to name the
    ones it replaced.
    """

    def __init__(self, repo: ReadableRepo, settings: pyjj.raw.UserSettings) -> None:
        self._repo = repo
        self._settings = settings

    def line(self, text: str) -> None:
        print(text, file=sys.stderr)

    def commit(self, lead: str, commit: pyjj.raw.Commit) -> None:
        """`lead` and the commit's summary."""
        self._summaries([(lead, commit)])

    def commits(self, commits: Sequence[pyjj.raw.Commit]) -> None:
        """jj's `print_updated_commits`: ten of them, one to a line."""
        self._summaries([("  ", commit) for commit in commits[:10]])
        if len(commits) > 10:
            self.line("  ...")

    def rebased(self, count: int, how: str = "") -> None:
        if count:
            self.line(f"Rebased {count} descendant commits{how}.")

    def operation(self, lead: str, op: pyjj.raw.Operation) -> None:
        """`lead` and jj's `op_summary` of `op`."""
        with Formatter(sys.stderr, use_color(self._settings)) as fmt:
            fmt.write(lead)
            _write_lines(fmt, [op_summary_spans(op, "")])

    def _summaries(self, rows: Sequence[tuple[str, pyjj.raw.Commit]]) -> None:
        bookmarks = _summary_bookmarks(self._repo)
        with Formatter(sys.stderr, use_color(self._settings)) as fmt:
            for lead, commit in rows:
                fmt.write(lead)
                spans = _commit_summary_spans(self._repo, self._settings, commit,
                                              bookmarks.get(commit.id.hex(), []))
                _write_lines(fmt, [[(text, f"commit {labels}".strip())
                                    for text, labels in spans]])


def op_summary_spans(op: pyjj.raw.Operation, prefix: str) -> list[Span]:
    """jj's `templates.op_summary`, in labelled pieces.

    The id, when the operation ended, and what it did. The root
    operation says `root()` where a time would go.
    """
    base = f"{prefix} operation"
    id_short = [(op.id[:12], f"{base} id short")]
    if not op.parent_ids:
        return separate([id_short, [("root()", f"{base} root")]], labels=base)
    when = [("(", base),
            (_format_timestamp(op.end_time), f"{base} time end local format"),
            (")", base)]
    first_line = op.description.splitlines()[0] if op.description else ""
    return separate(
        [id_short, when, [(first_line, f"{base} description first_line")]],
        labels=base,
    )


#: How a rebase that keeps each tree is told apart from one that does not.
PRESERVED: Final = " (while preserving their content)"


def _report_working_copy(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                         repo: pyjj.raw.ReadonlyRepo, commit: pyjj.raw.Commit,
                         stats: pyjj.raw.CheckoutStats) -> None:
    """jj's `print_updated_working_copy_stats`: where `@` moved to."""
    status = Status(repo, settings)
    status.commit("Working copy  (@) now at: ", commit)
    for parent_id in commit.parent_ids:
        status.commit("Parent commit (@-)      : ", repo.get_commit(parent_id))
    _print_checkout_stats(stats, commit.id.hex())
    if commit.has_conflict:
        with Formatter(sys.stderr, use_color(settings)) as fmt:
            fmt.write("Warning: ", "warning", "heading")
            fmt.write("There are unresolved conflicts at these paths:", "warning")
            fmt.sync()
            fmt.write("\n")
            _write_lines(fmt, _conflict_spans(commit, _ui_path_formatter(ws)))


def _report_repo_changes(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                         old_repo: pyjj.raw.ReadonlyRepo,
                         new_repo: pyjj.raw.ReadonlyRepo) -> None:
    """jj's `report_repo_changes`: conflicts the operation added or removed.

    Compared over the commits between the two views' heads, by change id,
    so a rewrite of an already conflicted commit is not a new conflict.
    """
    if (ws.workspace_name in old_repo.view()
            and ws.workspace_name not in new_repo.view()):
        print(f"Warning: The current workspace '{ws.workspace_name}' no longer "
              "exists after this operation. The working copy was left untouched.",
              file=sys.stderr)
        print("Hint: Restore to an operation that contains the workspace "
              "(e.g. `pyjj undo` or `pyjj redo`).", file=sys.stderr)
    old_heads = "|".join(c.id.hex() for c in old_repo.revset(settings, "visible_heads()"))
    new_heads = "|".join(c.id.hex() for c in new_repo.revset(settings, "visible_heads()"))
    if old_heads == new_heads:
        return
    conflicted = "conflicts() & ~empty()"
    removed = new_repo.revset(settings, f"(({new_heads})..({old_heads})) & {conflicted}")
    added = new_repo.revset(settings, f"(({old_heads})..({new_heads})) & {conflicted}")
    removed_changes = {c.change_id.reverse_hex() for c in removed}
    added_changes = {c.change_id.reverse_hex() for c in added}
    resolved = [c for c in removed if c.change_id.reverse_hex() not in added_changes]
    new = [c for c in added if c.change_id.reverse_hex() not in removed_changes]
    if resolved:
        print(f"Existing conflicts were resolved or abandoned from {len(resolved)} commits.",
              file=sys.stderr)
    if new:
        print(f"New conflicts appeared in {len(new)} commits:", file=sys.stderr)
        for commit in new[:10]:
            print(f"  {_commit_summary(new_repo, settings, commit)}", file=sys.stderr)
        if len(new) > 10:
            print("  ...", file=sys.stderr)
    if not added or not (resolved or new):
        return
    if not new:
        print("There are still unresolved conflicts in rebased descendants.", file=sys.stderr)
    try:
        hints = settings.get_bool("hints.resolving-conflicts")
    except pyjj.JjError:
        hints = True
    if hints is False:
        return
    roots = new_repo.revset(settings, f"roots({'|'.join(c.id.hex() for c in added)})")
    if len(added) == 1:
        which = "the conflicted commit"
    elif len(roots) == 1:
        which = "the first conflicted commit"
    else:
        which = "one of the first conflicted commits"
    lines = ["To resolve the conflicts, start by creating a commit on top of", f"{which}:"]
    for root in roots:
        change = _commit_summary(new_repo, settings, root).split(" ", 1)[0]
        lines.append(f"  {PROG} new {change}")
    lines += [
        f"Then use `{PROG} resolve`, or edit the conflict markers in the file directly.",
        f"Once the conflicts are resolved, you can inspect the result with `{PROG} diff`.",
        f"Then run `{PROG} squash` to move the resolution into the conflicted commit.",
    ]
    print("Hint: " + "\n".join(lines), file=sys.stderr)

class _DeletedRef:
    """A ref whose local target is gone but whose remotes remain.

    `repo.bookmarks()` and `repo.tags()` list what is present, so a name
    that survives on a remote alone has nothing to stand for it. jj
    still heads the item with `name (deleted)`.
    """

    has_conflict: bool = False
    removed_ids: tuple[pyjj.raw.CommitId, ...] = ()
    target_ids: tuple[pyjj.raw.CommitId, ...] = ()
    removed_targets: tuple[pyjj.raw.CommitId | None, ...] = ()
    added_targets: tuple[pyjj.raw.CommitId | None, ...] = ()

    def __init__(self, name: str) -> None:
        self.name = name


#: Anything a listing item can head with.
ListedRef = LocalRef | RemoteRef | _DeletedRef
#: A listing item: its head, then the tracked remote refs under it with the
#: local ids each is measured against.
RefItem = tuple[ListedRef, list[tuple[RemoteRef, list[pyjj.raw.CommitId]]]]


def _ref_list_items(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, args: argparse.Namespace, kind: str = "bookmark") -> list[RefItem]:
    """The items `jj bookmark list` and `jj tag list` print, in jj's order.

    This is `collect_items` from jj's `cli/src/commit_ref_list.rs`,
    which both listings share, driven by the same predicates:

      * a local ref appears on its own only without `--tracked` and
        without `--remote`;
      * a tracked remote ref appears only when its target differs from
        the local one, unless `--tracked`, `--all-remotes` or
        `--remote` asks for the synced ones too;
      * an untracked remote ref appears as an item of its own under
        `--all-remotes` or `--remote`, never under `--tracked`.

    A name with no local ref still heads an item when a tracked remote
    survives under it, which is how a deleted bookmark stays visible.

    Names and revisions select together, not apart: a ref is listed
    when its name matches *or* one of its local targets is in `-r`.
    Naming neither takes every ref; naming revisions alone matches no
    name at all, so the revisions decide on their own.

    Items sort by name. jj sorts the whole list, and its sort is
    stable, so a name's own item comes before the untracked remotes
    that share its name.
    """
    all_remotes = getattr(args, "all_remotes", False)
    tracked_only = getattr(args, "tracked", False)
    patterns = getattr(args, "remotes", None)
    names = list(getattr(args, "names", None) or [])
    targets = _ref_list_targets(repo, settings, args)

    include_local_only = not tracked_only and patterns is None
    include_synced = tracked_only or all_remotes or patterns is not None
    include_untracked = not tracked_only and (all_remotes or patterns is not None)

    wanted_remotes = None if patterns is None else pyjj.raw.NamePatterns(patterns)
    wanted_names = pyjj.raw.NamePatterns(names)

    def matches(remote: str) -> bool:
        if wanted_remotes is not None:
            return wanted_remotes.matches(remote)
        # `--tracked` on its own means `--remote=~git`: the local
        # Git-tracking remote is noise in a listing about remotes.
        return not (tracked_only and remote == "git")

    def selected(name: str, local: LocalRef | None) -> bool:
        if names:
            if wanted_names.matches(name):
                return True
        elif targets is None:
            # Neither names nor revisions: every ref.
            return True
        if targets is None or local is None:
            return False
        return any(i.hex() in targets for i in local.target_ids)

    def conflicted_only(local: LocalRef | None) -> bool:
        if not getattr(args, "conflicted", False):
            return True
        return local is not None and local.has_conflict

    def synced(local: LocalRef | None, remote_ref: RemoteRef) -> bool:
        return (
            local is not None
            and list(remote_ref.target_ids) == list(local.target_ids)
            and list(remote_ref.removed_ids) == list(local.removed_ids)
        )

    locals_: dict[str, LocalRef]
    remotes: Sequence[RemoteRef]
    if kind == "tag":
        locals_ = {ref.name: ref for ref in repo.tags()}
        remotes = repo.remote_tags()
    else:
        locals_ = {ref.name: ref for ref in repo.bookmarks()}
        remotes = repo.remote_bookmarks()
    by_name: dict[str, list[RemoteRef]] = {}
    for remote_ref in remotes:
        by_name.setdefault(remote_ref.name, []).append(remote_ref)

    items: list[RefItem] = []
    for name in sorted(set(locals_) | set(by_name)):
        local = locals_.get(name)
        if not selected(name, local) or not conflicted_only(local):
            continue
        refs = sorted(
            (r for r in by_name.get(name, []) if matches(r.remote)),
            key=lambda r: r.remote,
        )
        tracked = [r for r in refs if r.tracked]
        if not include_synced:
            tracked = [r for r in tracked if not synced(local, r)]
        if (include_local_only and local is not None and local.target_ids) or tracked:
            local_ids = list(local.target_ids) if local is not None else []
            items.append((local or _DeletedRef(name),
                          [(r, local_ids) for r in tracked]))
        if include_untracked:
            items.extend((r, []) for r in refs if not r.tracked)
    return items


def _ref_list_targets(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, args: argparse.Namespace):
    """The commits `-r` names, as a set of hex ids, or `None`.

    `None` says the listing asked for no revisions, which is what tells
    "every ref" from "the refs these revisions carry".
    """
    revisions = getattr(args, "revisions", None)
    if not revisions:
        return None
    return {commit.id.hex()
            for commit in _resolve_all(repo, settings, revisions)}


# What each `--sort` key reads. jj spells a descending key with a
# trailing `-`, and takes the keys comma-separated or repeated. The
# first key is the most significant.
_SORT_KEYS = (
    "name", "author-name", "author-email", "author-date",
    "committer-name", "committer-email", "committer-date",
)


def _sort_ref_items(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, items: list[RefItem], args: argparse.Namespace, kind: str = "bookmark") -> list[RefItem]:
    """Sort listing items by `--sort`, or by the setting that defaults it.

    jj sorts one key at a time from the least significant, which its
    stable sort turns into a sort by all of them. This does the same.
    """
    keys = []
    for value in getattr(args, "sort", None) or []:
        keys.extend(part for part in value.split(",") if part)
    if not keys:
        setting = f"ui.{kind}-list-sort-keys"
        keys = list(settings.get_string_list(setting) or ["name"])
    for key in keys:
        name = key[:-1] if key.endswith("-") else key
        if name not in _SORT_KEYS:
            raise CommandError(
                f"invalid value '{key}' for '--sort <SORT_KEY>'")
    for key in reversed(keys):
        descending = key.endswith("-")
        name = key[:-1] if descending else key
        items.sort(key=lambda item: _sort_value(repo, item[0], name),
                   reverse=descending)
    return items


def _sort_value(repo: pyjj.raw.ReadonlyRepo, ref: ListedRef, key: str) -> tuple[object, ...]:
    """One item's value under one sort key.

    A ref with no target has no commit to read, and jj sorts it before
    every ref that has one.
    """
    if key == "name":
        remote = getattr(ref, "remote", None)
        # jj sorts by `(name, Option<remote>)`, and a local ref -- whose
        # remote is `None` -- comes first among the ones sharing a name.
        return (ref.name, remote is not None, remote or "")
    ids = list(ref.target_ids)
    if not ids:
        return (0, ())
    commit = repo.get_commit(ids[0])
    signature = commit.author if key.startswith("author") else commit.committer
    if key.endswith("-name"):
        return (1, (signature.name,))
    if key.endswith("-email"):
        return (1, (signature.email,))
    stamp = signature.timestamp
    return (1, (stamp.millis_since_epoch, stamp.tz_offset_minutes))


def _select_refs(patterns: Sequence[str], names: Iterable[str], kind: str) -> list[str]:
    """The `names` the patterns select, with jj's warning for each exact
    name that finds none."""
    matched, unmatched = pyjj.ref_names.select(patterns, names)
    if unmatched:
        print(f"Warning: No matching {kind}s for names: "
              f"{pyjj.ref_names.symbols(unmatched)}", file=sys.stderr)
    return matched


def _track_remote(args: argparse.Namespace, kind: Literal["bookmark", "tag"],
                  verb: Literal["track", "untrack"]) -> int:
    """Shared `track`/`untrack` body for bookmarks and tags. The
    transaction call is the matching `git_<verb>_remote_<kind>` binding.
    """
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            found = pyjj.ref_names.remote_refs(repo, args.names, args.remotes, kind)
        except pyjj.PyjjError as e:
            print_error(e)
            return 2
        for warning in found.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        apply = getattr(tx, f"git_{verb}_remote_{kind}")
        symbols = []
        chosen: list[tuple[str, str]] = []
        for ref, remote, tracked in found.refs:
            symbol = pyjj.ref_names.symbol(ref, remote)
            if verb == "untrack" and remote == pyjj.ref_names.GIT_REMOTE:
                print(f"Warning: Git-tracking {kind} cannot be untracked: {symbol}", file=sys.stderr)
            elif verb == "track" and tracked:
                print(f"Warning: Remote {kind} already tracked: {symbol}", file=sys.stderr)
            elif verb == "untrack" and not tracked:
                print(f"Warning: Remote {kind} not tracked yet: {symbol}", file=sys.stderr)
            else:
                apply(remote, ref)
                symbols.append(symbol)
                chosen.append((ref, remote))
        if not symbols:
            print("Nothing changed.", file=sys.stderr)
            return 0
        started = "Started" if verb == "track" else "Stopped"
        print(f"{started} tracking {len(symbols)} remote {kind}s.", file=sys.stderr)
        # Tracking adopts where the remote put the bookmark.
        new_repo = _finish(tx, f"{verb} remote {kind} {', '.join(symbols)}",
                           settings, ws, repo, fast_forward_only=False)
        if new_repo is not None and (kind, verb) == ("bookmark", "track"):
            _report_conflicted_bookmarks(new_repo, settings, chosen)
        return 0


def _report_conflicted_bookmarks(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                                 tracked: Sequence[tuple[str, str]]) -> None:
    """List each bookmark that tracking its remotes put in conflict."""
    names = {name for name, _remote in tracked}
    with Formatter(sys.stderr, use_color(settings)) as fmt:
        for local in repo.bookmarks():
            if local.name in names and local.has_conflict:
                remotes = [(ref, local.target_ids) for ref in repo.remote_bookmarks()
                           if (ref.name, ref.remote) in tracked and ref.name == local.name]
                _print_ref(repo, settings, local, tracked=remotes, fmt=fmt)


def _rewrite_signatures(args: argparse.Namespace, verb: Literal["sign", "unsign"]) -> int:
    """`sign` and `unsign`: rewrite the signature of each of `revisions`.

    With none, `sign` takes `revsets.sign` and `unsign` changes nothing.
    The whole target set is checked rewritable, also a commit `unsign`
    then leaves alone because it is not signed.
    """
    signing = verb == "sign"
    with write_tx(args) as (settings, ws, repo, tx):
        if signing and not pyjj.signing.can_sign(settings):
            raise CommandError("No signing backend configured", hints=[
                "For configuring a signing backend, see "
                "https://docs.jj-vcs.dev/latest/config/#commit-signing"])
        revisions = args.revisions or [
            (settings.get_string("revsets.sign") if signing else None) or "none()"]
        targets = _resolve_all(repo, settings, revisions)
        _check_rewritable(tx, settings, targets)
        if not signing:
            targets = [commit for commit in targets if commit.is_signed]
        rewritten = pyjj.signing.rewrite(tx, targets, "force" if signing else "drop",
                                         args.key if signing else None)
        written = [commit for _old, commit in rewritten.targets]
        status = Status(tx, settings)
        if written:
            status.line(f"{verb.capitalize()}ed {len(written)} commits:")
            status.commits(written)
        foreign = sum(c.author.email != settings.user_email for c in written)
        if foreign:
            print(f"Warning: {foreign} of these commits are not authored by you.",
                  file=sys.stderr)
        status.rebased(len(rewritten.reparented))
        _finish(tx, pyjj.signing.description(verb, written), settings, ws, repo)
        return 0


def _commit_location(
        tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo,
        settings: pyjj.raw.UserSettings, args: argparse.Namespace,
        what: str, onto: Sequence[str] = (),
) -> tuple[list[pyjj.raw.CommitId], list[pyjj.raw.CommitId]] | None:
    """jj's `compute_commit_location`: the new parents and new children the
    placement flags of `args` ask for, or `None` without such a flag.

    `--onto`/`-d` (and `onto`, for a command that takes its parents some
    other way) names the parents outright and moves nothing else. `-A`
    puts the commit after the named revisions, so their children become
    its children. `-B` puts it before them, so they become its children
    and their parents become its parents. `-A` and `-B` together name
    both sides directly. Argument order is kept, because a merge's parent
    order is part of its commit id.

    The children get rebased, so an immutable one is refused, and so is a
    placement that makes a commit its own ancestor. `what` names the
    placed commits in that refusal.
    """
    def resolve(expressions: Sequence[str]) -> list[pyjj.raw.Commit]:
        return _resolve_in_arg_order(repo, settings, expressions)

    onto = [*onto, *(getattr(args, "ontos", None) or ()),
            *(getattr(args, "destinations", None) or ())]
    afters = getattr(args, "insert_afters", None) or []
    befores = getattr(args, "insert_befores", None) or []
    if not (onto or afters or befores):
        return None
    parents = [c.id for c in resolve(onto or afters)]
    children: list[pyjj.raw.CommitId] = []
    if befores:
        before = resolve(befores)
        children = [c.id for c in before]
        if not afters:
            # From the commits, not a `parents()` revset, to keep their
            # order.
            parents = list({pid.hex(): pid for commit in before
                            for pid in commit.parent_ids}.values())
    elif afters and parents:
        children = [c.id for c in repo.revset(
            settings, f"children({_any_of(parents)})")]
    if children:
        _check_rewritable(tx, settings, children)
        if parents:
            looped = repo.revset(
                settings, f"({_any_of(children)})::({_any_of(parents)})")
            if looped:
                raise CommandError(
                    f"Refusing to create a loop: commit {looped[0].id.hex()[:12]} "
                    f"would be both an ancestor and a descendant of the {what}")
    if not parents:
        raise CommandError("No revisions found to use as parent")
    return parents, children


def _any_of(ids: Iterable[pyjj.raw.CommitId]) -> str:
    return " | ".join(i.hex() for i in ids)


def _insert_between(
        tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo, new_parent_ids: Sequence[pyjj.raw.CommitId],
        new_child_ids: Sequence[pyjj.raw.CommitId], head_id: pyjj.raw.CommitId,
) -> int:
    """Hook the named children onto a commit inserted above them. Returns
    how many it rebased.

    jj's rule, shared by `new` and `revert`: a child parent that is one of
    the insertion point's own parents gets replaced by the inserted
    commit, and every other parent stays. The inserted commit is then
    added if it is not there already, so a child that hangs from
    somewhere else keeps that edge and gains a second one.

    Rebasing rather than setting the parents matters: the child's tree has
    to be re-merged against the parents it now has.
    """
    parent_hexes = {parent.hex() for parent in new_parent_ids}
    for child_id in new_child_ids:
        child = repo.get_commit(child_id)
        parents: list[pyjj.raw.CommitId] = []
        seen: set[str] = set()
        for old_parent in child.parent_ids:
            chosen = head_id if old_parent.hex() in parent_hexes else old_parent
            if chosen.hex() not in seen:
                seen.add(chosen.hex())
                parents.append(chosen)
        if head_id.hex() not in seen:
            parents.append(head_id)
        tx.rebase(child, parents)
    return len(new_child_ids)


def _check_rewritable(tx: pyjj.raw.Transaction, settings: pyjj.raw.UserSettings, commits: Iterable[pyjj.raw.Commit | pyjj.raw.CommitId]) -> None:
    """`jj`'s guard against rewriting shared history: refuse when any of
    `commits` falls inside `immutable()`.

    Every rewrite command in `jj` runs this before it writes, so pyjj-cli
    runs it too. `jj` checks before it opens a transaction; here the
    transaction already exists, which changes nothing: raising before
    `tx.commit()` leaves the transaction unwritten, so no operation is
    recorded either way.

    `--ignore-immutable` skips the guard outright, the way jj does.

    Takes `Commit`s or bare `CommitId`s, because the call sites hold one
    or the other.
    """
    if _IGNORE_IMMUTABLE:
        return
    ids = [cast("pyjj.raw.CommitId", getattr(commit, "id", commit))
           for commit in commits]
    with immutable_summary(tx.base_repo(), settings):
        tx.check_rewritable(settings, ids)


@contextlib.contextmanager
def immutable_summary(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings) -> Iterator[None]:
    """Put jj's `Could not modify commit: <summary>` hint first on an
    immutability refusal raised inside. The binding cannot render a
    template, so it leaves that hint to the CLI. The root commit has no
    hints in jj, and gets none here."""
    try:
        yield
    except pyjj.ImmutableCommitError as e:
        if e.hints:
            commit = repo.get_commit(pyjj.raw.CommitId(e.commit_id))
            e.hints = [f"Could not modify commit: {_commit_summary(repo, settings, commit)}",
                       *e.hints]
        raise


def maybe_add_gitignore(ws: pyjj.raw.Workspace) -> int:
    """Keep a colocated Git worktree from tracking jj's own files, as
    `cli/src/commands/git/mod.rs::maybe_add_gitignore` does. Returns
    the exit code."""
    try:
        pyjj.workspaces.ignore_jj_dir(ws)
    except OSError as e:
        print("Error: Failed to write .jj/.gitignore file", file=sys.stderr)
        print(f"Caused by: {e}", file=sys.stderr)
        return 1
    return 0


def _export_git_refs(tx: pyjj.raw.Transaction, ws: pyjj.raw.Workspace) -> None:
    """Write the transaction's bookmarks and tags out to the git repo.

    jj does this on every transaction it finishes, but only when the
    working copy is shared with git -- see the
    `working_copy_shared_with_git` guard in `cli/src/cli_util.rs`. The
    pinned `jj git init` colocates by default, so this is the common
    case, and without it every bookmark move leaves `<name>@git` behind
    on the commit the bookmark used to point at.

    A non-colocated repo keeps its git refs inside `.jj`, and jj never
    exports there, so neither does this. Nor does a run that leaves
    the working copy alone.
    """
    if not _may_update_working_copy() or not ws.is_colocated():
        return
    # jj resets HEAD first, then exports. HEAD tracks `@`'s first parent,
    # so a command that only moves `@` still has to update it.
    _report_git_head_reset(tx.git_reset_head(ws.workspace_name, ws.workspace_root))
    report_git_export(tx.git_export_refs())


def _advance_if_immutable(tx: pyjj.raw.Transaction, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> None:
    """Create a new mutable working-copy commit when `@` turned immutable.

    Tagging (or otherwise locking) the commit the workspace sits on
    makes it part of `immutable()`; jj then moves the workspace onto a
    fresh child with the same tree, in the same transaction, and says
    so. Symbol-resolution failures are ignored -- the advance is a
    convenience, and snapshotting keeps the working copy mutable
    without it, same as upstream.
    """
    try:
        at = [c.hex() for c in tx.revset(settings, "@")]
        immutable = {c.hex() for c in tx.revset(settings, "immutable()")}
    except Exception:
        return
    if not at or at[0] not in immutable:
        return
    child = tx.new_commit(settings, [pyjj.raw.CommitId(at[0])]).write(repo)
    tx.set_wc_commit(ws.workspace_name, child.id)
    print("Warning: The working-copy commit became immutable; a new commit "
          "has been created on top of it.", file=sys.stderr)


def _finish(tx: pyjj.raw.Transaction, description: str, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, base_repo: pyjj.raw.ReadonlyRepo, *,
            delete_abandoned_bookmarks: bool = False, restore_descendants: bool = False,
            rebase: bool = True, trial: argparse.Namespace | None = None,
            fast_forward_only: bool = True, refusable: bool | None = None,
            report: Callable[[int], None] | None = None) -> pyjj.raw.ReadonlyRepo | None:
    """Commit the transaction, then mirror the real CLI's
    transaction-finish behavior: when a rewrite moved the working-copy
    commit (e.g. an abandon or rebase rebased it), update the on-disk
    working copy to match.

    `restore_descendants` is `--restore-descendants`: move the
    descendants down without replaying their diffs, so their content
    stays exactly as it was. jj calls one or the other, never both.

    `rebase=False` skips the descendant step entirely, for operations
    that record no rewrites (undo/redo/op restore) -- see
    `_restore_view_command`.

    `trial` is the parsed command line of a command carrying
    `Flag.TRIAL`. Under `--dry-run` or `--abort-on-conflict` it may
    raise `TrialStop` instead of committing; see `_trial`.

    `report` tells the user what the command did, once it is settled and
    not a trial. It is given the number of descendants this rebased, and
    replaces the line that counts them.

    A published trunk moves only forward (`pyjj.fast_forward`) unless
    `--allow-nonff` was passed. `fast_forward_only=False` is for the
    commands where the remote moved it (fetch, import, pull, track).

    Extension `before_write` hooks may refuse, and `after_write` hooks
    observe the written operation. `refusable` (default:
    `fast_forward_only`) is false where the write records what a remote
    already did; `git push` passes it, since `pre_push` gated the send.

    Returns the repository as written, or `None` when nothing changed.
    """
    if refusable is None:
        refusable = fast_forward_only
    if not tx.has_changes():
        print("Nothing changed.", file=sys.stderr)
        return None
    num_rebased = 0
    if rebase:
        if restore_descendants:
            num_rebased = tx.reparent_descendants()
        else:
            num_rebased = tx.rebase_descendants(
                delete_abandoned_bookmarks=delete_abandoned_bookmarks)
    if fast_forward_only and not _ALLOW_NONFF:
        # Before the trial, so `--dry-run` reports the refusal too.
        try:
            pyjj.fast_forward.check(tx, base_repo, settings)
        except pyjj.NonFastForwardError as e:
            raise CommandError(f"{e.message}\nHint: Use --allow-nonff to allow it.") from e
    hooks = _hook_args()
    if pyjj.extensions.has_hooks(pyjj.HookPoint.BEFORE_WRITE, settings):
        context = pyjj.WriteContext(settings, ws, hooks, description=description,
                                    base=base_repo, after=tx, refusable=refusable)
        _run_hooks(pyjj.HookPoint.BEFORE_WRITE, context)
    if trial is not None:
        # Before the advance: its fresh working-copy commit is not part
        # of the rewrite being judged.
        _trial(tx, settings, base_repo,
               dry_run=getattr(trial, "dry_run", False),
               abort_on_conflict=getattr(trial, "abort_on_conflict", False))
    if report is None:
        Status(tx, settings).rebased(num_rebased, PRESERVED if restore_descendants else "")
    else:
        report(num_rebased)
    with ws.git_import_export_lock():
        new_repo = _finish_locked(tx, description, settings, ws, base_repo)
    if _INTEGRATE and pyjj.extensions.has_hooks(pyjj.HookPoint.AFTER_WRITE, settings):
        context = pyjj.WriteContext(settings, ws, hooks, description=description,
                                    base=base_repo, after=new_repo, refusable=False)
        _run_hooks(pyjj.HookPoint.AFTER_WRITE, context, written=True)
    return new_repo


def _finish_locked(tx: pyjj.raw.Transaction, description: str,
                   settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                   base_repo: pyjj.raw.ReadonlyRepo) -> pyjj.raw.ReadonlyRepo:
    """jj's `finish_transaction_locked`: the steps every write ends with,
    once descendants are rebased. The caller holds the Git lock."""
    _advance_if_immutable(tx, settings, ws, base_repo)
    _export_git_refs(tx, ws)
    new_repo = tx.commit(description, integrate=_INTEGRATE)
    moved = _checkout_if_moved(settings, ws, base_repo.view().get(ws.workspace_name))
    if moved is not None:
        _report_working_copy(settings, ws, *moved)
    _report_repo_changes(settings, ws, base_repo, new_repo)
    _report_left_out(new_repo)
    _warn_without_identity(settings)
    return new_repo


def _warn_without_identity(settings: pyjj.raw.UserSettings) -> None:
    missing = [(name, example) for name, value, example in (
        ("name", settings.user_name, "Some One"),
        ("email", settings.user_email, "someone@example.com")) if not value]
    if not missing:
        return
    what = " and ".join(name for name, _example in missing).capitalize()
    print(f"Warning: {what} not configured. Until configured, your commits will be "
          "created with the empty identity, and can't be pushed to remotes.\n"
          "Hint: To configure, run:", file=sys.stderr)
    for name, example in missing:
        print(f'  {PROG} config set --user user.{name} "{example}"', file=sys.stderr)


def _hook_args() -> list[str]:
    return ["pyjj", *(_OPERATION_ARGV or sys.argv[1:])]


def _run_hooks(point: pyjj.HookPoint,
               context: pyjj.WriteContext | pyjj.PushContext | pyjj.WorkspaceAddedContext,
               *, written: bool = False) -> None:
    """Run extension hooks at `point`, as a command's error contract.

    A refusal or a failing hook becomes `CommandError`; `written` says
    the operation already exists, so the message must not claim
    otherwise. A refusal a non-refusable write ignores is a warning.
    """
    try:
        ignored = pyjj.extensions.run_hooks(point, context)
    except pyjj.extensions.ExtensionError as e:
        message = getattr(e, "message", str(e))
        if written:
            message += "\nThe operation was written; the hook ran after it."
        raise CommandError(message) from e
    for reason in ignored:
        print(f"Warning: Extension hook {reason} (ignored: the remote already has this)",
              file=sys.stderr)


def _trial(tx: pyjj.raw.Transaction, settings: pyjj.raw.UserSettings,
           base_repo: pyjj.raw.ReadonlyRepo, *, dry_run: bool,
           abort_on_conflict: bool) -> None:
    """Judge the finished rewrite in `tx`; raise `TrialStop` to drop it.

    `--dry-run` reports and never commits. `--abort-on-conflict` exits 1
    when the rewrite put a commit in conflict that was not before.
    Raising before `tx.commit` drops the transaction unwritten.

    What became visible and what stopped being visible come from
    `pyjj.view_diff`. Matching is by change id, since a rewrite
    replaces the commit id.
    """
    if not (dry_run or abort_on_conflict):
        return
    written, hidden = pyjj.view_diff.written_and_hidden(tx, base_repo, settings)
    written_changes = {c.change_id.reverse_hex() for c in written}
    abandoned = {c.change_id.reverse_hex() for c in hidden} - written_changes
    was_conflicted = {c.change_id.reverse_hex() for c in hidden
                      if c.has_conflict}
    conflicted = [
        c for c in written
        if c.has_conflict and c.change_id.reverse_hex() not in was_conflicted
    ]
    lines = []
    for commit in conflicted:
        first_line = (commit.description.splitlines() or [""])[0]
        lines.append(f"  {commit.change_id.reverse_hex()[:8]} "
                     f"{first_line or '(no description set)'}")

    if dry_run:
        print(f"Would write {len(written)} commits.")
        if abandoned:
            print(f"Would abandon {len(abandoned)} commits.")
        if lines:
            print(f"New conflicts would appear in {len(lines)} commits:")
            print("\n".join(lines))
    elif lines:
        print(f"Error: this would leave {len(lines)} commits in conflict:",
              file=sys.stderr)
        print("\n".join(lines), file=sys.stderr)
        print("Nothing changed.", file=sys.stderr)
    if lines and abort_on_conflict:
        raise TrialStop(1)
    if dry_run:
        raise TrialStop(0)


def _restore_view_command(tx: pyjj.raw.Transaction, description: str, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo) -> None:
    """Shared tail for view-restoring operations (undo/redo/op restore):
    they produce no rewrites to rebase and take their operation description
    verbatim from the binding -- for undo/redo it encodes the target op so
    future stack jumps keep working."""
    _finish(tx, description, settings, ws, repo, rebase=False)


# -- commands --------------------------------------------------------------

def _changed_files(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, from_commit: pyjj.raw.Commit, to_commit: pyjj.raw.Commit) -> dict[str, tuple[bytes | None, bytes | None]]:
    """{path: (before_bytes_or_absent, after_bytes_or_absent)} for the diff
    between two commits, using the same sentinel-absence convention the
    diff-editor protocol needs."""
    changed: dict[str, tuple[bytes | None, bytes | None]] = {}
    for entry in from_commit.diff(to_commit):
        path = entry.path

        def read(commit: pyjj.raw.Commit, p: str = path) -> bytes | None:
            return commit.read_file(p) if commit.file_exists(p) else None

        changed[path] = (read(from_commit), read(to_commit))
    return changed

def _split_changed(changed: Mapping[str, tuple[bytes | None, bytes | None]]) -> tuple[FileBytes, FileBytes]:
    """Unpack `_changed_files` output into `(before, after)` dicts.

    The sentinel-absence convention (`None` for a side that holds no
    such path) is what the diff-editor protocol reads, so every unpack
    has to agree -- this is the one place that knows it.
    """
    before = {path: before for path, (before, _after) in changed.items()}
    after = {path: after for path, (_before, after) in changed.items()}
    return before, after

def _render_or_error(template: Template, context: Mapping[str, object]) -> str | None:
    """Render a template row, or print jj's render failure.

    Returns the rendered text, or `None` after flushing stdout and
    printing `Error: template render failed: ...` -- call sites return
    1 on `None`. The template language, context vocabulary, and output
    bytes are untouched; only the failure edge is shared.
    """
    try:
        return template.render(context)
    except CommandError as e:
        sys.stdout.buffer.flush()
        print_error(e)
        return None

def _rev(args: argparse.Namespace, attr: str, default: str = "@") -> str:
    """A revision argument with jj's default.

    `args.X or "@"` is spelled at ~25 call sites with occasional
    `getattr`-vs-direct drift; the default lives here once. How the
    value resolves (`_resolve_one` vs `_resolve_all`) stays at the
    call site.
    """
    value = getattr(args, attr, None)
    return value if value else default

def _run_diff_tool(settings: pyjj.raw.UserSettings, tool: str, before: FileBytes, after: FileBytes) -> FileBytes:
    """The merge-tools edit protocol: materialize $left/$right temp dirs
    holding exactly the changed paths (left = before, read-only in spirit;
    right = editable), invoke merge-tools.<tool>.edit-args with the
    placeholders substituted, then snapshot the RIGHT directory --
    surviving files carry their edited bytes, deleted files become None,
    and brand-new files are picked up too."""
    args_tmpl = settings.get_string_list(f"merge-tools.{tool}.edit-args")
    if args_tmpl is None:
        # jj's ExternalMergeTool default, for a tool with no entry.
        args_tmpl = ["$left", "$right"]
    # The program is merge-tools.<name>.program (default: the tool name,
    # resolved via PATH), mirroring upstream's ExternalMergeTool.
    program = settings.get_string(f"merge-tools.{tool}.program") or tool
    with tempfile.TemporaryDirectory(prefix="pyjj-diff-") as td:
        left_dir = Path(td) / "left"
        right_dir = Path(td) / "right"
        for base, files in ((left_dir, before), (right_dir, after)):
            for rel, content in files.items():
                p = base / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                if content is not None:
                    p.write_bytes(content)
        argv = [program] + [
            arg.replace("$left", str(left_dir))
            .replace("$right", str(right_dir))
            .replace("$output", str(right_dir))
            for arg in args_tmpl
        ]
        try:
            subprocess.run(argv, check=True)
        except subprocess.CalledProcessError as e:
            raise CommandError(
                "Failed to edit diff\n"
                f"Caused by: Tool exited with {exit_status(e.returncode)} "
                "(run with --debug to see the exact invocation)") from None

        selections: dict[str, bytes | None] = {}
        for rel in set(before) | set(after):
            rp = right_dir / rel
            selections[rel] = rp.read_bytes() if rp.exists() else None
        for p in right_dir.rglob("*"):
            if p.is_file():
                rel = p.relative_to(right_dir).as_posix()
                if rel not in selections:
                    selections[rel] = p.read_bytes()
        return selections

def _selection_is_empty(selections: FileBytes, before: FileBytes) -> bool:
    """True when every path ended up identical to its before-state."""
    for rel, content in selections.items():
        if content != before.get(rel):
            return False
    return True

def exit_status(returncode: int) -> str:
    """Rust's `ExitStatus`, as jj's messages print it."""
    if returncode < 0:
        return f"signal: {-returncode}"
    return f"exit status: {returncode}"


def _merge_marker_len(materialized: bytes) -> int:
    """The marker length jj would have chosen to render this conflict
    (max of the 7-char minimum and the longest marker run actually
    present) -- used for the $marker_length substitution."""
    longest = 7
    for line in materialized.split(b"\n"):
        if line.startswith(b"<"):
            longest = max(longest, len(line) - len(line.lstrip(b"<")))
    return longest

def _run_merge_tool(settings: pyjj.raw.UserSettings, tool: str, sides: Mapping[str, bytes | bool], path: str,
                    edits_markers: bool, materialized: bytes) -> bytes:
    """The 3-way merge-tool protocol for one conflicted file: materialize
    $base/$left/$right (read-only) plus $output into a temp dir named like
    upstream's (`{role}_{filename}`), invoke
    merge-tools.<tool>.program with merge-args substituted, and return the
    output file's final bytes. The caller decides whether those bytes mean
    full resolution, partial markers, or an unchanged no-op."""
    args_tmpl = settings.get_string_list(f"merge-tools.{tool}.merge-args")
    if not args_tmpl:
        raise CommandError(
            f"No merge-args configured for merge tool '{tool}' "
            "(set merge-tools.<name>.merge-args)"
        )
    program = settings.get_string(f"merge-tools.{tool}.program") or tool
    filename = PurePosixPath(path).name or "file"
    with tempfile.TemporaryDirectory(prefix="jj-resolve-") as td:
        roles = {
            "base": cast("bytes", sides["base"]),
            "left": cast("bytes", sides["left"]),
            "right": cast("bytes", sides["right"]),
            "output": materialized if edits_markers else b"",
        }
        variables = {}
        for role, content in roles.items():
            p = Path(td) / f"{role}_{filename}"
            p.write_bytes(content)
            if role != "output":
                p.chmod(0o444)
            variables[f"${role}"] = str(p)
        variables["$path"] = path
        variables["$marker_length"] = str(_merge_marker_len(materialized))
        argv = [program] + [
            arg.replace("$base", variables["$base"])
            .replace("$left", variables["$left"])
            .replace("$right", variables["$right"])
            .replace("$output", variables["$output"])
            .replace("$path", variables["$path"])
            .replace("$marker_length", variables["$marker_length"])
            for arg in args_tmpl
        ]
        proc = subprocess.run(argv)
        if proc.returncode != 0:
            # jj's `ExternalToolError::ToolAborted`.
            raise CommandError(f"Tool exited with {exit_status(proc.returncode)} "
                               "(run with --debug to see the exact invocation)")
        return Path(variables["$output"]).read_bytes()



def _jj_config_get(key: str, cwd: str | None = None) -> str | None:
    """Read one dotted config key the way `jj` itself does, repo config
    included.

    `UserSettings` does not load repo config on purpose (see AGENTS.md's
    Config section). `jj` keeps repo config outside the repo: the id in
    `.jj/repo/config-id` names a directory under the user's config dir.
    That indirection is `jj_lib::secure_config`. Do not copy it here --
    ask `jj` for the value instead, so pyjj follows the same rules.

    `jj config get` prints the raw string with no TOML quotes, so the
    value needs no unquoting."""
    try:
        result = subprocess.run(
            ["jj", "config", "get", key],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    value = result.stdout
    if value.endswith("\n"):
        value = value[:-1]
    return value or None

def _pyjj_template(settings: pyjj.raw.UserSettings, name: str, cwd: str | None = None) -> str | None:
    """Look up `pyjj.templates.<name>`: user config first, then repo config."""
    key = f"pyjj.templates.{name}"
    try:
        value = settings.get_string(key)
    except pyjj.JjError:
        value = None
    if value is not None:
        return value
    return _jj_config_get(key, cwd)


def _tracking_distance_spans(repo: pyjj.raw.ReadonlyRepo, remote_ids: Sequence[pyjj.raw.CommitId], local_ids: Sequence[pyjj.raw.CommitId]) -> list[Span]:
    """How far a tracked remote sits from its local ref, in the pieces
    jj labels it in.

    This is jj's `format_tracked_remote_ref_distances`. Only the count
    carries a label; the words around it are plain.
    """
    parts = _tracking_counts(repo, remote_ids, local_ids)
    if not parts:
        return []
    out = [(" (", "")]
    for index, (word, count, exact) in enumerate(parts):
        if index:
            out.append((", ", ""))
        out.append((f"{word} by " if exact else f"{word} by at least ", ""))
        out.append((str(count),
                    f"tracking_{word}_count "
                    + ("exact" if exact else "lower")))
        out.append((" commits", ""))
    out.append((")", ""))
    return out


def _tracking_counts(repo: pyjj.raw.ReadonlyRepo, remote_ids: Sequence[pyjj.raw.CommitId], local_ids: Sequence[pyjj.raw.CommitId]) -> list[tuple[str, int, bool]]:
    """How far a tracked remote ref sits from the local ref, jj's way.

    Ahead counts the commits the remote ref reaches and the local one
    does not. Behind counts the other way. jj drops a zero count, and
    never singularizes "commits".

    A count is a size hint: exact when its bounds meet, and a lower
    bound otherwise, which jj words as "at least N". Returns
    `(word, count, exact)` for each non-zero direction.
    """
    if not local_ids:
        # The local ref is gone, so there is nothing to measure against.
        return []
    out: list[tuple[str, int, bool]] = []
    for word, wanted, unwanted in (
        ("ahead", remote_ids, local_ids),
        ("behind", local_ids, remote_ids),
    ):
        lower, upper = repo.walk_revs_count(wanted, unwanted)
        if upper == 0:
            continue
        out.append((word, lower, upper == lower))
    return out


def _formatter(settings: pyjj.raw.UserSettings | None = None) -> Formatter:
    """This command's stdout, with jj's label stack over it."""
    return Formatter(sys.stdout, use_color(settings))


def _print_ref(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, ref: ListedRef, template: Template | None = None,
               tracked: Sequence[tuple[RemoteRef, Sequence[pyjj.raw.CommitId]]] = (), *,
               kind: str = "bookmark", fmt: Formatter | None = None) -> None:
    """One listing item: a ref, then the remote refs that follow it.

    jj renders bookmarks and tags from the same `format_commit_ref`, so
    this serves both listings; `kind` is which, and it is a label as
    well as a word. A plain ref is `name: <commit summary>`. A deleted
    one is `name (deleted)`, with no colon. A conflicted one heads a
    block, then lists the commits it moved away from with `-` and the
    ones it moved to with `+`. A remote ref that no local ref follows
    heads its own item, named `name@remote`.

    Each tracked remote ref follows its local ref, indented, named by
    the remote alone, and carrying how far it sits from that local ref.
    A tracked remote that the local ref has not reached yet reads
    `(not created yet)` rather than `(deleted)`.

    The summaries carry no ref names of their own: jj passes an empty
    ref list, since the name is already the line's subject.
    """
    own = fmt is None
    if own:
        fmt = Formatter(sys.stdout, False)
    fmt.push(f"{kind}_list")
    remotes: RemoteState = remote_state(repo, kind) if template is not None else {}

    def spans(pieces: Iterable[Span]) -> None:
        for text, labels in pieces:
            fmt.write(text, *labels.split())

    # jj wraps a working-copy commit's summary in `working_copy`, which
    # is what turns its two ids bright and the whole row bold. A ref
    # pointing at `@` is common enough that leaving it out shows.
    wc_ids = set(repo.view().values())

    def summary(commit_id: pyjj.raw.CommitId, under: str) -> None:
        commit = repo.get_commit(commit_id)
        labels = under.split()
        if commit_id.hex() in wc_ids:
            labels.append("working_copy")
        with fmt.labeled(*labels):
            spans(_commit_summary_spans(repo, settings, commit, []))

    def line(commit_id: pyjj.raw.CommitId, head: Callable[[], None] | None = None, prefix: str = "",
             under: str = "normal_target") -> None:
        if template is not None:
            commit = repo.get_commit(commit_id)
            context = _commit_context(repo, settings, commit, [])
            context["name"] = ref.name
            # The prose path computes the tracking distance and writes
            # it as words. A template gets the numbers instead, since
            # no revset can reach them (see `remote_state`).
            context["remotes"] = remotes.get(ref.name, [])
            context["unpushed"] = unpushed(remotes, ref.name)
            fmt.write(prefix + template.render(context) + "\n")
            return
        if head is not None:
            head()
            fmt.write(": ")
        else:
            fmt.write(prefix, *under.split())
        summary(commit_id, under)
        fmt.write("\n")

    def targets(item: ListedRef, head: Callable[[], None], absent: str = " (deleted)") -> None:
        if getattr(item, "has_conflict", False):
            head()
            fmt.write(" ")
            fmt.write("(conflicted)", "conflict")
            fmt.write(":\n")
            sides = (("  - ", "removed_targets map join", item.removed_targets),
                     ("  + ", "added_targets map join", item.added_targets))
            for prefix, under, side in sides:
                for commit_id in side:
                    if commit_id is not None:
                        line(commit_id, prefix=prefix, under=under)
                    else:
                        fmt.write(prefix + "(absent)", *under.split())
                        fmt.write("\n")
        elif item.target_ids:
            line(item.target_ids[0], head=head)
        else:
            head()
            fmt.write(absent)
            fmt.write("\n")

    remote = getattr(ref, "remote", None)
    if remote is None:
        name = [(pyjj.ref_names.symbol(ref.name), f"{kind} name")]
    else:
        name = [(pyjj.ref_names.symbol(ref.name), kind), ("@", kind), (pyjj.ref_names.symbol(remote), f"{kind} remote")]
    targets(ref, lambda: spans(name))

    for remote_ref, local_ids in tracked:
        head = [("  ", ""), ("@", kind), (pyjj.ref_names.symbol(remote_ref.remote), f"{kind} remote")]
        # jj counts the distance only to a remote ref that exists.
        if remote_ref.target_ids or remote_ref.has_conflict:
            head += _tracking_distance_spans(repo, remote_ref.target_ids, local_ids)
        targets(remote_ref, lambda head=head: spans(head),
                absent=" (not created yet)")
    fmt.pop()
    if own:
        fmt.close()


def _write_lines(
        fmt: Formatter, lines: Iterable[Iterable[tuple[str, str | Iterable[str]]]],
        base: str = "",
) -> None:
    """Each line's spans, then the newline jj writes under no labels.

    jj ends a line in two steps: back to the row's own labels, then the
    newline under none at all. `render_block` does the same for a
    buffered row; this is the streaming form.
    """
    under = base.split()
    for line in lines:
        for text, labels in line:
            fmt.write(text, *under, *_labels(labels))
        fmt.sync(*under)
        fmt.write("\n")


def _conflict_spans(commit: pyjj.raw.Commit, to_ui_path: UiPath,
                    only: Container[str] | None = None) -> list[SpanLine]:
    """The paths jj lists under its unresolved-conflicts warning.

    Each reads `<path> <n>-sided conflict`, and names anything in the
    conflict that is not a plain file, because those are what stop `jj
    resolve` and a diff from working. Those parts are `difficult` and
    print red. Deletions are counted but stay `normal`: they interfere
    with neither.

    The path column is padded to the longest path, capped at 32, plus
    three -- jj's width, so a long path does not push every other line
    across the terminal -- and then a separator space, which jj writes
    after the padding rather than as part of it. `only` narrows the list
    to those repo paths, and the width to them, as `jj resolve --list`
    does.
    """
    entries = [e for e in commit.conflicted_paths()
               if only is None or e[0] in only]
    if not entries:
        return []
    paths = [to_ui_path(path) for path, _, _, _ in entries]
    width = min(max(len(p) for p in paths), 32) + 3
    lines: list[SpanLine] = []
    for path, (_, sides, adds, objects) in zip(paths, entries):
        # The path stays plain; everything after it is the description.
        described = "conflict_description"
        parts = [(name, f"{described} difficult") for name in objects]
        deletions = sides - adds
        if deletions:
            # Sorted with the objects, and a leading digit sorts first.
            parts.insert(0, (f"{deletions} deletion"
                             f"{'' if deletions == 1 else 's'}",
                             f"{described} normal"))
        spans = [(f"{path:<{width}} ", ""),
                 (f"{sides}-sided",
                  f"{described} difficult" if sides > 2
                  else f"{described} normal"),
                 (" conflict", described)]
        if parts:
            spans.append((" including ", described))
            for index, (text, label) in enumerate(parts):
                if index:
                    spans.append((", " if index < len(parts) - 1
                                  else " and ", described))
                spans.append((text, label))
        lines.append(spans)
    return lines


def _conflict_lines(commit: pyjj.raw.Commit, to_ui_path: UiPath) -> list[str]:
    """`_conflict_spans` as plain text."""
    return ["".join(text for text, _labels in line)
            for line in _conflict_spans(commit, to_ui_path)]


def _commit_context(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, bookmarks: Sequence[str] | None = None) -> dict[str, object]:
    """The variables a listing's Jinja template can use for one commit.

    Every listing offers the same names, so a template written for one
    reads the same in another. Short ids carry jj's shortest-unique
    prefix with an eight-character floor, and the change id is jj's
    reverse-hex spelling -- the one a reader can paste back.
    """
    if bookmarks is None:
        bookmarks = _bookmarks_by_commit(repo).get(commit.id.hex(), [])
    description = commit.description.splitlines()[0] if commit.description else ""
    return {
        "commit": commit,
        "change_id": commit.change_id.reverse_hex(),
        "change_id_short": _short_id(
            commit.change_id.reverse_hex(),
            repo.shortest_change_id_prefix_len(commit.change_id, settings),
        ),
        "commit_id": commit.id.hex(),
        "commit_id_short": _short_id(
            commit.id.hex(),
            repo.shortest_commit_id_prefix_len(commit.id, settings),
        ),
        "author": commit.author.name or commit.author.email or "",
        "author_name": commit.author.name or "",
        "author_email": commit.author.email or "",
        "committer_name": commit.committer.name or "",
        "committer_email": commit.committer.email or "",
        "datetime": _format_timestamp(commit.committer.timestamp),
        # jj's keyword: the whole message, as stored. A script that reads
        # it and passes it back to `describe` must not lose the body.
        "description": commit.description,
        "subject": description or "(no description set)",
        "description_full": commit.description.strip() or "(no description set)",
        "bookmarks": bookmarks,
        "bookmarks_str": " ".join(bookmarks),
        "empty": _is_empty(repo, commit),
        "conflict": commit.has_conflict,
        "summary": _commit_summary(repo, settings, commit, bookmarks),
    }


@functools.cache
def _row_template_class() -> type[Template]:
    """A Jinja template whose render failure is a `CommandError`.

    Every listing renders through this class, so an undefined name or
    a failing filter ends as `Error: template render failed: ...` and
    exit 1 in every command, not only where a call site remembered to
    catch it. Built lazily: importing Jinja costs every `--help`.
    """
    from jinja2 import Template as JinjaTemplate

    class RowTemplate(JinjaTemplate):
        @override
        def render(self, *args: Any, **kwargs: Any) -> str:
            try:
                return super().render(*args, **kwargs)
            except Exception as e:
                sys.stdout.flush()
                raise CommandError(f"template render failed: {e}") from None

    return RowTemplate


def _compile_template(template_str: str) -> Template:
    """Compiles one Jinja template the way pyjj-cli's listings expect.

    Sandboxed on purpose: a context binds live `Commit` objects, so
    plain attribute traversal would reach further than a template needs.
    `StrictUndefined` turns a misspelled variable into an error rather
    than a silently blank column.
    """
    from jinja2 import StrictUndefined
    from jinja2.sandbox import SandboxedEnvironment

    env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)
    env.template_class = _row_template_class()
    def short(value: Any, n: int = 8) -> Any:
        return value[:n] if isinstance(value, str) else value

    env.filters["short"] = short
    return env.from_string(template_str)


def _resolve_template(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, args: argparse.Namespace, name: str, builtins: Mapping[str, str] | None = None) -> Template | None:
    """The template a listing should render, or `None` for its default.

    jj drives each listing from a named entry under `[templates]`, and
    pyjj-cli uses Jinja for the same job, under `pyjj.templates.<name>`.
    A `-T` argument may be

    - one of jj's builtin template names, mapped to a Jinja equivalent
      by the caller's `builtins`,
    - a bare word, which names `pyjj.templates.<that word>`,
    - or a raw Jinja template.

    With no `-T`, the configured `pyjj.templates.<name>` applies if it
    is set, so a user can change a listing's shape once rather than on
    every command line.
    """
    template_str = getattr(args, "template", None)
    if not template_str:
        template_str = _pyjj_template(settings, name, cwd=ws.workspace_root)
    elif builtins and template_str in builtins:
        template_str = builtins[template_str]
    elif "{{" not in template_str and " " not in template_str and "\n" not in template_str:
        from_config = _pyjj_template(settings, template_str, cwd=ws.workspace_root)
        if from_config:
            template_str = from_config
        else:
            _refuse_jj_template(template_str)
    elif "{{" not in template_str and "{%" not in template_str:
        _refuse_jj_template(template_str)
    if not template_str:
        return None
    return _compile_template(template_str)


_JJ_TEMPLATE_SYNTAX: Final = re.compile(r"^\w+(\.\w+(\(\))?)*\Z|\+\+|\w\.\w+\(")


def _refuse_jj_template(text: str) -> None:
    """Fail on a `-T` written in jj's template language. Jinja prints
    text with no `{{ }}` as it stands, once per row, which reads as
    output: `-T description` once replaced a commit message with the
    word "description" (#42)."""
    if not _JJ_TEMPLATE_SYNTAX.search(text):
        return
    example = (f"{{{{ {text} }}}}" if re.fullmatch(r"\w+", text)
               else "{{ change_id_short }} {{ description }}")
    raise CommandError(
        f"-T takes a Jinja template, and `{text}` is jj's template language; "
        "it would print as literal text.\n"
        f"Hint: Put fields in braces, as in `{example}`.")


def _restore_what(
        args: argparse.Namespace,
) -> list[Literal["repo", "remote_tracking"]] | None:
    """`--what` for `op restore`/`op revert`, in the binding's spelling.

    jj takes `repo` and `remote-tracking` (can be repeated, default
    both); the binding wants `remote_tracking` with an underscore.
    Anything else fails with jj's own invalid-value wording rather
    than argparse's, so the message names the flag the way jj does.
    `None` means the flag was absent, which the binding reads as both.
    """
    values = getattr(args, "what", None)
    if not values:
        return None
    translated: list[Literal["repo", "remote_tracking"]] = []
    for value in values:
        if value == "repo":
            translated.append("repo")
        elif value == "remote-tracking":
            translated.append("remote_tracking")
        else:
            raise CommandError(
                f"invalid value {value!r} for '--what <WHAT>' "
                "[possible values: repo, remote-tracking]"
            )
    return translated


# The bar after a file's line count is scaled to fit the terminal in jj.
# pyjj draws it at a fixed width instead: the histogram is decoration,
# and a width that depends on the terminal makes output that scripts
# cannot rely on.
_STAT_BAR_WIDTH = 32


_SUMMARY_STATUS_CHARS = {
    "added": "A",
    "removed": "D",
    "modified": "M",
    "executable": "M",
    "copied": "C",
    "renamed": "R",
}


# jj labels a summary row by its status, and colours it from that.
_SUMMARY_STATUS_LABELS = {
    "added": "added",
    "removed": "removed",
    "modified": "modified",
    "executable": "modified",
    "copied": "copied",
    "renamed": "renamed",
}


class _PathEntry(Protocol):
    """What the `--summary` and `--types` listings read from a changed path."""

    @property
    def path(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def before_type(self) -> str: ...
    @property
    def after_type(self) -> str: ...


class _StatEntry(Protocol):
    """What the `--stat` histogram reads from a changed path."""

    @property
    def path(self) -> str: ...
    @property
    def added(self) -> int | None: ...
    @property
    def removed(self) -> int | None: ...
    @property
    def bytes_delta(self) -> int: ...


def _summary_spans(entries: Iterable[_PathEntry], to_ui_path: UiPath | None = None) -> list[SpanLine]:
    """`jj diff --summary`'s lines: one status letter, a space, the path.

    jj has no separate letter for a mode-only change, so an
    `"executable"` entry reads as modified, which is what jj prints for
    it -- and colours it as.
    """
    to_ui_path = to_ui_path or (lambda path: path)
    return [[(f"{_SUMMARY_STATUS_CHARS[e.status]} {to_ui_path(e.path)}",
              _SUMMARY_STATUS_LABELS[e.status])] for e in entries]


def _summary_lines(entries: Iterable[_PathEntry], to_ui_path: UiPath | None = None) -> list[str]:
    """`_summary_spans` as plain text."""
    return ["".join(text for text, _labels in line)
            for line in _summary_spans(entries, to_ui_path)]


def _print_summary(entries: Iterable[_PathEntry], to_ui_path: UiPath | None = None, settings: pyjj.raw.UserSettings | None = None) -> None:
    """The summary listing, coloured the way jj colours it."""
    lines = _summary_spans(entries, to_ui_path)
    if lines:
        print(render_block(lines, "diff summary", use_color(settings)))


def _types_spans(entries: Iterable[_PathEntry], to_ui_path: UiPath | None = None) -> list[SpanLine]:
    """`jj diff --types`: what each path is before and after.

    Two characters, one a side, then the path. jj answers "what is it"
    here, not "what happened to it", so a symlink that became a regular
    file reads `LF` where the summary reads `M`. Every row carries the
    same `modified` label whatever the two characters say.
    """
    to_ui_path = to_ui_path or (lambda path: path)
    return [[(f"{e.before_type}{e.after_type} {to_ui_path(e.path)}",
              "modified")] for e in entries]


def _print_types(entries: Iterable[_PathEntry], to_ui_path: UiPath | None = None, settings: pyjj.raw.UserSettings | None = None) -> None:
    """The types listing, coloured the way jj colours it."""
    lines = _types_spans(entries, to_ui_path)
    if lines:
        print(render_block(lines, "diff types", use_color(settings)))


def _relative_path(from_dir: Path, to: Path) -> str:
    """jj's `file_util::relative_path`.

    `os.path.relpath` is not the same function. It walks up with `..`
    however far it has to; jj gives up and prints the absolute path when
    the two share no prefix at all, which happens when `-R` names a
    workspace the current directory is nowhere near.
    """
    for i, base in enumerate([from_dir, *from_dir.parents]):
        if not to.is_relative_to(base):
            continue
        suffix = to.relative_to(base)
        if i == 0:
            return "." if str(suffix) == "." else str(suffix)
        return str(Path(*([".."] * i), suffix))
    return str(to)


def _ui_path_formatter(ws: pyjj.raw.Workspace) -> UiPath:
    """How this invocation spells a repo-relative path back to the user.

    jj prints paths relative to the current directory, not to the
    workspace root, so `jj status` run in a subdirectory names a file
    there by its bare name. The parity harness always runs at the
    workspace root, where the two spellings agree, so it cannot see this
    -- the repo-discovery tests are what catch it.
    """
    cwd = Path.cwd()
    root = Path(ws.workspace_root)
    return lambda path: _relative_path(cwd, root / path)


def _cli_paths(ws: pyjj.raw.Workspace, paths: Iterable[str] | None) -> list[str]:
    """Path arguments as jj reads them: relative to the current
    directory, or absolute, never relative to the workspace root.

    Every repo-path binding takes repo-relative paths, so each command
    converts its arguments here first. A path outside the workspace
    raises `JjError`, as jj refuses it.
    """
    if not paths:
        return []
    return pyjj.raw.parse_file_paths(ws.workspace_root, os.getcwd(), list(paths))


def _cli_fileset(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                 patterns: Iterable[str] | None) -> pyjj.raw.Fileset | None:
    """`<FILESETS>` arguments as jj reads them: each a fileset expression
    (`glob:"*.md"`, `a | b`, `~x`), a bare path relative to the current
    directory, all of them unioned. `None` when none were given.

    Every path-filtering binding takes the result in place of a list.
    A command whose argument is one `<PATH>` uses `_cli_paths` instead.
    """
    if not patterns:
        return None
    return pyjj.raw.Fileset(settings, ws.workspace_root, list(patterns), os.getcwd())


def _warn_unmatched_paths(ws: pyjj.raw.Workspace, fileset: pyjj.raw.Fileset | None,
                          commits: Iterable[DiffSide]) -> None:
    """jj's `print_unmatched_explicit_paths`: name each explicit path of
    `fileset` absent from every one of `commits`' trees. A directory
    counts as present; a pattern such as a glob is never named.

    Callers pass the trees jj's own call site checks, which differ per
    command: `diff` both sides, `split` the target and its parents.
    """
    if fileset is None:
        return
    trees = list(commits)
    missing = [path for path in fileset.explicit_paths()
               if all(commit.file_kind(path) == "absent" for commit in trees)]
    if missing:
        ui_path = _ui_path_formatter(ws)
        print("Warning: No matching entries for paths: "
              + ", ".join(ui_path(path) for path in missing), file=sys.stderr)


def _parent_commits(repo: pyjj.raw.ReadonlyRepo, commit: pyjj.raw.Commit) -> list[pyjj.raw.Commit]:
    """`commit`'s parents, standing in for jj's merged `parent_tree`."""
    return [repo.get_commit(parent) for parent in commit.parent_ids]


def _bookmarks_by_commit(repo: pyjj.raw.ReadonlyRepo, remotes: bool = False) -> dict[str, list[str]]:
    """Bookmark names per commit, keyed by hex commit id.

    `remotes` adds the remote-tracking bookmarks as `name@remote`, which
    is what jj lists in a commit's header. A colocated repository has a
    `git` remote, so an exported bookmark appears twice there -- `main`
    and `main@git`.
    """
    by_commit: dict[str, list[str]] = {}
    for bookmark in repo.bookmarks():
        for target in bookmark.target_ids:
            by_commit.setdefault(target.hex(), []).append(bookmark.name)
    if remotes:
        for bookmark in repo.remote_bookmarks():
            for target in bookmark.target_ids:
                by_commit.setdefault(target.hex(), []).append(bookmark.symbol)
    return by_commit


def _summary_bookmarks(repo: ReadableRepo) -> dict[str, list[str]]:
    """jj's `bookmarks` keyword per commit, keyed by hex commit id."""
    return _summary_refs(repo.bookmarks(), repo.remote_bookmarks())


def _summary_tags(repo: ReadableRepo) -> dict[str, list[str]]:
    """jj's `tags` keyword per commit, keyed by hex commit id."""
    return _summary_refs(repo.tags(), repo.remote_tags())


def _summary_refs(
    local: Sequence[pyjj.raw.Bookmark | pyjj.raw.Tag],
    remote_refs: Sequence[pyjj.raw.RemoteBookmark | pyjj.raw.RemoteTag],
) -> dict[str, list[str]]:
    """The local names, and each remote one unless it is tracked and at
    the local one's target. An untracked `main@origin` shows even where
    `main` points too.
    """
    by_name = {ref.name: ref for ref in local}
    local_targets = {ref.name: list(ref.target_ids) for ref in local}
    remotes: dict[str, list[pyjj.raw.RemoteBookmark | pyjj.raw.RemoteTag]] = {}
    for remote in remote_refs:
        remotes.setdefault(remote.name, []).append(remote)
    by_commit: dict[str, list[str]] = {}
    for name in sorted(set(local_targets) | set(remotes)):
        ref = by_name.get(name)
        if ref is not None:
            # jj's `CommitRef` display: `??` when conflicted, else `*` when a
            # tracked remote is elsewhere; never both.
            synced = all(not r.tracked or list(r.target_ids) == local_targets[name]
                         for r in remotes.get(name, []))
            sigil = "??" if ref.has_conflict else "" if synced else "*"
            for target in local_targets[name]:
                by_commit.setdefault(target.hex(), []).append(pyjj.ref_names.symbol(name) + sigil)
        for remote in sorted(remotes.get(name, []), key=lambda r: r.remote):
            if remote.tracked and list(remote.target_ids) == local_targets.get(name):
                continue
            sigil = "??" if remote.has_conflict else ""
            for target in remote.target_ids:
                by_commit.setdefault(target.hex(), []).append(
                    pyjj.ref_names.symbol(name, remote.remote) + sigil)
    return by_commit


def _short_id(hex_str: str, shortest_len: int) -> str:
    """jj's `shortest(8)`: the unique prefix, but never under 8."""
    return hex_str[: max(8, shortest_len)]


def _short_id_spans(hex_str: str, shortest_len: int, kind: str) -> list[Span]:
    """The same id, split where jj colours it.

    jj labels the unique prefix and the rest apart, so the prefix a
    reader can type stands out from the padding that only makes the
    column eight wide. `kind` is `change_id` or `commit_id`.
    """
    shown = _short_id(hex_str, shortest_len)
    cut = min(shortest_len if shortest_len > 0 else len(shown), len(shown))
    spans = [(shown[:cut], f"{kind} shortest prefix")]
    if shown[cut:]:
        spans.append((shown[cut:], f"{kind} shortest rest"))
    return spans


def _is_empty(repo: ReadableRepo, commit: pyjj.raw.Commit) -> bool:
    """Whether a commit changes nothing, the way jj's `empty()` decides.

    `Commit.is_empty()` answers `False` for a parentless commit, since
    there is nothing to compare against. jj compares against an empty
    tree there instead, so the root commit reads as empty -- and jj
    prints `(empty)` for it.
    """
    if not commit.parent_ids:
        return not commit.list_files()
    return commit.is_empty(repo)


def _local_tz_offset_minutes() -> int:
    """The offset jj's `timestamp.local()` applies.

    jj takes `chrono::Local::now().offset()` -- the offset in force
    *now* -- and stamps it onto every timestamp it prints, rather than
    the offset that was in force when the commit was made. A commit from
    a winter day therefore prints in summer time when read in summer.
    `JJ_TZ_OFFSET_MINS` overrides it.

    This is not a detail worth guessing at: the parity fixture pins its
    commits to 2001 and the suite runs today, so the two rules disagree
    by an hour for half the year.
    """
    override = os.environ.get("JJ_TZ_OFFSET_MINS")
    if override is not None:
        try:
            return int(override)
        except ValueError:
            pass
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


# The units jj's relative times step through, largest first. The month
# and year sizes are the average ones the `timeago` crate uses, so a
# span of "1 month" means the same number of days it does there.
_TIME_UNITS = (
    ("year", 31_556_952_000),
    ("month", 2_629_746_000),
    ("week", 604_800_000),
    ("day", 86_400_000),
    ("hour", 3_600_000),
    ("minute", 60_000),
    ("second", 1_000),
    ("millisecond", 1),
)


def _relative(millis: int, units: Sequence[tuple[str, int]], suffix: str, floor: str) -> str:
    """The largest single unit that fits, or `floor` if none does."""
    for name, size in units:
        if millis >= size:
            count = millis // size
            return f"{count} {name}{'' if count == 1 else 's'}{suffix}"
    return floor


def _ago(millis_since_epoch: int) -> str:
    """How long ago a timestamp was, the way `jj`'s `.ago()` says it.

    jj stops at whole seconds here, so anything more recent reads as
    "now" rather than as a count of milliseconds.
    """
    import time

    return _relative(int(time.time() * 1000) - millis_since_epoch,
                     _TIME_UNITS[:-1], " ago", "now")


def _duration(start_millis: int, end_millis: int) -> str:
    """How long an operation lasted, the way jj's `.duration()` says it.

    jj measures down to microseconds here, so a span this short reports
    itself as such rather than as zero. Timestamps carry milliseconds,
    so any operation that starts and ends within one takes this floor.
    """
    return _relative(end_millis - start_millis, _TIME_UNITS, "",
                     "less than a microsecond")


def _format_timestamp(timestamp: pyjj.raw.Timestamp, century: bool = True) -> str:
    """jj's `format_timestamp`: the local time, to the second.

    `century=False` is the shorter spelling pyjj-cli's listings use --
    two-digit year, no seconds -- which `log` prints by choice rather
    than to match jj.
    """
    moment = datetime.fromtimestamp(
        timestamp.millis_since_epoch / 1000, timezone.utc
    )
    zone = timezone(timedelta(minutes=_local_tz_offset_minutes()))
    local = moment.astimezone(zone)
    if century:
        return local.strftime("%Y-%m-%d %H:%M:%S")
    return local.strftime("%y-%m-%d %H:%M")


def _detailed_signature(signature: pyjj.raw.Signature) -> str:
    """jj's `format_detailed_signature`: name, angle-bracketed email and
    the timestamp in parentheses, with a placeholder for either half
    that is missing."""
    name = signature.name or "(no name set)"
    email = signature.email or "(no email set)"
    return f"{name} <{email}> ({_format_timestamp(signature.timestamp)})"


def _signature_spans(signature: pyjj.raw.Signature, kind: str) -> list[Span]:
    """jj's `format_detailed_signature`, in labelled pieces.

    The name, the email in angle brackets and the timestamp in
    parentheses. The brackets and parentheses are not part of any field,
    so only the field itself takes a colour. `kind` is `author` or
    `committer`.
    """
    email = signature.email or ""
    local, _, domain = email.partition("@")
    # A signature with no name reads as a placeholder, and jj labels it
    # one -- the same label its missing email carries, and so the same
    # colour. Only the root commit has neither.
    name = ((signature.name, f"{kind} name") if signature.name
            else ("(no name set)", f"{kind} name placeholder"))
    spans = [name, (" <", "")]
    if email:
        spans.append((local, f"{kind} email local"))
        if domain:
            spans.append(("@", f"{kind} email"))
            spans.append((domain, f"{kind} email domain"))
    else:
        spans.append(("(no email set)", f"{kind} email placeholder"))
    spans.append(("> (", ""))
    spans.append((_format_timestamp(signature.timestamp),
                  f"{kind} timestamp local format"))
    spans.append((")", ""))
    return spans


def _indent(text: str, prefix: str = "    ") -> str:
    """jj's `indent`: every non-empty line gets the prefix.

    A blank line stays blank rather than becoming four spaces, so a
    description with a paragraph break has no trailing whitespace in it.
    """
    return "\n".join(prefix + line if line else line for line in text.split("\n"))


def _immutable_ids(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commits: Iterable[pyjj.raw.Commit]) -> set[str]:
    """Which of `commits` jj refuses to rewrite.

    jj asks this once per row, to decide whether the row reads
    `immutable` or `mutable` -- which is a colour, and a graph glyph.
    Evaluating `immutable()` on its own would walk the whole of trunk,
    so the question is narrowed to the rows on screen first.

    A hidden commit is never in the set, and naming one in a revset is
    not always allowed, so those are dropped before asking.
    """
    ids = [commit.id.hex() for commit in commits
           if not commit.is_hidden(repo)]
    if not ids:
        return set()
    expression = "immutable() & (" + "|".join(ids) + ")"
    try:
        return {commit.id.hex()
                for commit in repo.revset(settings, expression)}
    except (pyjj.JjError, CommandError):
        return set()


def _commit_kind(repo: pyjj.raw.ReadonlyRepo, commit: pyjj.raw.Commit, wc_ids: Container[str] = (), immutable_ids: Container[str] = ()) -> str:
    """jj's outer label on a log row: what kind of commit this is.

    `builtin_log_compact` wraps a whole row in these, and the palette
    reads them -- a working copy is bold, an immutable commit is cyan,
    and the same field under each takes a different colour.
    """
    parts = []
    if commit.id.hex() in wc_ids:
        parts.append("working_copy")
    parts.append("immutable" if commit.id.hex() in immutable_ids
                 else "mutable")
    if commit.has_conflict:
        parts.append("conflicted")
    return " ".join(parts)


def _commit_glyph(kind: str) -> str:
    """jj's `builtin_log_node`: the glyph says what kind of commit it is.

    It reads the same labels `_commit_kind` builds, so the drawing and
    the colours never disagree.
    """
    for name, glyph in (("working_copy", "@"), ("immutable", "◆"),
                        ("conflicted", "×")):
        if name in kind.split():
            return glyph
    return "○"


def _change_id_spans(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                     commit: pyjj.raw.Commit, kw: str = "") -> tuple[list[Span], str]:
    """A row's change id, and `hidden` or `divergent` when one applies.

    A hidden or divergent version carries its offset, `/2`, because the
    bare change id names the visible one and jj resolves
    `<change id>/2` as a revset. `kw` is `_commit_header_spans`'s.
    """
    under = " ".join(part for part in (kw, "change_offset") if part)
    hidden = commit.is_hidden(repo)
    divergent = not hidden and commit.is_divergent(repo)
    marker = "hidden" if hidden else "divergent" if divergent else ""
    change = [(text, f"{marker} {' '.join(p for p in (kw, labels) if p)}".strip())
              for text, labels in _short_id_spans(
                  commit.change_id.reverse_hex(),
                  repo.shortest_change_id_prefix_len(commit.change_id, settings),
                  "change_id")]
    if marker:
        offset = commit.change_offset(repo)
        if offset is not None:
            change.append(("/", f"{marker} change_offset"))
            change.append((str(offset), f"{marker} {under}"))
    return change, marker


def _ref_name_spans(name: str, label: str) -> list[Span]:
    """One name from `_summary_refs`, labelled as jj's `CommitRef`:
    the name under `<label> name`, a `??` or `*` sigil under `label`."""
    bare = name.removesuffix("??").removesuffix("*")
    spans: list[Span] = [(bare, f"{label} name")]
    if bare != name:
        spans.append((name[len(bare):], label))
    return spans


def _commit_header_spans(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, *, kw: str = "",
                         bookmarks: Iterable[str] = (), tags: Iterable[str] = (),
                         working_copies: Iterable[str] = (),
                         author: str | None = None, timestamp: str | None = None) -> LooseSpans:
    """jj's `format_short_commit_header`: the first line of a log row.

    The change id with its offset, the author's email, the committer's
    timestamp, any names on the commit, the commit id, and the markers
    that say the commit is hidden, divergent or conflicted.

    `kw` is the keyword the template reached the commit through. jj
    labels a keyword access with its own name, so `evolog` -- where the
    commit is the entry's `commit` field -- carries one more label than
    `log`, where the commit is the row itself. `author` replaces the
    email with a plain string, and `timestamp` replaces the full
    stamp, which is what pyjj-cli's own default prints.
    """
    def under(*names: str) -> str:
        return " ".join(part for part in (kw, *names) if part)

    change, marker = _change_id_spans(repo, settings, commit, kw)

    if author is not None:
        who = [(author, under("author"))]
    else:
        local, _, domain = (commit.author.email or "").partition("@")
        who = [(local, under("author", "email", "local"))]
        if domain:
            who.append(("@", under("author", "email")))
            who.append((domain, under("author", "email", "domain")))

    names = [_ref_name_spans(name, under(kind))
             for kind, group in (("bookmarks", bookmarks), ("tags", tags),
                                 ("working_copies", working_copies))
             for name in group]

    labels: list[SpanLine] = []
    # jj's order: whichever of hidden/divergent applies, then conflict.
    if marker:
        labels.append([(f"({marker})", marker)])
    if commit.has_conflict:
        labels.append([("(conflict)", "conflict")])

    return separate([
        change,
        who,
        [(timestamp if timestamp is not None
          else _format_timestamp(commit.committer.timestamp),
          under("committer", "timestamp", "local", "format"))],
        *names,
        [(text, under(labels)) for text, labels in _short_id_spans(
            commit.id.hex(),
            repo.shortest_commit_id_prefix_len(commit.id, settings),
            "commit_id")],
        *labels,
    ])


def _commit_root_spans(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, *, kw: str = "") -> LooseSpans:
    """jj's `format_root_commit`: the row the root commit gets.

    It has no author and no timestamp worth printing -- the epoch reads
    as a 1970 commit that nobody made -- so `root()` stands where they
    would go. The whole row is `immutable`, whatever the immutable
    revset says.
    """
    def under(*names: str) -> str:
        return " ".join(part for part in (kw, *names) if part)

    return separate([
        [(text, under(labels)) for text, labels in _short_id_spans(
            commit.change_id.reverse_hex(),
            repo.shortest_change_id_prefix_len(commit.change_id, settings),
            "change_id")],
        [("root()", "root")],
        [(text, under(labels)) for text, labels in _short_id_spans(
            commit.id.hex(),
            repo.shortest_commit_id_prefix_len(commit.id, settings),
            "commit_id")],
    ])


def _commit_body_spans(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, *, kw: str = "") -> LooseSpans:
    """jj's second line of `builtin_log_compact`: empty, then the text."""
    empty = _is_empty(repo, commit)
    parts = [[("(empty)", "empty")]] if empty else []
    first_line = commit.description.splitlines()[0] if commit.description else ""
    if first_line:
        parts.append([(first_line,
                       " ".join(part for part in
                                (kw, "description", "first_line") if part))])
    else:
        parts.append([("(no description set)",
                       "empty description placeholder" if empty
                       else "description placeholder")])
    return separate(parts)


def _commit_summary_spans(repo: ReadableRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, bookmarks: Sequence[str] | None = None) -> list[Span]:
    """One commit as jj's `commit_summary` template renders it, in the
    labelled pieces jj colours it in.

    jj builds this from `format_commit_summary_with_refs`, and several
    commands print it -- `status` names the working copy and its parents
    with it, and so do many hints. The shape is

        <change id> <commit id> [<bookmarks> | ][(conflict) ][(empty) ]<description>

    with each absent part dropped along with its separator, and `(no
    description set)` standing in for an empty description.

    Two details are jj's and not obvious. The change id prints in jj's
    reverse-hex spelling, not the raw hex the id carries. Both ids print
    their shortest unique prefix, with a floor of eight characters, so
    the width grows only when a repository needs it to.

    A hidden or divergent commit carries a marker, and its change id
    carries the offset that addresses it -- `yqymtrmq/1` resolves as a
    revset where the bare change id would be ambiguous or resolve to
    something else. jj prints the offset only for those two, because
    only then does the change id alone fail to name the commit.

    Returns `(text, labels)` pairs. The caller supplies the labels
    around these -- `commit`, and `working_copy` where it applies -- so
    the same pieces colour differently in different places, which is
    what jj's stacks do.
    """
    if bookmarks is None:
        bookmarks = _summary_bookmarks(repo).get(commit.id.hex(), [])
    hidden = commit.is_hidden(repo)
    divergent = not hidden and commit.is_divergent(repo)
    marker = "hidden" if hidden else "divergent" if divergent else ""

    spans = []
    for text, labels in _short_id_spans(
        commit.change_id.reverse_hex(),
        repo.shortest_change_id_prefix_len(commit.change_id, settings),
        "change_id",
    ):
        spans.append((text, f"{marker} {labels}".strip()))
    if marker:
        offset = commit.change_offset(repo)
        if offset is not None:
            spans.append((f"/{offset}", f"{marker} change_offset"))
    spans.append((" ", ""))
    spans.extend(_short_id_spans(
        commit.id.hex(),
        repo.shortest_commit_id_prefix_len(commit.id, settings),
        "commit_id",
    ))
    spans.append((" ", ""))

    if bookmarks:
        for index, name in enumerate(bookmarks):
            if index:
                spans.append((" ", ""))
            spans.extend(_ref_name_spans(name, "bookmarks"))
        spans.append((" | ", "separator"))

    rest = []
    # jj's order: whichever of hidden/divergent applies, then conflict.
    if marker:
        rest.append((f"({marker})", marker))
    if commit.has_conflict:
        rest.append(("(conflict)", "conflict"))
    empty = _is_empty(repo, commit)
    if empty:
        rest.append(("(empty)", "empty"))
    first_line = commit.description.splitlines()[0] if commit.description else ""
    if first_line:
        rest.append((first_line, "description first_line"))
    else:
        rest.append(("(no description set)",
                     "empty description placeholder" if empty
                     else "description placeholder"))
    for index, (text, labels) in enumerate(rest):
        if index:
            spans.append((" ", ""))
        spans.append((text, labels))
    return spans


def _commit_summary(repo: ReadableRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, bookmarks: Sequence[str] | None = None) -> str:
    """`_commit_summary_spans` as plain text."""
    return "".join(
        text for text, _ in
        _commit_summary_spans(repo, settings, commit, bookmarks)
    )


def _git_diff_lines(files: Iterable[pyjj.raw.GitDiffFile], context: int = 3, compare: CompareMode = "exact") -> list[SpanLine]:
    """`jj diff --git`'s output for a list of `Commit.git_diff()` files.

    The layout follows jj's `show_git_diff`. Two details differ from what
    `git diff` prints, and both are jj's: the `@@` header always carries
    both counts, even a count of one, and the abbreviated hashes are ten
    characters wide.

    File content is bytes, and may not be text at all, so the spans
    carry it decoded with `surrogateescape`.
    """
    lines: list[SpanLine] = []

    def line(text: str) -> None:
        lines.append([(text, "file_header")])

    for f in files:
        left = f"a/{f.source_path}"
        right = f"b/{f.path}"
        line(f"diff --git {left} {right}")
        if f.before_mode is None:
            line(f"new file mode {f.after_mode}")
            line(f"index {f.before_hash}..{f.after_hash}")
        elif f.after_mode is None:
            line(f"deleted file mode {f.before_mode}")
            line(f"index {f.before_hash}..{f.after_hash}")
        else:
            if f.copy_operation is not None:
                line(f"{f.copy_operation} from {f.source_path}")
                line(f"{f.copy_operation} to {f.path}")
            if f.before_mode != f.after_mode:
                line(f"old mode {f.before_mode}")
                line(f"new mode {f.after_mode}")
                if f.before_hash != f.after_hash:
                    line(f"index {f.before_hash}..{f.after_hash}")
            elif f.before_hash != f.after_hash:
                line(f"index {f.before_hash}..{f.after_hash} {f.before_mode}")
        if f.before_content == f.after_content:
            continue
        left_name = left if f.before_mode is not None else "/dev/null"
        right_name = right if f.after_mode is not None else "/dev/null"
        if f.is_binary:
            lines.append([(f"Binary files {left_name} and {right_name} differ",
                           "")])
            continue
        line(f"--- {left_name}")
        line(f"+++ {right_name}")
        lines.extend(_unified_hunk_lines(f.before_content, f.after_content,
                                         context, compare, path=f.path))
    return lines


def _git_diff_bytes(files: Iterable[pyjj.raw.GitDiffFile], context: int = 3, coloured: bool = False,
                    compare: CompareMode = "exact") -> bytes:
    """`_git_diff_lines` as bytes, ready to write to stdout."""
    return _render_diff(_git_diff_lines(files, context, compare), coloured)


def _unified_hunk_lines(before: bytes, after: bytes, context: int = 3,
                        compare: CompareMode = "exact",
                        path: str | None = None) -> list[SpanLine]:
    """The `@@` headers and their lines, as labelled spans.

    With `path`, each header carries jj's source symbol for that file;
    without one it carries none.

    jj prints these for a file and, in `--git` format, for a commit
    description as well, under a dummy path.

    A changed line carries its word diff: jj marks only the words that
    moved, and underlines those. The line's trailing newline is not part
    of any token -- jj writes it outside every label -- so the last
    token can land empty, and the escape sequence that closes the
    underline is written all the same.
    """
    lines: list[SpanLine] = []
    for hunk in pyjj.raw.unified_hunks(before, after, context, compare=compare,
                                   path=path):
        header = (f"@@ -{hunk.left_start},{hunk.left_len} "
                  f"+{hunk.right_start},{hunk.right_len} @@")
        if hunk.symbol is not None:
            header += " " + hunk.symbol.decode("utf-8", "surrogateescape")
        lines.append([(header, "hunk_header")])
        for kind, tokens in hunk.lines:
            content = b"".join(token for _token_kind, token in tokens)
            tokens = list(tokens)
            if content.endswith(b"\n"):
                last_kind, last = tokens[-1]
                tokens[-1] = (last_kind, last[:-1])
            spans = [(_DIFF_SIGILS[kind], kind)]
            spans += [(token.decode("utf-8", "surrogateescape"),
                       f"{kind} token" if token_kind == "different" else kind)
                      for token_kind, token in tokens]
            lines.append(spans)
            if not content.endswith(b"\n"):
                lines.append([("\\ No newline at end of file", "")])
    return lines


def _unified_hunk_bytes(before: bytes, after: bytes, context: int = 3,
                        compare: CompareMode = "exact") -> bytes:
    """`_unified_hunk_lines` as plain bytes."""
    return _render_diff(_unified_hunk_lines(before, after, context, compare),
                        False)


def _render_diff(lines: Sequence[Row], coloured: bool, base: str = "diff git") -> bytes:
    """A diff's lines as bytes, coloured or not.

    File content is bytes and may not be text at all, so the spans carry
    it decoded with `surrogateescape` and this puts it back.

    The description diff is `diff` alone rather than `diff git`: jj
    renders it outside the format's own label, so its file header is
    bold but nothing else about it says `git`.
    """
    if not lines:
        return b""
    rendered = render_block(lines, base, coloured)
    return rendered.encode("utf-8", "surrogateescape") + b"\n"


def _tags_by_commit(repo: pyjj.raw.ReadonlyRepo) -> dict[str, list[str]]:
    """Tag names per commit, keyed by hex commit id."""
    by_commit: dict[str, list[str]] = {}
    for tag in repo.tags():
        for target in tag.target_ids:
            by_commit.setdefault(target.hex(), []).append(tag.name)
    return by_commit


_FILE_TYPES = {
    "100644": "regular file",
    "100755": "executable file",
    "120000": "symlink",
    "040000": "Git submodule",
}

def _color_words_header(f: pyjj.raw.GitDiffFile, to_ui_path: UiPath) -> str:
    """The line jj writes above a file's color-words diff.

    jj names the file by what it is on each side, so a mode change reads
    as a sentence rather than a diff -- `Non-executable file became
    executable at b.txt:`.

    A conflict is one of those names. The content arrives materialized,
    so the mode says `regular file` on both sides and only the recorded
    conflict flags can tell that the change created, resolved or moved a
    conflict.
    """
    def kind(mode: str, conflict: bool) -> str:
        return "conflict" if conflict else _FILE_TYPES[mode]

    path = to_ui_path(f.path)
    if f.before_mode is None:
        return f"Added {kind(cast('str', f.after_mode), f.after_conflict)} {path}:"
    if f.after_mode is None:
        return f"Removed {kind(f.before_mode, f.before_conflict)} {path}:"
    before, after = f.before_mode, f.after_mode
    if f.before_conflict and f.after_conflict:
        description = "Modified conflict in"
    elif f.before_conflict:
        description = "Resolved conflict in"
    elif f.after_conflict:
        description = "Created conflict in"
    elif before == after == "100755":
        description = "Modified executable file"
    elif before == "100755" and after == "100644":
        description = "Executable file became non-executable at"
    elif before == "100644" and after == "100755":
        description = "Non-executable file became executable at"
    elif before == after == "120000":
        description = "Symlink target changed at"
    elif before == after == "100644":
        description = "Modified regular file"
    else:
        left, right = _FILE_TYPES[before], _FILE_TYPES[after]
        description = f"{left[0].upper()}{left[1:]} became {right} at"
    if f.source_path != f.path:
        source = to_ui_path(f.source_path)
        return f"{description} {path} ({source} => {path}):"
    return f"{description} {path}:"


def _split_inclusive(data: bytes) -> list[bytes]:
    """Rust's `split_inclusive(b'\\n')`: each line keeps its newline."""
    if not data:
        return []
    lines = data.split(b"\n")
    tail = lines.pop()
    out = [line + b"\n" for line in lines]
    if tail:
        out.append(tail)
    return out


# jj's `diff.color-words.max-inline-alternation`, at its default. A row
# that changes side more often than this is harder to read than two
# rows, so jj splits it instead of inlining it.
_MAX_INLINE_ALTERNATION = 3

# The label a row's left and right side carry.
_COLOR_WORDS_SIDES = {"left": "removed", "right": "added"}


def _split_by_matching_newline(hunks: WordHunks) -> Iterator[list[tuple[str, bytes, bytes]]]:
    """Groups of hunks that belong to one run of changed lines.

    jj's `split_diff_hunks_by_matching_newline`: a matching hunk that
    holds a newline ends the group it is in.
    """
    group: list[tuple[str, bytes, bytes]] = []
    for kind, lhs, rhs in hunks:
        group.append((kind, lhs, rhs))
        if kind == "matching" and b"\n" in lhs and b"\n" in rhs:
            yield group
            group = []
    if group:
        yield group


def _count_alternation(group: WordHunks) -> int:
    """How often a group of hunks changes side, matching hunks aside.

    jj's measure of how busy a row would look: `[left]` counts 1,
    `[left, matching, left]` still counts 1, and `[left, right,
    matching, right, left]` counts 3.
    """
    count = 0
    previous: int | None = None
    for kind, lhs, rhs in group:
        if kind != "different":
            continue
        for index, content in enumerate((lhs, rhs)):
            if not content or index == previous:
                continue
            count += 1
            previous = index
    return count


def _can_inline(hunks: WordHunks) -> bool:
    """Whether a changed region fits one row per line."""
    return max((_count_alternation(group)
                for group in _split_by_matching_newline(hunks)),
               default=0) <= _MAX_INLINE_ALTERNATION


def _diff_line_rows(hunks: WordHunks, left: int, right: int) -> tuple[list[tuple[int, int, Tokens]], int, int]:
    """jj_lib's `DiffLineIterator`: word-diff hunks grouped into rows.

    A row is `(left, right, parts)`, and each part is `(side, text)`
    with side `both`, `left` or `right`. A row can hold text from both
    sides, which is what puts a replaced word beside the word it
    replaced.

    Returns the rows and the numbers the next region starts from.
    """
    rows: list[tuple[int, int, Tokens]] = []
    current: Tokens = []
    for kind, lhs, rhs in hunks:
        # jj's iterator refills only when its queue is empty, so the
        # blank-line check below sees this hunk's own rows and no others.
        queue: list[tuple[int, int, Tokens]] = []
        if kind == "matching":
            for token in _split_inclusive(lhs):
                current.append(("both", token))
                if token.endswith(b"\n"):
                    queue.append((left, right, current))
                    current = []
                    left += 1
                    right += 1
        else:
            for token in _split_inclusive(lhs):
                current.append(("left", token))
                if token.endswith(b"\n"):
                    queue.append((left, right, current))
                    current = []
                    left += 1
            rights = _split_inclusive(rhs)
            # A right side that opens with a newline would add a blank
            # row under a row that already carries right-hand text. jj
            # drops the blank row and only counts the line.
            if (rhs.startswith(b"\n") and not current and queue
                    and any(side != "left" for side, _ in queue[0][2])):
                rights = rights[1:]
                right += 1
            for token in rights:
                current.append(("right", token))
                if token.endswith(b"\n"):
                    queue.append((left, right, current))
                    current = []
                    right += 1
        rows.extend(queue)
    if current:
        rows.append((left, right, current))
    return rows, left, right


def _unzip_word_hunks(hunks: WordHunks) -> tuple[list[Tokens], list[Tokens]]:
    """jj_lib's `unzip_diff_hunks_to_lines`: one token list per line.

    This is what a row looks like when the two sides cannot share it.
    """
    lines: list[list[Tokens]] = [[], []]
    pending: list[Tokens] = [[], []]

    def push(index: int, kind: str, data: bytes) -> None:
        for token in _split_inclusive(data):
            pending[index].append((kind, token))
            if token.endswith(b"\n"):
                lines[index].append(pending[index])
                pending[index] = []

    for kind, lhs, rhs in hunks:
        token_kind = "matching" if kind == "matching" else "different"
        push(0, token_kind, lhs)
        push(1, token_kind, rhs)
    for index in (0, 1):
        if pending[index]:
            lines[index].append(pending[index])
    return lines[0], lines[1]


def _color_words_number_spans(left: int | None, right: int | None) -> list[Span]:
    """The `   1    1: ` gutter. A missing number leaves its column blank."""
    spans = []
    if left is None:
        spans.append(("     ", ""))
    else:
        spans.append((f"{left:>4}", "removed line_number"))
        spans.append((" ", ""))
    if right is None:
        spans.append(("    : ", ""))
    else:
        spans.append((f"{right:>4}", "added line_number"))
        spans.append((": ", ""))
    return spans


def _strip_newline(parts: Iterable[tuple[str, bytes]]) -> Tokens:
    """Drops the row's trailing newline; `render_block` writes it back.

    jj writes a newline outside every label, so the escape that closes
    the last span comes before it. The last part can land empty, and its
    escape sequence is written all the same.
    """
    parts = list(parts)
    head, data = parts[-1]
    if data.endswith(b"\n"):
        parts[-1] = (head, data[:-1])
    return parts


def _color_words_content_spans(parts: Iterable[tuple[str, bytes]]) -> list[Span]:
    """One row's text, which may come from both sides at once."""
    spans = []
    for side, data in _strip_newline(parts):
        labels = _COLOR_WORDS_SIDES.get(side)
        spans.append((data.decode("utf-8", "surrogateescape"),
                      f"{labels} token" if labels else ""))
    return spans


def _color_words_token_spans(tokens: Iterable[tuple[str, bytes]], side: str) -> list[Span]:
    """One single-sided row. Only the words that moved carry `token`."""
    return [(data.decode("utf-8", "surrogateescape"),
             f"{side} token" if kind == "different" else side)
            for kind, data in _strip_newline(tokens)]


def _changed_rows(rows: list[SpanLine] | list[Row], before: bytes, after: bytes, numbers: list[int], coloured: bool) -> None:
    """Rows for one changed region, word-diffed.

    An inline row tells the two sides apart by colour alone, so a plain
    rendering always splits it into a removed row and an added row. That
    is why the coloured and the plain output are not the same shape.
    """
    hunks = pyjj.raw.content_hunks(before, after, by="word")
    if coloured and _can_inline(hunks):
        grouped, left, right = _diff_line_rows(hunks, numbers[0], numbers[1])
        for row_left, row_right, parts in grouped:
            has_left = any(side != "right" for side, _ in parts)
            has_right = any(side != "left" for side, _ in parts)
            rows.append(
                _color_words_number_spans(row_left if has_left else None,
                                          row_right if has_right else None)
                + _color_words_content_spans(parts))
        numbers[0], numbers[1] = left, right
        return
    left_lines, right_lines = _unzip_word_hunks(hunks)
    for tokens in left_lines:
        rows.append(_color_words_number_spans(numbers[0], None)
                    + _color_words_token_spans(tokens, "removed"))
        numbers[0] += 1
    for tokens in right_lines:
        rows.append(_color_words_number_spans(None, numbers[1])
                    + _color_words_token_spans(tokens, "added"))
        numbers[1] += 1


def _unchanged_rows(rows: list[Row], left_lines: Sequence[bytes], right_lines: Sequence[bytes],
                    numbers: list[int], coloured: bool) -> None:
    """Rows for lines both sides share, under the `context` label."""
    if left_lines != right_lines:
        # Only `-w` or `-b` reaches this: the line diff called the
        # lines the same and they still differ to the eye. jj
        # word-diffs them and keeps the `context` label on the rows,
        # so they stay dim however they are told apart.
        changed: list[SpanLine] = []
        _changed_rows(changed, b"".join(left_lines), b"".join(right_lines),
                      numbers, coloured)
        rows.extend(Line(spans, "context") for spans in changed)
        return
    for line in left_lines:
        rows.append(Line(_color_words_number_spans(numbers[0], numbers[1])
                         + _color_words_content_spans([("both", line)]),
                         "context"))
        numbers[0] += 1
        numbers[1] += 1


def _context_rows(rows: list[Row], pending: tuple[bytes, bytes] | None, numbers: list[int],
                  num_after: int, num_before: int, coloured: bool,
                  path: str | None = None) -> None:
    """`num_after` unchanged rows, `    ...`, then `num_before` more.

    The `...` carries the last source symbol line jj finds in the skipped
    range (`    ...    def main():`), unless the first shown trailing line
    is a symbol itself. Without `path` it carries none.
    """
    if pending is None:
        return

    def split(side: bytes) -> tuple[list[bytes], list[bytes], int]:
        lines = _split_inclusive(side)
        head = lines[:num_after]
        rest = lines[num_after:]
        # jj takes one line more than it will show. If nothing is
        # skipped that line belongs to the block; if something is, the
        # ellipsis takes its place, because it costs the same row.
        tail = rest[max(0, len(rest) - num_before - 1):]
        return head, tail, len(rest) - len(tail)

    left_head, left_tail, left_skipped = split(pending[0])
    right_head, right_tail, right_skipped = split(pending[1])
    _unchanged_rows(rows, left_head, right_head, numbers, coloured)
    if left_skipped or right_skipped:
        right_lines = _split_inclusive(pending[1])[num_after:]
        shown = right_lines[len(right_lines) - num_before:] if num_before else list[bytes]()
        hidden = right_lines[:len(right_lines) - len(shown)]
        symbol = None
        if path is not None and not (
                shown and pyjj.raw.source_symbol_from_line(shown[0], path) is not None):
            symbol = next((line for line in reversed(hidden)
                           if pyjj.raw.source_symbol_from_line(line, path) is not None), None)
        if symbol is None:
            rows.append([("    ...", "")])
        else:
            text = symbol.decode("utf-8", "surrogateescape").removesuffix("\n")
            rows.append([("    ...    ", ""), (text, "context")])
        numbers[0] += left_skipped
        numbers[1] += right_skipped
        if len(left_tail) > num_before:
            left_tail = left_tail[1:]
            numbers[0] += 1
        if len(right_tail) > num_before:
            right_tail = right_tail[1:]
            numbers[1] += 1
    _unchanged_rows(rows, left_tail, right_tail, numbers, coloured)


def _color_words_rows(before: bytes, after: bytes, context: int = 3,
                      coloured: bool = False, compare: CompareMode = "exact",
                      path: str | None = None) -> list[Row]:
    """The numbered body of a color-words diff, as labelled rows.

    jj keeps `context` unchanged lines after a change and `context`
    before the next one, and replaces what is left with `    ...`. It
    keeps nothing before the first change and nothing after the last.
    """
    rows: list[Row] = []
    numbers = [1, 1]
    pending: tuple[bytes, bytes] | None = None
    emitted = False
    for kind, lhs, rhs in pyjj.raw.content_hunks(before, after, by="line", compare=compare):
        if kind == "matching":
            pending = (lhs, rhs)
            continue
        _context_rows(rows, pending, numbers,
                      context if emitted else 0, context, coloured, path)
        pending = None
        emitted = True
        _changed_rows(rows, lhs, rhs, numbers, coloured)
    # No path: jj shows no source symbol in the trailing context.
    _context_rows(rows, pending, numbers,
                  context if emitted else 0, 0, coloured)
    return rows


def _color_words_lines(files: Iterable[pyjj.raw.GitDiffFile], to_ui_path: UiPath, context: int = 3,
                       coloured: bool = False, compare: CompareMode = "exact") -> list[Row]:
    """`jj diff`'s default output for a list of `Commit.git_diff()` files.

    A conflicted path reads as a regular file here. jj names it a
    conflict and says whether the change created, resolved or moved it;
    `git_diff()` has already materialized the markers by this point, so
    that distinction is gone. The status scenarios mark the gap.
    """
    rows: list[Row] = []
    for f in files:
        rows.append([(_color_words_header(f, to_ui_path), "header")])
        added = f.before_mode is None
        removed = f.after_mode is None
        content = f.after_content if added else f.before_content
        if (added or removed) and not content:
            rows.append([("    (empty)", "empty")])
            continue
        if f.is_binary:
            rows.append([("    (binary)", "binary")])
            continue
        before = b"" if added else f.before_content
        after = b"" if removed else f.after_content
        if before == after:
            continue
        rows.extend(_color_words_rows(before, after, context, coloured,
                                      compare, path=f.path))
    return rows


def _color_words_bytes(files: Iterable[pyjj.raw.GitDiffFile], to_ui_path: UiPath, context: int = 3,
                       coloured: bool = False, compare: CompareMode = "exact") -> bytes:
    """`_color_words_lines` as bytes, ready to write to stdout."""
    return _render_diff(
        _color_words_lines(files, to_ui_path, context, coloured, compare),
        coloured, "diff color_words")


def _print_color_words_diff(from_commit: pyjj.raw.Commit, to_commit: pyjj.raw.Commit, settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace,
                            paths: Sequence[str] | None = None,
                            context: int = 3, compare: CompareMode = "exact") -> None:
    """Writes `jj diff`'s default output to stdout."""
    files = from_commit.git_diff(to_commit, settings, paths)
    sys.stdout.flush()
    sys.stdout.buffer.write(
        _color_words_bytes(files, _ui_path_formatter(ws), context,
                           use_color(settings), compare)
    )
    sys.stdout.buffer.flush()


_DIFF_SIGILS = {"context": " ", "removed": "-", "added": "+"}


def _print_git_diff(from_commit: pyjj.raw.Commit, to_commit: pyjj.raw.Commit, settings: pyjj.raw.UserSettings,
                    paths: Sequence[str] | None = None, context: int = 3,
                    compare: CompareMode = "exact") -> None:
    """Writes `jj diff --git`'s output to stdout."""
    files = from_commit.git_diff(to_commit, settings, paths)
    sys.stdout.flush()
    sys.stdout.buffer.write(_git_diff_bytes(files, context,
                                            use_color(settings), compare))
    sys.stdout.buffer.flush()


def _diff_stats_lines(stats: Sequence[_StatEntry],
                      to_ui_path: UiPath | None = None) -> list[SpanLine]:
    """`--stat`'s output, in the shape `jj diff --stat` prints it.

    Each file gets its changed-line count and a `+`/`-` bar; a binary
    file gets its byte delta instead, since it has no lines to count.
    The summary line counts every file, binary ones included.

    The `-` run is written even when it is empty, because jj writes it
    with the line's newline: a file that only gained lines still pays
    for the escape sequence that would have coloured its `-` marks.
    """
    to_ui_path = to_ui_path or (lambda path: path)
    paths = [to_ui_path(stat.path) for stat in stats]
    width = max((len(path) for path in paths), default=0)
    total_added = 0
    total_removed = 0
    lines: list[SpanLine] = []
    for stat, path in zip(stats, paths):
        if stat.added is None:
            lines.append([(f"{path:<{width}} | ", ""),
                          ("(binary)", "binary")])
            if stat.bytes_delta:
                side = "removed" if stat.bytes_delta < 0 else "added"
                lines[-1].append((f" {stat.bytes_delta:+}", side))
                lines[-1].append((" bytes", ""))
            continue
        total_added += stat.added
        total_removed += cast("int", stat.removed)
        changed = stat.added + cast("int", stat.removed)
        if changed:
            # Keep at least one mark for each side that moved, so a bar
            # never claims a file gained nothing when it gained a line.
            scale = min(1.0, _STAT_BAR_WIDTH / changed)
            bar_added = max(1, round(stat.added * scale)) if stat.added else 0
            bar_removed = max(1, round(stat.removed * scale)) if stat.removed else 0
        else:
            bar_added = bar_removed = 0
        gap = " " if bar_added or bar_removed else ""
        line = [(f"{path:<{width}} | {changed}{gap}", "")]
        if bar_added:
            line.append(("+" * bar_added, "added"))
        line.append(("-" * bar_removed, "removed"))
        lines.append(line)
    lines.append([(
        f"{len(stats)} file{'' if len(stats) == 1 else 's'} changed, "
        f"{total_added} insertion{'' if total_added == 1 else 's'}(+), "
        f"{total_removed} deletion{'' if total_removed == 1 else 's'}(-)",
        "stat-summary")])
    return lines


def _print_diff_stats(stats: Sequence[_StatEntry], settings: pyjj.raw.UserSettings | None = None) -> None:
    """The histogram, coloured the way jj colours it."""
    print(render_block(_diff_stats_lines(stats), "diff stat",
                       use_color(settings)))


def _diff_base(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
               commit: pyjj.raw.Commit) -> pyjj.raw.MergedTree:
    """What a one-revision diff compares against: the commit's parents
    merged, as jj's `parent_tree`.

    A merge then shows only what it changes itself, not what its other
    parents brought in. The root commit has no parents, and merging none
    gives the empty tree, so every file in it reads as added.
    """
    return pyjj.raw.MergedTree(repo, _parent_commits(repo, commit))


# jj gives a commit description a dummy path so a `--git` diff of one
# stays a parsable patch.
_DESCRIPTION_PATH = "JJ-COMMIT-DESCRIPTION"


def _description_diff_bytes(args: argparse.Namespace, before: str, after: str,
                            coloured: bool = False,
                            formats: tuple[str | None, str | None] | None = None) -> bytes:
    """What jj prints when two commits' descriptions differ.

    `jj interdiff` compares descriptions as well as trees. The short
    formats omit the block: jj's reasoning is that a dummy file path
    tells the reader nothing, and a summary line is only a path.
    """
    if before == after:
        return b""
    _short, long = _diff_formats(args) if formats is None else formats
    if long is None or long.startswith(_TOOL_FORMAT):
        # jj hands a tool two directories of files, and a description
        # is not one, so it prints no description block for a tool.
        return b""
    left, right = before.encode(), after.encode()
    compare = _compare_mode(args)
    lines: list[Row]
    if long == "git":
        lines = [
            [(f"diff --git a/{_DESCRIPTION_PATH} b/{_DESCRIPTION_PATH}",
              "file_header")],
            [(f"--- {_DESCRIPTION_PATH}", "file_header")],
            [(f"+++ {_DESCRIPTION_PATH}", "file_header")],
        ]
        # jj looks for no source symbol in a `--git` description diff.
        lines += _unified_hunk_lines(left, right, compare=compare)
        return _render_diff(lines, coloured, "diff")
    lines = [[("Modified JJ-COMMIT-DESCRIPTION:", "header")]]
    lines += _color_words_rows(left, right, coloured=coloured, compare=compare,
                               path=_DESCRIPTION_PATH)
    return _render_diff(lines, coloured, "diff")


class _FileStat:
    """The shape `_print_diff_stats` reads, computed from file content.

    `Commit.diff_stats()` needs two commits. An interdiff has only one,
    since its left side is a tree that was never committed.
    """

    @staticmethod
    def _type(mode: str | None, conflict: bool) -> str:
        """jj's type character, from what `git_diff()` reports."""
        if mode is None:
            return "-"
        if conflict:
            return "C"
        return {"120000": "L", "040000": "G"}.get(mode, "F")

    def __init__(self, f: pyjj.raw.GitDiffFile, compare: CompareMode = "exact") -> None:
        self.path = f.path
        self.status = (
            "added" if f.before_mode is None
            else "removed" if f.after_mode is None
            else "modified"
        )
        self.before_type = self._type(f.before_mode, f.before_conflict)
        self.after_type = self._type(f.after_mode, f.after_conflict)
        self.binary = f.is_binary
        self.bytes_delta = len(f.after_content) - len(f.before_content)
        if f.is_binary:
            self.added = self.removed = None
            return
        self.added = self.removed = 0
        for hunk in pyjj.raw.unified_hunks(f.before_content, f.after_content, 0,
                                       compare=compare):
            for kind, _ in hunk.lines:
                if kind == "added":
                    self.added += 1
                elif kind == "removed":
                    self.removed += 1


# jj's short formats, in the order it picks between them. Each is a
# listing: one line a file, and no content.
_SHORT_FORMATS = ("summary", "stat", "types", "name_only")

# What a long format's name reads as when an external program provides
# it. The tool's own name follows.
_TOOL_FORMAT = "tool:"


# The long formats, by the name jj spells them with on the command
# line. A `--tool=:<name>` names one of these or one of the short ones.
_LONG_FORMATS = ("git", "color-words")


def _format_flag(name: str) -> str:
    """A format's name as the flag that asks for it."""
    return "--" + name.replace("_", "-")


def _diff_formats_from_args(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """The formats these flags name, before any default applies.

    jj sorts the flags into a *short* format, which lists the files,
    and a *long* one, which carries their content. It asks for at most
    one of each, so `--stat --git` names both.

    `--tool` names a long format too. A `:` before the name asks for a
    builtin -- `--tool=:git` is `--git` -- and anything else is an
    external program, which jj runs to print the diff. Either way it
    refuses to be combined with a flag naming the same half.
    """
    short = next((name for name in _SHORT_FORMATS
                  if getattr(args, name, False)), None)
    long = ("git" if getattr(args, "git", False)
            else "color_words" if getattr(args, "color_words", False)
            else None)
    tool = getattr(args, "tool", None)
    if not tool:
        return short, long

    def refuse(named: str) -> None:
        raise CommandError(
            f"--tool={tool} cannot be used with {_format_flag(named)}")

    if not tool.startswith(":"):
        if long is not None:
            refuse(long)
        return short, f"{_TOOL_FORMAT}{tool}"
    name = tool[1:].replace("-", "_")
    if name in _SHORT_FORMATS:
        if short is not None:
            refuse(short)
        return name, long
    if name.replace("_", "-") in _LONG_FORMATS:
        if long is not None:
            refuse(long)
        return short, name
    raise CommandError(f"invalid builtin diff format: {tool}")


def _diff_formats(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """The formats `jj diff` prints, in the order it prints them.

    A diff command always prints something, so the long color-words
    format is the default. It applies only when no flag asks for
    anything: the short format alone prints the listing alone.
    """
    short, long = _diff_formats_from_args(args)
    if short is None and long is None:
        return None, "color_words"
    return short, long


def _diff_formats_for_log(args: argparse.Namespace, patch: bool) -> tuple[str | None, str | None]:
    """The formats a log-like command prints, which may be none at all.

    `jj log` prints a row and nothing else unless a flag asks for a
    diff, so both formats can be `None`. `--patch` asks for the default
    long format, and a long flag of its own already covers that.

    jj also skips the default when the short format *is* the configured
    default. pyjj-cli's default is the color-words format, which is
    long, so that case cannot arise here.
    """
    short, long = _diff_formats_from_args(args)
    if patch and long is None:
        long = "color_words"
    return short, long


def _compare_mode(args: argparse.Namespace) -> CompareMode:
    """How `-w` and `-b` ask for two lines to be compared.

    This decides which lines a diff calls the same, so it reaches
    every format, the histogram included.
    """
    if getattr(args, "ignore_all_space", False):
        return "ignore-all-space"
    if getattr(args, "ignore_space_change", False):
        return "ignore-space-change"
    return "exact"


def _diff_tool_bytes(settings: pyjj.raw.UserSettings, tool: str, files: Iterable[pyjj.raw.GitDiffFile]) -> bytes:
    """What an external program prints for a diff.

    jj writes the two sides of every changed path into a `left` and a
    `right` directory, runs the tool with its working directory set to
    the pair, and copies its output through unchanged. The two names
    are relative for that reason, so a tool that echoes them prints
    nothing about where the pair happened to live.

    A non-zero exit is not an error: `diff` itself exits 1 whenever the
    two sides differ, which is the whole point of running it.
    """
    args_template = settings.get_string_list(f"merge-tools.{tool}.diff-args")
    if args_template is None:
        # An unconfigured name is the program itself, with jj's own
        # default arguments.
        args_template = ["$left", "$right"]
    elif not args_template:
        raise CommandError(
            f"The tool `{tool}` cannot be used for diff formatting")
    program = settings.get_string(f"merge-tools.{tool}.program") or tool
    with tempfile.TemporaryDirectory(prefix="pyjj-difftool-") as room:
        for side, content in (("left", "before_content"),
                              ("right", "after_content")):
            for entry in files:
                present = (entry.before_mode if side == "left"
                           else entry.after_mode)
                if present is None:
                    continue
                path = Path(room) / side / entry.path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(getattr(entry, content))
            (Path(room) / side).mkdir(parents=True, exist_ok=True)
        argv = [program] + [
            arg.replace("$left", "left").replace("$right", "right")
            for arg in args_template
        ]
        try:
            done = subprocess.run(argv, cwd=room, stdin=subprocess.DEVNULL,
                                  capture_output=True)
        except OSError as e:
            raise CommandError(f"Failed to execute tool `{program}`: {e}")
        sys.stderr.write(done.stderr.decode("utf-8", "replace"))
        return done.stdout


def _diff_files_bytes(args: argparse.Namespace, ws: pyjj.raw.Workspace, files: Sequence[pyjj.raw.GitDiffFile], settings: pyjj.raw.UserSettings,
                      formats: tuple[str | None, str | None] | None = None) -> bytes:
    """The same format choice as `_diff_bytes`, from file content alone.

    `jj interdiff` diffs a rebased tree that has no commit id, so the
    commit-based helper cannot serve it. `jj evolog --patch` compares
    the same way, against a commit's predecessors.
    """
    context = getattr(args, "context", None)
    context = 3 if context is None else context
    compare = _compare_mode(args)
    to_ui_path = _ui_path_formatter(ws)
    short, long = _diff_formats(args) if formats is None else formats
    coloured = use_color(settings)

    def block(lines: Sequence[Row], label: str) -> bytes:
        if not lines:
            return b""
        return (render_block(lines, label, coloured)
                .encode("utf-8", "surrogateescape") + b"\n")

    out = b""
    if short == "summary":
        out = block(_summary_spans([_FileStat(f, compare) for f in files],
                                   to_ui_path), "diff summary")
    elif short == "stat":
        out = block(_diff_stats_lines([_FileStat(f, compare) for f in files],
                                      to_ui_path), "diff stat")
    elif short == "types":
        out = block(_types_spans([_FileStat(f, compare) for f in files],
                                 to_ui_path), "diff types")
    elif short == "name_only":
        out = "".join(f"{to_ui_path(f.path)}\n" for f in files).encode(
            "utf-8", "surrogateescape")
    if long is None:
        return out
    if long.startswith(_TOOL_FORMAT):
        return out + _diff_tool_bytes(settings, long[len(_TOOL_FORMAT):],
                                      files)
    if long == "git":
        return out + _git_diff_bytes(files, context, coloured, compare)
    return out + _color_words_bytes(files, to_ui_path, context, coloured,
                                    compare)


def _print_diff_files(args: argparse.Namespace, ws: pyjj.raw.Workspace, files: Sequence[pyjj.raw.GitDiffFile], settings: pyjj.raw.UserSettings) -> None:
    """`_diff_files_bytes`, written to stdout."""
    sys.stdout.flush()
    sys.stdout.buffer.write(_diff_files_bytes(args, ws, files, settings))
    sys.stdout.buffer.flush()


def _diff_bytes(args: argparse.Namespace, ws: pyjj.raw.Workspace, settings: pyjj.raw.UserSettings, base: DiffSide, target: DiffSide,
                paths: pyjj.raw.Fileset | Sequence[str] | None, formats: tuple[str | None, str | None] | None = None) -> bytes:
    """One place that decides which format a diff prints.

    jj's default is the color-words diff, not a file listing. Every
    path through `diff` reaches this with the same two commits, so the
    flags behave the same everywhere.

    A log-like command passes its own `formats`, since `jj log` prints
    no diff at all unless a flag asks for one. It also needs the bytes
    rather than the printing: the graph lays them beside its column.
    """
    context = getattr(args, "context", None)
    context = 3 if context is None else context
    compare = _compare_mode(args)
    to_ui_path = _ui_path_formatter(ws)
    short, long = _diff_formats(args) if formats is None else formats
    coloured = use_color(settings)

    def block(lines: Sequence[Row], label: str) -> bytes:
        """One rendered listing, with the newline that ends its last row.

        A listing of nothing is nothing: jj writes a line per file, so
        a diff that touches no file writes no blank line either.
        """
        if not lines:
            return b""
        return (render_block(lines, label, coloured)
                .encode("utf-8", "surrogateescape") + b"\n")

    out = b""
    if short == "summary":
        out = block(_summary_spans(base.diff(target, paths), to_ui_path),
                    "diff summary")
    elif short == "stat":
        out = block(_diff_stats_lines(
            base.diff_stats(target, settings, paths, compare=compare), to_ui_path),
            "diff stat")
    elif short == "types":
        out = block(_types_spans(base.diff(target, paths), to_ui_path),
                    "diff types")
    elif short == "name_only":
        out = "".join(f"{to_ui_path(entry.path)}\n"
                      for entry in base.diff(target, paths)).encode(
                          "utf-8", "surrogateescape")
    if long is None:
        return out
    files = base.git_diff(target, settings, paths)
    if long.startswith(_TOOL_FORMAT):
        return out + _diff_tool_bytes(settings, long[len(_TOOL_FORMAT):],
                                      files)
    if long == "git":
        return out + _git_diff_bytes(files, context, coloured, compare)
    return out + _color_words_bytes(files, to_ui_path, context, coloured,
                                    compare)


def _print_diff(args: argparse.Namespace, ws: pyjj.raw.Workspace, settings: pyjj.raw.UserSettings, base: DiffSide, target: DiffSide, paths: pyjj.raw.Fileset | Sequence[str] | None) -> None:
    """`_diff_bytes`, written to stdout."""
    sys.stdout.flush()
    sys.stdout.buffer.write(_diff_bytes(args, ws, settings, base, target,
                                        paths))
    sys.stdout.buffer.flush()
