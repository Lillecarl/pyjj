"""`--format json`: one object on stdout for each command.

A command records what it found or wrote in the run's `Report`, under the
names a `-T` template has for it. Prose it prints to stdout is captured:
a command that records nothing answers with that prose under `text`, so
every command prints an object and none loses its answer.
"""

from __future__ import annotations

import io
import json
import sys
from typing import TYPE_CHECKING, Final, TextIO

import pyjj

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Iterable, Mapping, Sequence

#: What `--format` takes.
JSON: Final = "json"

#: Commands with a `--format` of their own print their own object.
_OWN_FORMAT: Final = frozenset({"graph", "hunk", "workspace"})

#: Commands that hand stdout to something else for as long as they run.
NO_REPORT: Final = {
    "mcp": "it speaks MCP on stdout",
    "python": "the script owns stdout",
}

#: Template names that repeat another one for a terminal.
_FOR_DISPLAY: Final = ("_display", "_marker", "_raw", "_str")


class Report:
    """What one command found and wrote."""

    def __init__(self) -> None:
        self._values: dict[str, object] = {}
        self._before: pyjj.raw.ReadonlyRepo | None = None
        self._after: pyjj.raw.ReadonlyRepo | None = None
        self._settings: pyjj.raw.UserSettings | None = None

    def set(self, name: str, value: object) -> None:
        self._values[name] = plain(value)

    def update(self, record: Mapping[str, object]) -> None:
        for name, value in record.items():
            self.set(name, value)

    def rows(self, name: str) -> Rows:
        """The list under `name`, which is there even when it stays empty."""
        found: list[object] = []
        self._values[name] = found
        return Rows(found)

    def wrote(self, before: pyjj.raw.ReadonlyRepo, after: pyjj.raw.ReadonlyRepo,
              settings: pyjj.raw.UserSettings) -> None:
        """An operation this command wrote. Several add up to one change."""
        self._before = self._before or before
        self._after = after
        self._settings = settings

    def workspace(self, workspace: pyjj.raw.Workspace) -> None:
        """The workspace this command made."""
        self.set("workspace", {"name": workspace.workspace_name,
                               "root": str(workspace.workspace_root)})

    def nothing_changed(self) -> None:
        self._values.setdefault("operation", None)

    def as_dict(self, text: str) -> dict[str, object]:
        out = dict(self._values)
        if not out and text:
            out["text"] = plain(text)
        if self._before is not None and self._after is not None and self._settings is not None:
            operation = self._after.operation
            out["operation"] = {
                "id": operation.id,
                "before_op": self._before.operation.id,
                "description": operation.description,
                **changed(self._after.operation_diff(self._before, self._settings)),
            }
        return out


class Rows:
    """A list of records."""

    def __init__(self, found: list[object]) -> None:
        self._found = found

    def add(self, record: Mapping[str, object]) -> None:
        self._found.append(plain(record))


def changed(diff: pyjj.raw.OperationDiff) -> dict[str, object]:
    """What an operation changed. `before` and `after` are lists: a change
    can be divergent, and a bookmark conflicted."""
    return {
        "changes": [
            {
                "change_id": (change.added or change.removed)[0].change_id.reverse_hex(),
                "before": _ids(change.removed),
                "after": _ids(change.added),
            } for change in diff.changes],
        "working_copies": _refs(diff.changed_working_copies),
        "bookmarks": _refs(diff.changed_local_bookmarks),
        "tags": _refs(diff.changed_local_tags),
        "remote_bookmarks": _refs(diff.changed_remote_bookmarks),
        "remote_tags": _refs(diff.changed_remote_tags),
    }


def _refs(changes: Iterable[pyjj.raw.RefChange]) -> list[object]:
    return [{"name": ref.name, "before": _ids(ref.before.commits), "after": _ids(ref.after.commits)}
            for ref in changes]


def _ids(commits: Iterable[pyjj.raw.Commit]) -> list[str]:
    return [commit.id.hex() for commit in commits]


def plain(value: object) -> object:
    """`value` as JSON has it. A record drops what only a template can
    use: live objects, and names that repeat another for a terminal."""
    if isinstance(value, str):
        # Undecodable bytes are lone surrogates, which no JSON reader takes.
        return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, dict):
        return {plain(name): plain(item) for name, item in value.items()
                if _is_plain(item) and not str(name).endswith(_FOR_DISPLAY)}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    raise TypeError(f"not a JSON value: {value!r}")


def _is_plain(value: object) -> bool:
    return value is None or isinstance(value, (str, bool, int, float, dict, list, tuple))


_CURRENT: Report | None = None


def current() -> Report | None:
    """This run's report, or `None` when the command prints text."""
    return _CURRENT


def answer(name: str, value: str) -> None:
    """The one value a command answers with: a line of text, or `name`."""
    if _CURRENT is None:
        print(value)
    else:
        _CURRENT.set(name, value)


def child_stdout() -> TextIO | None:
    """Where a child that prints for the user goes. It would write past
    the capture, into the object."""
    return None if _CURRENT is None else sys.stderr


def refusal(args: argparse.Namespace, path: Sequence[str]) -> str | None:
    """Why this command line cannot answer in JSON, if it cannot."""
    reason = NO_REPORT.get(path[0]) if path else None
    if reason is not None:
        return f"'{path[0]}' cannot be used with '--format json': {reason}"
    given = vars(args)
    for name in ("template", "dot"):
        if given.get(name):
            return f"the argument '--{name}' cannot be used with '--format json'"
    return None


def run(args: argparse.Namespace, path: Sequence[str], command: Callable[[], int]) -> int:
    """Run `command` and print its report. Nothing is printed when it
    fails before it has a result."""
    global _CURRENT
    if path and path[0] in _OWN_FORMAT and "format" in vars(args):
        args.format = JSON
        return command()
    stdout, captured = sys.stdout, io.TextIOWrapper(
        io.BytesIO(), encoding="utf-8", errors="surrogateescape", write_through=True)
    report = _CURRENT = Report()
    sys.stdout = captured
    try:
        code = command()
    finally:
        sys.stdout = stdout
        _CURRENT = None
    captured.flush()
    text = captured.buffer.getvalue().decode("utf-8", "surrogateescape")
    out = report.as_dict(text)
    if out or code == 0:
        print(json.dumps(out, indent=2))
    return code
