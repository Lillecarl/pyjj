"""`jj fix`'s tools: reading `fix.tools`, matching files, running tools.

Shared by `pyjj fix` and `pyjj.Transaction.fix`. Ported from jj 0.48's
`cli/src/commands/fix.rs`, whose rules are not the obvious ones:

- Tool patterns are filesets, as on the command line. ``"src"`` is a
  directory prefix and ``"glob:**/*.py"`` a glob, matched from the
  workspace root.
- A tool that fails to start or exits non-zero is skipped for that file
  and the chain goes on with the content it had; jj only warns.
- Empty files go to no tool.
- A tool with ``line-range-args`` gets the lines that changed against
  the base, unless every line is asked for. ``line-range-arg``, a single
  string, is the deprecated spelling jj still reads.

Nothing here prints. Each function returns what happened, and the CLI
words it as jj does.
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pyjj_bindings import Commit, FileToFix, UserSettings

__all__ = ["ConfigError", "Configured", "Outcome", "Tool", "ToolRun", "configured",
           "matched_paths", "run"]


class ConfigError(PyjjError):
    """The `fix.tools` table cannot be used. The message is jj's."""


@dataclass(frozen=True, slots=True)
class Tool:
    """One enabled entry of the `fix.tools` table."""

    name: str
    command: tuple[str, ...]
    patterns: tuple[str, ...]
    line_range_args: tuple[str, ...] = ()
    run_if_zero_line_ranges: bool = False


@dataclass(frozen=True, slots=True)
class Configured:
    """The enabled tools, in the order jj runs them (by name), and the
    names of tools that still use the deprecated ``line-range-arg``."""

    tools: tuple[Tool, ...]
    deprecated: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolRun:
    """A tool run worth reporting: it failed, or it wrote to stderr.

    `returncode` is `None` when the tool did not start. A failed run
    left the file as it was before that tool.
    """

    tool: Tool
    path: str
    returncode: int | None
    stderr: bytes

    @property
    def failed(self) -> bool:
        return self.returncode != 0


@dataclass(frozen=True, slots=True)
class Outcome:
    """One file after its chain of tools."""

    content: bytes
    runs: tuple[ToolRun, ...] = ()


def _strings(settings: UserSettings, key: str) -> list[str] | None:
    """A string list, or a string split as a shell would, as jj's
    `CommandNameAndArgs` accepts both."""
    try:
        return settings.get_string_list(key)
    except _bindings.JjError:
        text = settings.get_string(key)
        return None if text is None else shlex.split(text)


def configured(settings: UserSettings) -> Configured:
    """Read `fix.tools`. Raises `ConfigError` with jj's message when no
    tool is configured, none is enabled, or one is set up wrongly."""
    tools: list[Tool] = []
    deprecated: list[str] = []
    for name in sorted(settings.table_keys("fix.tools")):
        key = f"fix.tools.{name}"
        command = _strings(settings, f"{key}.command")
        if not command:
            raise ConfigError(f"`{key}.command` is not set")
        ranges = settings.get_string_list(f"{key}.line-range-args")
        if ranges is None:
            single = settings.get_string(f"{key}.line-range-arg")
            if single is not None:
                ranges = [single]
                deprecated.append(name)
        run_if_zero = bool(settings.get_bool(f"{key}.run-tool-if-zero-line-ranges"))
        if run_if_zero and not ranges:
            raise ConfigError("run-tool-if-zero-line-ranges can only be "
                            "set when line-range-args is set")
        if settings.get_bool(f"{key}.enabled") is False:
            continue
        tools.append(Tool(name, tuple(command),
                          tuple(settings.get_string_list(f"{key}.patterns") or ()),
                          tuple(ranges or ()), run_if_zero))
    if not settings.table_keys("fix.tools"):
        raise ConfigError("No `fix.tools` are configured")
    if not tools:
        raise ConfigError("At least one entry of `fix.tools` must be enabled.")
    return Configured(tuple(tools), tuple(deprecated))


def matched_paths(tool: Tool, settings: UserSettings, root: str,
                  commits: Iterable[Commit]) -> frozenset[str]:
    """The paths in `commits` that `tool`'s patterns match.

    A fileset matches by path alone, so the union over the commits being
    fixed covers every file `jj fix` could hand the tool.
    """
    if not tool.patterns:
        return frozenset()
    found: set[str] = set()
    for commit in commits:
        found.update(commit.match_filesets(settings, root, list(tool.patterns))[0])
    return frozenset(found)


def run(tools: Sequence[Tool], file: FileToFix, root: str, *,
        all_lines: bool = False) -> Outcome:
    """Pass `file` through `tools` in order, each taking what the last
    one left. `tools` are the ones whose patterns match the file."""
    if not tools or not file.content:
        return Outcome(file.content)
    base = None if all_lines else file.base_content
    content = file.content
    runs: list[ToolRun] = []
    for tool in tools:
        extra: list[str] = []
        if tool.line_range_args:
            ranges = _bindings.changed_line_ranges(base, content)
            if not ranges and not tool.run_if_zero_line_ranges:
                continue
            extra = [arg.replace("$first", str(first)).replace("$last", str(last))
                     for first, last in ranges for arg in tool.line_range_args]
        argv = [arg.replace("$path", file.path).replace("$root", root)
                for arg in tool.command] + extra
        try:
            done = subprocess.run(argv, input=content, capture_output=True,
                                  cwd=root, check=False)
        except OSError as e:
            runs.append(ToolRun(tool, file.path, None, str(e).encode()))
            continue
        if done.returncode != 0 or done.stderr:
            runs.append(ToolRun(tool, file.path, done.returncode, done.stderr))
        if done.returncode == 0:
            content = done.stdout
    return Outcome(content, tuple(runs))
