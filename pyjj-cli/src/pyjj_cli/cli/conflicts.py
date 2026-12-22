"""Which flags refuse each other, as jj's clap declares it.

One table in place of a check per command body: `build_parser` hands
every rule to argparse, which then refuses the combination itself (exit
2, before a handler runs). Completion and `pyjj mcp` read the same
groups.

`test_cli_conflicts` tries every pair of flags on the pinned jj and on
this parser, so a rule jj has and this table lacks fails there.

A rule names flags by any spelling, and a positional as `<dest>`.
"""

from __future__ import annotations

import argparse
from typing import Final

#: Arguments of which a command line may give one.
Rule = tuple[str, ...]


def _against(flag: str, *others: str) -> list[Rule]:
    """`flag` refuses each of `others`, which may combine."""
    return [(flag, other) for other in others]


_SHORT_FORMATS: Final = ("--summary", "--stat", "--name-only", "--types")
_LONG_FORMATS: Final = ("--git", "--color-words")
_WHITESPACE: Final = ("--ignore-all-space", "--ignore-space-change")
_DIFF: Final = (*_SHORT_FORMATS, *_LONG_FORMATS, *_WHITESPACE,
                "--context", "--tool")
#: What shapes a row or its order, and so has nothing to act on in a
#: DOT graph. `--template` does: it writes the node labels.
_DOT: Final = ("--no-graph", "--reversed", "--patch",
               *_SHORT_FORMATS, *_LONG_FORMATS)

#: Rules for every command that has at least two of the named flags.
EVERYWHERE: Final[list[Rule]] = [
    _SHORT_FORMATS,
    _LONG_FORMATS,
    _WHITESPACE,
    ("--user", "--repo", "--workspace", "--file"),
    ("--colocate", "--no-colocate"),
    ("--remote", "--all-remotes"),
    *_against("--onto", "--insert-after", "--insert-before"),
    *_against("--destination", "--insert-after", "--insert-before"),
    ("--message", "--stdin"),
]

#: Rules for one command. A name the command lacks is an error.
COMMANDS: Final[dict[str, list[Rule]]] = {
    "bookmark list": _against("--all-remotes", "--tracked", "--conflicted"),
    "config list": _against("--include-defaults",
                            "--user", "--repo", "--workspace"),
    "converge": [("--interactive", "--no-interactive")],
    "debug object file": [("<id>", "--revision")],
    "debug object symlink": [("<id>", "--revision")],
    "debug object tree": [("<id>", "--revision")],
    "debug object view": [("<id>", "--op")],
    "debug tree": [("--id", "--revision")],
    "diff": [
        *_against("--revisions", "--from", "--to"),
        *_against("--template", *_SHORT_FORMATS, *_LONG_FORMATS, "--tool"),
    ],
    "diffedit": _against("--revision", "--from", "--to"),
    "evolog": _against("--dot", *_DOT),
    "file search": [("--name-only", "--line-number"),
                    ("--binary-as-text", "--skip-binary")],
    "git fetch": _against("--tracked", "--branch", "--tag"),
    "git init": _against("--git-repo", "--colocate", "--object-hash"),
    "git push": [
        ("--all", "--tracked"),
        *(rule for every in ("--all", "--tracked", "--deleted")
          for rule in _against(every, "--bookmark", "--tag", "--change",
                               "--named", "--revision")),
    ],
    "git remote set-url": [("<url>", "--fetch")],
    "graph apply": [("--allow-conflicts", "--abort-on-conflict")],
    "hunk commit": [("<spec>", "--spec-file")],
    "hunk split": [("<spec>", "--spec-file")],
    "hunk squash": [("<spec>", "--spec-file")],
    "log": [
        *_against("--count", "--patch", "--no-graph", "--reversed",
                  "--template", "--dot", *_DIFF),
        *_against("--dot", *_DOT),
    ],
    "metaedit": [("--author", "--update-author"),
                 ("--author-timestamp", "--update-author-timestamp")],
    "new": [rule for insert in ("--insert-after", "--insert-before")
            for rule in _against(insert, "-o", "<parents_pos>")],
    "next": [("--edit", "--no-edit"), ("--conflict", "<amount>")],
    "op diff": _against("--operation", "--from", "--to"),
    "op log": _against("--dot", "--op-diff", *_DOT),
    "op show": _against("--no-op-diff", "--patch", *_DIFF),
    "prev": [("--edit", "--no-edit"), ("--conflict", "<amount>")],
    "rebase": [("--revisions", "--source", "--branch")],
    "resolve": [("--list", "--tool")],
    "restore": _against("--changes-in", "--from", "--into"),
    "run": [("--ignore-changes", "--restore-descendants")],
    "show": _against("--no-patch", *_DIFF),
    "sparse set": [("--clear", "--remove")],
    "split": _against("--parallel", "--onto", "--destination",
                      "--insert-after", "--insert-before"),
    "squash": [
        *_against("--revision", "--from", "--onto", "--into",
                  "--insert-after", "--insert-before"),
        *_against("--into", "--onto", "--insert-after", "--insert-before"),
        ("--message", "--use-destination-message"),
    ],
    "tag list": _against("--all-remotes", "--tracked", "--conflicted"),
}

#: Second names registered as parsers of their own.
_SAME_AS: Final = {"operation": "op"}

#: Holds the user's own commands, whose flags mean what their authors say.
_EXTENSIONS: Final = "workflow"


def declare(parser: argparse.ArgumentParser) -> None:
    """Hand every rule to argparse, once all commands are registered."""
    unused = set(COMMANDS)
    _declare(parser, (), unused)
    if unused:
        raise ValueError(f"conflict rules for unknown commands: {sorted(unused)}")


def _declare(parser: argparse.ArgumentParser, path: tuple[str, ...],
             unused: set[str]) -> None:
    named = _named_actions(parser)
    for rule in EVERYWHERE:
        _exclusive(parser, [named[name] for name in rule if name in named])
    command = " ".join(path)
    for rule in COMMANDS.get(command, ()):
        _exclusive(parser, [named[name] for name in rule])
    unused.discard(command)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            # An alias shares its parser; the first name is the real one.
            subs = {id(sub): (name, sub)
                    for name, sub in reversed(action.choices.items())}
            for name, sub in subs.values():
                if name != _EXTENSIONS:
                    _declare(sub, (*path, _SAME_AS.get(name, name)), unused)


def _named_actions(parser: argparse.ArgumentParser) -> dict[str, argparse.Action]:
    named = dict(parser._option_string_actions)
    named |= {f"<{action.dest}>": action for action in parser._actions
              if not action.option_strings}
    return named


def _exclusive(parser: argparse.ArgumentParser,
               actions: list[argparse.Action]) -> None:
    if len(actions) < 2:
        return
    # argparse can only create an argument inside a group, not take one
    # in, and a flag of two rules needs two groups.
    parser.add_mutually_exclusive_group()._group_actions.extend(actions)
