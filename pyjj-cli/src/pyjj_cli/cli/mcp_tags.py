"""Marks for `pyjj mcp`: argparse2mcp's parser tags, set without importing
it, because the parser is built on every <TAB>. The two keys are
argparse2mcp's documented contract (README, "Tags in the parser")."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import argparse

HIDDEN: Final = "_argparse2mcp_hidden"
OUTPUT: Final = "_argparse2mcp_output"


def hide(parser: argparse.ArgumentParser) -> None:
    """Not a tool: an editor, a TUI, a terminal, or setup and debug output."""
    parser.set_defaults(**{HIDDEN: True})


def output(parser: argparse.ArgumentParser, kind: str) -> None:
    parser.set_defaults(**{OUTPUT: kind})
