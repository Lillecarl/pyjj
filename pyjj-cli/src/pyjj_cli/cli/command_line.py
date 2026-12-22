"""What argparse cannot read from jj's command line, read by one scanner.

- jj takes its global options on either side of the command. `scan`
  lifts them out, wherever they stand.
- jj takes a command's options between its arguments (`diff a --git b`).
  `scan` puts the options first.
- A word that names no command may be an alias of the user's, and a line
  with no command runs `ui.default-command`. `expand` replaces both.

`scan` walks the argparse tree, so it knows which words are values of an
option and where a command's own arguments start. Nothing after `--` is
an option of pyjj's.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True, slots=True)
class Global:
    """One of jj's global options. No `metavar`: a flag without a value."""

    flags: tuple[str, ...]
    dest: str
    help: str
    metavar: str | None = None
    choices: tuple[str, ...] = ()

    @property
    def usage(self) -> str:
        long = next(flag for flag in self.flags if flag.startswith("--"))
        return f"{long} <{self.metavar}>"


#: What `--color` and `ui.color` take.
COLOR_CHOICES: Final = ("always", "never", "debug", "auto")

FORMAT_CHOICES: Final = ("text", "json")

#: The options that add a config layer, by the kind of layer. Their order
#: on the command line decides which one wins.
CONFIG_KINDS: Final = {"config": "config", "config_file": "config-file"}

GLOBALS: Final = (
    Global(("-R", "--repository"), "repository",
           "Path to the workspace to operate on (default: search up from "
           "the current directory)", "REPOSITORY"),
    Global(("--ignore-working-copy",), "ignore_working_copy",
           "Don't snapshot the working copy, and don't update it"),
    Global(("--no-integrate-operation",), "no_integrate_operation",
           "Write the operation, but leave it out of the operation log and "
           "print its id"),
    Global(("--ignore-immutable",), "ignore_immutable",
           "Allow rewriting immutable commits"),
    Global(("--at-operation", "--at-op"), "at_operation",
           "Operation to load the repo at", "OPERATION"),
    Global(("--color",), "color", "When to colorize output", "WHEN",
           COLOR_CHOICES),
    Global(("--format",), "format",
           "json: print the result as one JSON object", "FORMAT", FORMAT_CHOICES),
    Global(("--config",), "config",
           "Additional configuration options (can be repeated)", "NAME=VALUE"),
    Global(("--config-file",), "config_file",
           "Additional configuration files (can be repeated)", "PATH"),
    Global(("--allow-nonff",), "allow_nonff",
           "Allow moving a fast-forward-only bookmark backwards or sideways"),
    Global(("--no-pager",), "no_pager",
           "Accepted for jj compatibility; pyjj has no pager"),
    Global(("--quiet",), "quiet", "Accepted for jj compatibility; ignored"),
    Global(("--debug",), "debug", "Accepted for jj compatibility; ignored"),
)

_BY_FLAG: Final = {flag: g for g in GLOBALS for flag in g.flags}

#: jj leaves a line with one of these alone, so that `jj -h` is no `log`.
_PRIORITY_FLAGS: Final = frozenset({"-h", "--help", "-V", "--version"})


@dataclass(slots=True)
class CommandLine:
    """A command line, taken apart."""

    #: The parsers it enters: the program's, the command's, a subcommand's.
    parsers: list[argparse.ArgumentParser]
    #: The names of the commands it enters, never an alias.
    path: list[str] = field(default_factory=list)
    #: The rest, without the global options, as argparse can read it.
    words: list[str] = field(default_factory=list)
    #: The global options but `--config` and `--config-file`, by `dest`.
    found: dict[str, str | bool] = field(default_factory=dict)
    #: `--config` and `--config-file` as `(kind, text)`, in their order.
    config_args: list[tuple[str, str]] = field(default_factory=list)
    #: Where in argv a word stands in place of a command and names none.
    unknown: int | None = None
    #: What is wrong with a global option, in clap's words. Only a line
    #: about to run is refused for it: a half-typed one completes.
    error: str | None = None

    @property
    def repository(self) -> str | None:
        value = self.found.get("repository")
        return value if isinstance(value, str) else None


