"""Answer a shell completion."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from argcomplete.finders import CompletionFinder
from typing_extensions import override

from . import completers
from .command_line import GLOBALS, RecursiveAliasError, add_globals

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from .command_line import CommandLine

    #: Take a command line apart, declaring what it needs declared.
    Enter = Callable[[argparse.ArgumentParser, Sequence[str]], CommandLine]

# `-h` and `--help` are argparse's own, and they are noise beside the
# candidates a reader is after.
_NOT_OFFERED: Final = ("-h", "--help")

_GLOBAL_DESTS: Final = frozenset(option.dest for option in GLOBALS)


class _Finder(CompletionFinder):
    """Completes what the user's aliases stand for."""

    # Set from outside: calling a finder runs its `__init__` again.
    root: argparse.ArgumentParser
    enter: Enter

    @override
    def _get_completions(self, comp_words: list[str], cword_prefix: str,
                         cword_prequote: str, last_wordbreak_pos: int | None) -> list[str]:
        words = self._expanded(comp_words[1:], cword_prefix)
        return super()._get_completions(
            [comp_words[0], *words], cword_prefix, cword_prequote, last_wordbreak_pos)

    @override
    def _include_options(self, action: argparse.Action, cword_prefix: str) -> list[str]:
        if not cword_prefix and action.dest in _GLOBAL_DESTS:
            # Every command takes them, and they would bury its own.
            return []
        return super()._include_options(action, cword_prefix)

    def _expanded(self, words: list[str], typed: str) -> list[str]:
        from pyjj_cli.commands import aliases

        try:
            words = aliases.expand_for_completion(self.root, words, typed)
            line = self.enter(self.root, words)
        except RecursiveAliasError:
            # The shell has no place to show it.
            entered = [self.root]
        else:
            entered = line.parsers
        for parser in entered:
            add_globals(parser)
        completers.attach(self.root)
        return words


def complete(parser: argparse.ArgumentParser, enter: Enter) -> None:
    """Print the candidates for `COMP_LINE`, and exit."""
    finder = _Finder()
    finder.root = parser
    finder.enter = enter
    finder(parser, exclude=_NOT_OFFERED)
