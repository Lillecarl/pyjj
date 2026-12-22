"""Which arguments refuse each other, measured on both CLIs.

clap checks its declared conflicts before a command runs, and so does
argparse, so every pair of arguments of every command can be tried in an
empty directory. `pyjj_cli/cli/conflicts.py` is the table this keeps
honest, in both directions.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING

import pytest

from pyjj_cli.__main__ import build_parser

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: Tried in order until jj parses the argument by itself.
VALUES = ("x", "1", "sha1", "name", "repo", "bash", "A <a@example.com>",
          "2020-01-01T00:00:00Z")

#: What jj says about an argument it does not take, or a bad value.
NOT_USABLE = ("unexpected argument", "invalid value",
              "unrecognized subcommand", "does not have a")

REFUSED = "cannot be used with"


@dataclass(frozen=True)
class Argument:
    """One argument of a command, and the argv that gives it."""

    name: str
    argv: tuple[str, ...]
    #: Positionals that argv has to fill to reach this one.
    before: tuple[str, ...] = ()


@dataclass(frozen=True)
class Pair:
    command: tuple[str, ...]
    a: Argument
    b: Argument

    @property
    def argv(self) -> tuple[str, ...]:
        return (*self.command, *self.a.argv, *self.b.argv)

    def __str__(self) -> str:
        return f"{' '.join(self.command)}: {self.a.name} {self.b.name}"


@dataclass(frozen=True)
class Jj:
    cwd: Path

    def stderr(self, argv: tuple[str, ...]) -> str:
        return subprocess.run(
            [os.environ.get("PYJJ_PARITY_JJ") or "jj", *argv],
            cwd=self.cwd, text=True, capture_output=True,
            stdin=subprocess.DEVNULL,
            env={"HOME": str(self.cwd), "XDG_CONFIG_HOME": str(self.cwd),
                 "PATH": os.environ["PATH"], "JJ_EDITOR": "false"},
        ).stderr

    def usable(self, command: tuple[str, ...],
               ways: list[Argument]) -> Argument | None:
        for way in ways:
            error = self.stderr((*command, *way.argv))
            if not any(text in error for text in NOT_USABLE):
                return way
        return None

    def refuses(self, pair: Pair) -> bool:
        return REFUSED in self.stderr(pair.argv)


def commands(parser: argparse.ArgumentParser, path: tuple[str, ...] = (),
             ) -> Iterator[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    groups = [action for action in parser._actions
              if isinstance(action, argparse._SubParsersAction)]
    if not groups:
        yield path, parser
    for group in groups:
        seen: set[int] = set()
        for name, sub in group.choices.items():
            if id(sub) not in seen:
                seen.add(id(sub))
                yield from commands(sub, (*path, name))


def ways_to_give(parser: argparse.ArgumentParser) -> Iterator[list[Argument]]:
    """For each argument, the argv worth trying on jj."""
    before: tuple[str, ...] = ()
    for action in parser._actions:
        if action.dest == "help" or action.nargs == argparse.REMAINDER:
            continue
        values = (*(str(choice) for choice in action.choices or ()), *VALUES)
        if action.option_strings:
            names = sorted(action.option_strings, key=len, reverse=True)
            yield [Argument(names[0], argv) for name in names for argv in
                   ([(name,)] if action.nargs == 0
                    else [(name, value) for value in values])]
        else:
            name = f"<{action.dest}>"
            yield [Argument(name, (*("x" for _ in before), value), before)
                   for value in values]
            before = (*before, name)


def pyjj_refuses(parser: argparse.ArgumentParser, pair: Pair) -> bool:
    err = io.StringIO()
    with (contextlib.redirect_stderr(err), contextlib.redirect_stdout(err),
          contextlib.suppress(SystemExit)):
        parser.parse_args(pair.argv)
    return "not allowed with argument" in err.getvalue()


def names(pairs: set[Pair]) -> set[str]:
    """The refused pairs, without those a filled positional explains."""
    refused = {(p.command, p.a.name, p.b.name) for p in pairs}
    return {str(p) for p in pairs
            if not any((p.command, p.a.name, filled) in refused
                       for filled in p.b.before)}


@pytest.fixture(scope="module")
def refusals(tmp_path_factory) -> tuple[set[str], set[str]]:
    """The pairs jj refuses, and the pairs pyjj refuses."""
    # Read-only: a pair jj accepts goes on to run, and must leave nothing.
    cwd = tmp_path_factory.mktemp("conflicts")
    cwd.chmod(0o555)
    jj = Jj(cwd)
    parser = build_parser()
    with ThreadPoolExecutor(4) as pool:
        found = [(command, pool.submit(jj.usable, command, ways))
                 for command, sub in commands(parser)
                 for ways in ways_to_give(sub)]
        usable: dict[tuple[str, ...], list[Argument]] = {}
        for command, future in found:
            if (argument := future.result()) is not None:
                usable.setdefault(command, []).append(argument)
        pairs = [Pair(command, a, b)
                 for command, arguments in usable.items()
                 for a, b in combinations(
                     sorted(arguments, key=lambda a: a.name.startswith("<")), 2)
                 if not a.name.startswith("<")]
        by_jj = {pair for pair, refused in
                 zip(pairs, pool.map(jj.refuses, pairs), strict=True) if refused}
    return names(by_jj), names({p for p in pairs if pyjj_refuses(parser, p)})


def test_the_measurement_itself_works(refusals):
    jj, _pyjj = refusals
    assert len(jj) > 200
    assert {"diff: --revisions --to", "debug object view: --op <id>",
            "next: --conflict <amount>"} <= jj


def test_pyjj_refuses_what_jj_refuses(refusals):
    jj, pyjj = refusals
    assert sorted(jj - pyjj) == []


def test_pyjj_refuses_nothing_jj_accepts(refusals):
    jj, pyjj = refusals
    assert sorted(pyjj - jj) == []
