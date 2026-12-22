"""Global options, aliases and the default command, against pinned jj.

jj takes a global option on either side of the command, and lets the
config name commands. `pyjj_cli/cli/command_line.py` reads both.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import TYPE_CHECKING, NamedTuple

import pytest

from pyjj_cli.__main__ import build_parser
from pyjj_cli.cli.command_line import (
    GLOBALS,
    RecursiveAliasError,
    expand_aliases,
    scan,
    subcommands,
)

if TYPE_CHECKING:
    from pathlib import Path

JJ = os.environ.get("PYJJ_PARITY_JJ") or "jj"
PYJJ = (sys.executable, "-m", "pyjj_cli")

CONFIG = """\
user.name = "A"
user.email = "a@example.com"

[aliases]
where = ["root"]
there = ["where", "--quiet"]
"a.b" = ["root"]
table = { definition = ["root"] }
off = { definition = ["root"], enabled = false }
number = 3
loop = ["pool"]
pool = ["loop"]
status = ["root"]
st = ["root"]
in-sub = ["bookmark"]
elsewhere = ["-R", "../other", "root"]
"""


class Result(NamedTuple):
    status: int
    stdout: str
    stderr: str


class Sandbox:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = root / "repo"
        self.config = root / "config.toml"
        self.config.write_text(CONFIG)
        for name in ("repo", "other"):
            assert self.run((JJ,), "git", "init", name, cwd=root).status == 0

    def run(self, program: tuple[str, ...], *argv: str,
            cwd: Path | None = None) -> Result:
        done = subprocess.run(
            [*program, *argv], cwd=cwd or self.repo, text=True,
            capture_output=True, stdin=subprocess.DEVNULL,
            env={**os.environ, "HOME": str(self.root), "NO_COLOR": "1",
                 "XDG_CONFIG_HOME": str(self.root / "xdg"),
                 "JJ_CONFIG": str(self.config)})
        return Result(done.returncode, done.stdout, done.stderr)

    def both(self, *argv: str) -> tuple[Result, Result]:
        return self.run((JJ,), *argv), self.run(PYJJ, *argv)


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory) -> Sandbox:
    return Sandbox(tmp_path_factory.mktemp("command-line"))


@pytest.fixture(scope="module")
def parser():
    return build_parser()


VALUES = {"repository": "../other", "at_operation": "@", "color": "never", "format": "json",
          "config": "ui.color=never", "config_file": "../config.toml"}


@pytest.mark.parametrize("option", GLOBALS, ids=lambda option: option.dest)
def test_a_global_option_goes_on_either_side(sandbox, option):
    for flag in option.flags:
        given = [flag] if option.metavar is None else [flag, VALUES[option.dest]]
        for argv in ([*given, "root"], ["root", *given]):
            jj, py = sandbox.both(*argv)
            assert py.status == 0, py.stderr
            if option.dest in ("allow_nonff", "format"):  # pyjj's own
                continue
            assert (py.status, py.stdout) == (jj.status, jj.stdout)


@pytest.mark.parametrize("argv", [
    ("util", "exec", "echo", "a", "--quiet", "--color", "never"),
    ("util", "exec", "--", "echo", "a", "--quiet", "--color", "never", "-R", "x"),
    ("util", "exec", "echo", "--", "a", "--quiet"),
    ("util", "exec", "echo", "--", "a", "--", "b"),
    ("util", "exec", "echo", "-n"),
    ("run", "--ignore-changes", "--passthrough", "--", "echo", "--debug"),
    ("root", "--config"),
    ("root", "--config", "--quiet"),
    ("root", "--at-op"),
    ("root", "--color", "sometimes"),
    ("root", "--quiet=1"),
], ids=" ".join)
def test_a_command_line_reads_as_in_jj(sandbox, argv):
    jj, py = sandbox.both(*argv)
    assert (py.status, py.stdout) == (jj.status, jj.stdout), py.stderr


def test_a_script_owns_what_follows_it(parser):
    line = scan(parser, ["python", "s.py", "--quiet", "-R", "x"])
    assert line.words == ["python", "s.py", "--quiet", "-R", "x"]
    assert not line.found


def test_options_may_stand_between_arguments(parser):
    line = scan(parser, ["log", "a", "-pR", "x", "b", "-n", "3", "--", "-c"])
    assert line.repository == "x"
    args = parser.parse_args(line.words)
    assert (args.filesets, args.limit, args.patch) == (["a", "b", "-c"], 3, True)


def test_a_flag_is_not_the_value_of_a_global_option(parser):
    line = scan(parser, ["--config", "--ignore-immutable", "new"])
    assert line.error is not None
    assert line.error.startswith("a value is required for '--config")


def test_config_layers_keep_their_order(parser):
    line = scan(parser, ["--config", "a=1", "log", "--config-file=f", "--config", "a=2"])
    assert line.config_args == [("config", "a=1"), ("config-file", "f"), ("config", "a=2")]


@pytest.mark.parametrize("argv", [
    ("where",), ("there",), ("a.b",), ("table",), ("off",), ("number",),
    ("st",), ("in-sub", "list"), ("elsewhere",), ("nonsense",),
    ("where", "--color", "never"), ("where", "nonsense"),
    ("--config", 'aliases.late=["root"]', "late"),
], ids=" ".join)
def test_an_alias_runs_what_it_stands_for(sandbox, argv):
    jj, py = sandbox.both(*argv)
    assert (py.status, py.stdout) == (jj.status, jj.stdout), py.stderr
    warnings = [line for line in jj.stderr.splitlines()
                if line.startswith("Warning") and "status" not in line
                and ("number" not in line or argv == ("number",))]
    assert [line for line in py.stderr.splitlines() if line.startswith("Warning")
            and ("number" not in line or argv == ("number",))] == warnings


def test_a_recursive_alias_is_refused(sandbox):
    jj, py = sandbox.both("loop")
    assert py.status == jj.status == 1
    assert py.stderr.splitlines()[-1] == jj.stderr.splitlines()[-1]


def test_an_alias_may_come_up_twice(parser):
    """It is recursive only when its own definition leads back to it."""
    aliases = {"a": ["-R", "x", "b"], "b": ["log"], "c": ["c"]}
    assert expand_aliases(parser, ["a", "b"], aliases) == ["-R", "x", "log", "b"]
    with pytest.raises(RecursiveAliasError, match="`c`"):
        expand_aliases(parser, ["c"], aliases)


@pytest.mark.parametrize("value", [
    None, '"root"', '"where"', '["config", "get", "user.name"]', '"root --quiet"',
])
def test_no_command_runs_the_default_one(sandbox, value):
    if value is not None:
        sandbox.config.write_text(f"ui.default-command = {value}\n{CONFIG}")
    try:
        for argv in ((), ("--no-pager",)):
            jj, py = sandbox.both(*argv)
            assert py.status == jj.status, py.stderr
            if value is not None:
                assert py.stdout == jj.stdout
            hints = [[line.replace("`jj", "`pyjj") for line in result.stderr.splitlines()
                      if "default-command" in line or line.startswith("Hint")]
                     for result in (jj, py)]
            assert hints[1] == hints[0]
    finally:
        sandbox.config.write_text(CONFIG)


def test_jj_s_own_short_names_all_work(sandbox, parser):
    """jj lists them in its manual, hidden ones aside."""
    manual = sandbox.run((JJ,), "util", "markdown-help").stdout
    sections = re.findall(r"^## `jj ([a-z -]+)`$(.*?)(?=^## |\Z)", manual, re.M | re.S)
    found = 0
    for command, text in sections:
        *parents, name = command.split()
        aliases = re.search(r"^\*\*Command Alias(?:es)?:\*\* (.*)$", text, re.M)
        for alias in re.findall(r"`([^`]+)`", aliases[1]) if aliases else ():
            found += 1
            commands = subcommands(scan(parser, parents).parsers[-1])
            assert commands is not None
            assert commands.get(alias) is commands[name], f"{command}: {alias}"
    assert found > 15


def test_a_command_alone_prints_its_help(sandbox):
    result = sandbox.run(PYJJ, "bookmark")
    assert result.status == 2
    assert result.stdout == ""
    assert "usage: pyjj bookmark" in result.stderr
    assert "advance" in result.stderr
