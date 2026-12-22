"""The user's own command names: `[aliases]` and `ui.default-command`.

As in jj, both come from the config of the workspace around the current
directory. `-R` and `--config` do not reach them, because an alias may
hold either.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING, Final

import pyjj

from ..cli.command_line import expand_aliases, names_no_command, scan
from .common import PROG, workspace_dir

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

#: What runs when nothing names a command.
_FALLBACK: Final = "log"


def expand(parser: argparse.ArgumentParser, argv: Sequence[str]) -> list[str]:
    """`argv` naming one of pyjj's own commands, where the config can
    make it so."""
    line = scan(parser, argv)
    settings = _settings(os.getcwd())
    expanded = _expand(parser, argv, settings)
    if line.repository or line.config_args:
        elsewhere = _settings(line.repository or os.getcwd())
        try:
            elsewhere = elsewhere.with_command_args(line.config_args)
        except pyjj.JjError:
            # The command itself reports a config argument it cannot read.
            return expanded
        if _expand(parser, argv, elsewhere, quiet=True) != expanded:
            print("Warning: Command aliases cannot be loaded from "
                  "-R/--repository path or --config/--config-file arguments.",
                  file=sys.stderr)
    return expanded


def expand_for_completion(parser: argparse.ArgumentParser,
                          words: Sequence[str], typed: str) -> list[str]:
    """The same, for the words left of the one being typed. That one is
    still unfinished, so it is no alias, but it may name a command."""
    settings = _settings(os.getcwd())
    words = expand_aliases(parser, words, _aliases(settings, quiet=True))
    if typed.startswith("-") and names_no_command(parser, [*words, typed]):
        words = expand_aliases(parser, [*_default_command(settings, quiet=True), *words],
                               _aliases(settings, quiet=True))
    return words


def _expand(parser: argparse.ArgumentParser, argv: Sequence[str],
            settings: pyjj.raw.UserSettings, quiet: bool = False) -> list[str]:
    aliases = _aliases(settings, quiet)
    expanded = expand_aliases(parser, argv, aliases)
    if names_no_command(parser, expanded):
        expanded = [*_default_command(settings, quiet), *expanded]
    return expand_aliases(parser, expanded, aliases)


def _settings(path: str) -> pyjj.raw.UserSettings:
    settings = pyjj.raw.UserSettings()
    try:
        ws = pyjj.raw.Workspace.load(settings, workspace_dir(path))
    except pyjj.JjError:
        # No workspace here: the user's own config still names aliases.
        return settings
    return pyjj.raw.UserSettings.for_repo(ws.repo_path, ws.workspace_root)


def _aliases(settings: pyjj.raw.UserSettings, quiet: bool) -> Mapping[str, list[str]]:
    aliases: dict[str, list[str]] = {}
    for name in settings.table_keys("aliases"):
        # A TOML string: a dotted key takes a name with a dot in quotes.
        key = f"aliases.{json.dumps(name, ensure_ascii=False)}"
        if settings.get_bool(f"{key}.enabled") is False:
            continue
        try:
            definition = settings.get_string_list(key)
        except pyjj.JjError as error:
            try:
                definition = settings.get_string_list(f"{key}.definition")
            except pyjj.JjError:
                definition = None
            if definition is None and not quiet:
                print(f"Warning: Failed to load `aliases.{name}`: Expected a "
                      f"string list or a table with a `definition`\n"
                      f"Caused by: {error}", file=sys.stderr)
        if definition is not None:
            aliases[name] = definition
    return aliases


def _default_command(settings: pyjj.raw.UserSettings, quiet: bool) -> list[str]:
    key = "ui.default-command"
    try:
        name = settings.get_string(key)
    except pyjj.JjError:
        # Not a string, so it must be a list.
        return settings.get_string_list(key) or [_FALLBACK]
    if name is None:
        if not quiet:
            print(f"Hint: Use `{PROG} -h` for a list of available commands.\n"
                  f"Run `{PROG} config set --user {key} {_FALLBACK}` to "
                  "disable this message.", file=sys.stderr)
        return [_FALLBACK]
    if " " in name and not quiet:
        elements = ", ".join(json.dumps(word) for word in name.split())
        print(f"Warning: To include flags/arguments in `{key}`, use an array "
              f"instead of a string: `{key} = [{elements}]`", file=sys.stderr)
    return [name]
