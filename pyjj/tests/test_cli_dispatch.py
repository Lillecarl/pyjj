"""Every registered command must dispatch to a function that exists.

`pyjj-cli` names its handlers as `"module:function"` strings so that
`--help` and shell completion stay fast -- nothing heavy is imported
while the parser is built. The cost is that a typo in one of those
strings is invisible until someone runs that exact subcommand, and it
then surfaces as an AttributeError traceback rather than an error
message. Three bookmark subcommands shipped that way.
"""

import argparse
import importlib
import pkgutil

import pytest

import pyjj_cli.cli
from pyjj_cli.__main__ import build_parser, main


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pyjj")
    sub = parser.add_subparsers(dest="command")
    for module in sorted(pkgutil.iter_modules(pyjj_cli.cli.__path__)):
        registrar = importlib.import_module(f"pyjj_cli.cli.{module.name}")
        if hasattr(registrar, "add_parsers"):
            registrar.add_parsers(sub)
    return parser


def _handlers(parser, prefix=""):
    """Every (command path, handler reference) the parser can dispatch."""
    for action in parser._actions:
        if not hasattr(action, "_name_parser_map"):
            continue
        seen = set()
        for name, subparser in action._name_parser_map.items():
            if id(subparser) in seen:
                continue
            seen.add(id(subparser))
            path = f"{prefix}{name}"
            reference = subparser.get_default("_handler")
            if reference:
                yield path, reference
            yield from _handlers(subparser, f"{path} ")


HANDLERS = sorted(set(_handlers(_parser())))


def test_the_parser_registers_handlers():
    assert len(HANDLERS) > 50, HANDLERS


@pytest.mark.parametrize("path,reference", HANDLERS, ids=lambda v: v)
def test_handler_resolves(path, reference):
    module_name, _, function_name = reference.partition(":")
    module = importlib.import_module(module_name)
    assert callable(getattr(module, function_name, None)), (
        f"`pyjj {path}` points at {reference}, which does not exist"
    )


@pytest.mark.covers("arrange", "-r")
def test_arrange_parses_r_flag():
    """`arrange` is a stub that refuses everything, but `-r` is argv jj
    accepts, so it must parse rather than fail with `invalid choice`.
    Parsing is the whole of this flag's surface until arrange exists.
    """
    args = build_parser().parse_args(["arrange", "-r", "@"])
    assert args.revision_flags == ["@"]


@pytest.mark.parametrize("argv", [["describe", "--help"], ["bookmark", "set", "-h"]])
def test_subcommand_help_lists_the_global_options(capsys, argv):
    """jj's subcommand help ends in "Global Options:"; without them an
    agent read `describe --help` and concluded `--ignore-immutable` did
    not exist (#85)."""
    with pytest.raises(SystemExit):
        main(argv)
    out = capsys.readouterr().out
    assert "global options:" in out
    assert "--ignore-immutable" in out
    assert "--at-operation" in out


def test_git_push_help_spells_named_as_the_parser_wants(capsys):
    """jj and the parser both take `--named NAME=REVISION`."""
    with pytest.raises(SystemExit):
        build_parser().parse_args(["git", "push", "--help"])
    assert "--named NAME=REVISION" in capsys.readouterr().out