def scan(parser: argparse.ArgumentParser, argv: Sequence[str]) -> CommandLine:
    """Take `argv` (without the program name) apart."""
    return _Scan(parser, argv).run()


class _Scan:
    def __init__(self, parser: argparse.ArgumentParser, argv: Sequence[str]) -> None:
        self.argv = argv
        self.at = 0
        self.parser = parser
        self.line = CommandLine(parsers=[parser])
        self.options: list[str] = []
        # An option that takes as many values as follow it would take the
        # arguments too, once they stand behind it.
        self.open_ended = False

    def run(self) -> CommandLine:
        line = self.line
        arguments: list[str] = []
        while self.at < len(self.argv):
            word = self.argv[self.at]
            if word == "--":
                return self._finish(["--", *arguments, *self.argv[self.at + 1:]])
            if self._lift(word):
                continue
            if self._is_option(word):
                if not line.path and self._action(word) is None:
                    # An option of the default command.
                    return self._finish(self.argv[self.at:])
                self._keep_option(word)
                continue
            commands = subcommands(self.parser)
            if commands is None:
                self.at += 1
                arguments.append(word)
                if _owns_the_rest(self.parser):
                    return self._finish([*arguments, *self.argv[self.at:]])
            elif word in commands:
                self.at += 1
                self.parser = commands[word]
                # argparse lists a command's own name before its aliases.
                name = next(name for name, sub in commands.items() if sub is self.parser)
                line.words += [*self.options, name]
                self.options = []
                line.path.append(name)
                line.parsers.append(self.parser)
            else:
                if not line.path:
                    line.unknown = self.at
                return self._finish(self.argv[self.at:])
        if self.open_ended and arguments:
            arguments.insert(0, "--")
        return self._finish(arguments)

    def _finish(self, rest: Sequence[str]) -> CommandLine:
        self.line.words += [*self.options, *rest]
        return self.line

    def _is_option(self, word: str) -> bool:
        # argparse's own answer: `-1` may be a number, and `- x` is text.
        return self.parser._parse_optional(word) is not None

    def _action(self, word: str) -> argparse.Action | None:
        """The option `word` starts with, by argparse's rules."""
        known = self.parser._option_string_actions
        name = word.partition("=")[0]
        if name in known:
            return known[name]
        if not word.startswith("--"):
            return known.get(word[:2])
        # argparse takes a long option by any unambiguous start of it.
        matches = {id(action): action for flag, action in known.items()
                   if flag.startswith(name)}
        return next(iter(matches.values())) if len(matches) == 1 else None

    def _lift(self, word: str) -> bool:
        """Take a global option, unless the command has one of that name."""
        name, equals, value = word.partition("=")
        if not name.startswith("--"):
            return self._lift_short(word)
        option = _BY_FLAG.get(name)
        if option is None or name in self.parser._option_string_actions:
            return False
        self.at += 1
        if option.metavar is None:
            if equals:
                self._refuse(
                    f"unexpected value '{value}' for '{name}' found; no more were expected")
            self.line.found[option.dest] = True
        else:
            self._store(option, value if equals else self._value(option))
        return True

    def _lift_short(self, word: str) -> bool:
        """`-R x`, `-Rx`, and `-pR x` behind flags that take no value."""
        if len(word) < 2 or word[0] != "-":
            return False
        known = self.parser._option_string_actions
        for index, letter in enumerate(word[1:], start=1):
            flag = f"-{letter}"
            option = None if flag in known else _BY_FLAG.get(flag)
            if option is not None:
                self.at += 1
                if index > 1:
                    self.options.append(word[:index])
                value = word[index + 1:].removeprefix("=")
                self._store(option, value or self._value(option))
                return True
            if flag not in known or known[flag].nargs != 0:
                return False
        return False

    def _value(self, option: Global) -> str | None:
        if self.at < len(self.argv):
            value = self.argv[self.at]
            # clap reads another option here, not the value. Eating it
            # would hide it: `--config --ignore-immutable`.
            if value == "-" or not value.startswith("-"):
                self.at += 1
                return value
        self._refuse(
            f"a value is required for '{option.usage}' but none was supplied")
        return None

    def _refuse(self, error: str) -> None:
        if self.line.error is None:
            self.line.error = error

    def _store(self, option: Global, value: str | None) -> None:
        if value is None:
            return
        if option.choices and value not in option.choices:
            self._refuse(
                f"invalid value '{value}' for '{option.usage}'\n"
                f"  [possible values: {', '.join(option.choices)}]")
        if option.dest in CONFIG_KINDS:
            self.line.config_args.append((CONFIG_KINDS[option.dest], value))
        else:
            self.line.found[option.dest] = value

    def _keep_option(self, word: str) -> None:
        """Move an option of the command, and its values, to the front."""
        self.at += 1
        self.options.append(word)
        action, inline = self._valued(word)
        if action is None or inline or action.nargs == 0:
            return
        if action.nargs is None:
            most = 1
        elif isinstance(action.nargs, int):
            most = action.nargs
        else:
            self.open_ended = True
            most = 1 if action.nargs == argparse.OPTIONAL else len(self.argv)
        while most and self.at < len(self.argv):
            value = self.argv[self.at]
            if value == "--" or self._is_option(value):
                return
            self.options.append(value)
            self.at += 1
            most -= 1

    def _valued(self, word: str) -> tuple[argparse.Action | None, bool]:
        """The option in `word` that may take a value, and whether the
        value is in `word` too."""
        if word.startswith("--"):
            return self._action(word), "=" in word
        known = self.parser._option_string_actions
        for index, letter in enumerate(word[1:], start=1):
            action = known.get(f"-{letter}")
            if action is None:
                return None, False
            if action.nargs != 0:
                return action, index + 1 < len(word)
        return None, False


def subcommands(parser: argparse.ArgumentParser) -> Mapping[str, argparse.ArgumentParser] | None:
    """The commands `parser` takes, by every name, or `None`."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return None


def _owns_the_rest(parser: argparse.ArgumentParser) -> bool:
    """Whether what follows the first argument is not pyjj's to read, as
    for a script and its own arguments."""
    return any(action.nargs == argparse.REMAINDER and not action.option_strings
               for action in parser._actions)


def add_globals(parser: argparse.ArgumentParser, *dests: str) -> None:
    """Declare the global options, or those of `dests`, on `parser`, for
    whatever describes it. Parsing does without: `scan` takes them."""
    group = parser.add_argument_group("global options")
    for option in GLOBALS:
        if dests and option.dest not in dests:
            continue
        if any(flag in parser._option_string_actions for flag in option.flags):
            continue
        if option.metavar is None:
            group.add_argument(*option.flags, dest=option.dest, help=option.help,
                               action="store_true", default=argparse.SUPPRESS)
        else:
            group.add_argument(*option.flags, dest=option.dest, help=option.help,
                               metavar=option.metavar, choices=option.choices or None,
                               default=argparse.SUPPRESS)


class RecursiveAliasError(Exception):
    """An alias whose definition leads back to itself."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Recursive alias definition involving `{name}`")


def expand_aliases(parser: argparse.ArgumentParser, argv: Sequence[str],
                   aliases: Mapping[str, Sequence[str]]) -> list[str]:
    """`argv` with the alias in place of its command replaced, until a
    command stands there (`resolve_aliases` in jj's `cli_args.rs`)."""
    argv = list(argv)
    # The aliases that led to this one. An alias later in the line is not
    # a cause of it, so each one ends where its definition does.
    causes: list[tuple[str, int]] = []
    while (at := scan(parser, argv).unknown) is not None:
        name = argv[at]
        definition = aliases.get(name)
        if definition is None:
            break
        from_the_end = len(argv) - at
        causes = [(cause, end) for cause, end in causes if from_the_end > end]
        if any(cause == name for cause, _end in causes):
            raise RecursiveAliasError(name)
        causes.append((name, from_the_end - 1))
        argv[at:at + 1] = definition
    return argv


def names_no_command(parser: argparse.ArgumentParser, argv: Sequence[str]) -> bool:
    """Whether `argv` is a line for `ui.default-command`."""
    if _PRIORITY_FLAGS.intersection(argv):
        return False
    line = scan(parser, argv)
    return not line.path and line.unknown is None


def needs_expansion(parser: argparse.ArgumentParser, argv: Sequence[str]) -> bool:
    """Whether the config decides which command `argv` names."""
    return (scan(parser, argv).unknown is not None
            or names_no_command(parser, argv))
