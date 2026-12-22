#!/usr/bin/env python3
"""pyjj-cli — Python CLI for Jujutsu VCS, backed by the pyjj Rust bindings.

Command and argument shapes mirror the real `jj` CLI so that the parity
suite (pyjj/tests/parity) can run the same argv through both tools.

This module is deliberately thin: it only builds the argparse tree via
`pyjj_cli.cli.*` (each small, no heavy imports) and lazy-loads the
actual handler via `importlib` only after parsing, so `--help` and
`<TAB>` completion stay fast.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys


def build_parser(argv: list[str] | None = None) -> argparse.ArgumentParser:
    """`argv` is the command line, when known: `workflow` reads it to
    decide whether to load the user's extensions."""
    parser = argparse.ArgumentParser(
        prog="pyjj",
        description="Jujutsu VCS — Python CLI (pyjj bindings)",
    )
    parser.add_argument(
        "-R", "--repository", dest="repository", default=None,
        help="Path to the workspace to operate on (default: search up from "
             "the current directory)",
    )
    # Not argparse's `version` action: its text is fixed when the parser
    # is built, and naming the bindings' version imports `pyjj`, which
    # every <TAB> would then pay for.
    parser.add_argument(
        "-V", "--version", dest="show_version", action="store_true",
        help="Print version",
    )
    sub = parser.add_subparsers(dest="command")

    # Each cli.* module registers its own top-level command(s) onto `sub`.
    # Imported here (not at top-level) so `import pyjj_cli.__main__` doesn't
    # pull them until `build_parser()` is actually called — and none of them
    # import `pyjj`/`pyjj.hunk`/`pydantic` themselves.
    from pyjj_cli.cli import (
        bisect,
        bookmark,
        config,
        conflicts,
        converge,
        debug,
        describe,
        file,
        git,
        graph,
        history,
        hunk,
        mcp,
        operation,
        python_cli,
        rewrite,
        run,
        skill,
        sparse,
        stubs,
        tag,
        templates,
        util,
        workflow,
        workspace,
    )

    git.add_parsers(sub)
    history.add_parsers(sub)
    file.add_parsers(sub)
    describe.add_parsers(sub)
    bookmark.add_parsers(sub)
    rewrite.add_parsers(sub)
    hunk.add_parsers(sub)
    graph.add_parsers(sub)
    python_cli.add_parsers(sub)
    sparse.add_parsers(sub)
    skill.add_parsers(sub)
    workspace.add_parsers(sub)
    tag.add_parsers(sub)
    config.add_parsers(sub)
    operation.add_parsers(sub)
    templates.add_parsers(sub)
    bisect.add_parsers(sub)
    util.add_parsers(sub)
    run.add_parsers(sub)
    converge.add_parsers(sub)
    debug.add_parsers(sub)
    stubs.add_parsers(sub)
    mcp.add_parsers(sub)
    workflow.add_parsers(sub, argv)
    conflicts.declare(parser)

    if argv is not None and ("-h" in argv or "--help" in argv):
        _add_global_help(parser)
    return parser


# What a subcommand's `--help` lists under "global options", as jj's
# "Global Options:" does. Help only: `main()` lifts these out of argv
# before argparse sees them.
_GLOBAL_HELP = (
    ("--ignore-working-copy", "Don't snapshot the working copy, and don't update it"),
    ("--ignore-immutable", "Allow rewriting immutable commits"),
    ("--at-operation", "Operation to load the repo at (alias: --at-op)"),
    ("--color", "When to colorize output: always, never, debug, auto"),
    ("--config", "Additional configuration options (NAME=VALUE, repeatable)"),
    ("--config-file", "Additional configuration files (repeatable)"),
    ("--allow-nonff", "Allow moving a fast-forward-only bookmark backwards or sideways"),
    ("--no-pager", "Accepted for jj compatibility; pyjj has no pager"),
    ("--quiet", "Accepted for jj compatibility; ignored"),
    ("--debug", "Accepted for jj compatibility; ignored"),
)


def _add_global_help(parser: argparse.ArgumentParser) -> None:
    """Give every subcommand's help a "global options" group (#85)."""
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for sub in dict.fromkeys(action.choices.values()):
            taken = set(sub._option_string_actions)
            group = sub.add_argument_group("global options")
            for flag, text in _GLOBAL_HELP:
                if flag not in taken:
                    group.add_argument(flag, help=text, action="store_const",
                                       const=None, dest=argparse.SUPPRESS)
            _add_global_help(sub)


# jj takes its global options anywhere on the command line, before or
# after the subcommand. Three of them change only what gets printed,
# never what gets written, so pyjj accepts them and does nothing with
# them -- a script that passes `--no-pager` must not die on a usage
# dump. `--config` and `--config-file` are honoured, and handled below
# rather than here, because they change what happens: each occurrence
# appends a config layer, in argv order, above every file and env
# layer. `--at-operation`, `--ignore-working-copy` and `--color` are
# honoured too.
_IGNORED_GLOBAL_FLAGS = {"--no-pager", "--quiet", "--debug"}

#: jj's exit status when the reader of its output goes away.
_BROKEN_PIPE_EXIT_CODE = 3
_IGNORED_GLOBAL_OPTIONS: set[str] = set()

# Globals that change behaviour. argparse only accepts top-level options
# before the subcommand, so these are lifted out of `argv` wherever they
# appear and applied to the parsed namespace afterwards.
_HOISTED_GLOBAL_FLAGS = {"--ignore-working-copy": "ignore_working_copy",
                         "--ignore-immutable": "ignore_immutable",
                         "--allow-nonff": "allow_nonff"}
_HOISTED_GLOBAL_OPTIONS = {"--at-operation": "at_operation",
                           "--at-op": "at_operation",
                           "--color": "color"}

# Config layers, in the argv order the flags were given: each item is a
# `(kind, text)` pair, `kind` one of `"config"`/`"config-file"`. Kept
# as a list rather than folded into the dict above because the flags
# repeat and their relative order decides precedence.
_CONFIG_ARG_OPTIONS = {"--config": "config", "--config-file": "config-file"}

# What `--color` accepts, in jj's order.
_COLOR_CHOICES = ("always", "never", "debug", "auto")


# The global options above never reach `argparse`, so a walk of the
# parser tree cannot see them. Publish them for `cli_surface`, which
# measures pyjj-cli's argument surface against jj's and would otherwise
# report every one of them as missing.
GLOBAL_FLAGS_OUTSIDE_ARGPARSE = frozenset(
    _IGNORED_GLOBAL_FLAGS
    | _IGNORED_GLOBAL_OPTIONS
    | set(_HOISTED_GLOBAL_FLAGS)
    | set(_HOISTED_GLOBAL_OPTIONS)
    | set(_CONFIG_ARG_OPTIONS)
)


def _hoist_global_options(argv: list[str]):
    """Pull the behaviour-changing globals out of `argv`.

    Returns the remaining argv, a dict of what was found, and the
    `--config`/`--config-file` layers in argv order. jj takes these
    anywhere on the command line; argparse would only see them in
    front of the subcommand.
    """
    kept: list[str] = []
    found: dict[str, str | bool] = {}
    config_args: list[tuple[str, str]] = []
    pending: str | None = None
    pending_config: str | None = None
    for arg in argv:
        if pending is not None:
            found[pending] = arg
            pending = None
            continue
        if pending_config is not None:
            if arg == "-" or not arg.startswith("-"):
                config_args.append((_CONFIG_ARG_OPTIONS[pending_config], arg))
                pending_config = None
            else:
                # clap reads this as a new flag, not the value, so the
                # value is missing -- and the flag must not be eaten:
                # `--config --ignore-immutable` skips the guard in jj.
                raise SystemExit(
                    f"Error: a value is required for '{pending_config}'"
                )
            continue
        if arg in _HOISTED_GLOBAL_FLAGS:
            found[_HOISTED_GLOBAL_FLAGS[arg]] = True
            continue
        if arg in _HOISTED_GLOBAL_OPTIONS:
            pending = _HOISTED_GLOBAL_OPTIONS[arg]
            continue
        if arg in _CONFIG_ARG_OPTIONS:
            pending_config = arg
            continue
        name, sep, value = arg.partition("=")
        if sep and name in _HOISTED_GLOBAL_OPTIONS:
            found[_HOISTED_GLOBAL_OPTIONS[name]] = value
            continue
        if sep and name in _CONFIG_ARG_OPTIONS:
            config_args.append((_CONFIG_ARG_OPTIONS[name], value))
            continue
        kept.append(arg)
    if pending is not None:
        # jj's clap says "a value is required"; dropping it silently
        # would run the command against the wrong operation.
        raise SystemExit(
            f"Error: a value is required for '--{pending.replace('_', '-')}'"
        )
    if pending_config is not None:
        raise SystemExit(
            f"Error: a value is required for '{pending_config}'"
        )
    return kept, found, config_args


def _drop_ignored_global_flags(argv: list[str]):
    """Strip display-only global options from anywhere in `argv`."""
    kept = []
    skip = False
    for i, arg in enumerate(argv):
        if skip:
            skip = False
            continue
        if arg in _IGNORED_GLOBAL_FLAGS:
            continue
        if arg in _IGNORED_GLOBAL_OPTIONS:
            # Its value follows, unless it was given as `--color=always`.
            skip = i + 1 < len(argv)
            continue
        if any(arg.startswith(f"{name}=") for name in _IGNORED_GLOBAL_OPTIONS):
            continue
        kept.append(arg)
    return kept


def _load_handler(dotted: str):
    mod_name, func_name = dotted.rsplit(":", 1)
    mod = importlib.import_module(mod_name)
    return getattr(mod, func_name)


# What a shell must not be offered. `-h` and `--help` are argparse's
# own, and they are noise beside the candidates a reader is after.
_NOT_OFFERED = ("-h", "--help")


def _complete(parser: argparse.ArgumentParser) -> None:
    """Answer a shell completion, when this start is one, and exit.

    **argcomplete is imported here and not at the top of the module.**
    It is dozens of modules, and a run that is not a completion needs
    none of them. The variable is set by the generated script and by
    nothing else, so the import happens on a Tab press and never on a
    real command.
    """
    if not os.environ.get("_ARGCOMPLETE"):
        return
    import argcomplete

    from pyjj_cli.cli import completers

    # The completers are attached here rather than where each argument
    # is declared: only a completion needs them, and the metavar the
    # parser already carries says what each one takes.
    completers.attach(parser)
    argcomplete.autocomplete(parser, exclude=_NOT_OFFERED)


def main(argv: list[str] | None = None) -> int:
    from pyjj_cli.cli.workflow import argv_for_parser

    parser = build_parser(argv_for_parser(argv))
    # Completion runs the CLI itself on every <TAB>; keep everything heavy
    # out of that path — handlers are not imported yet.
    _complete(parser)
    raw = sys.argv[1:] if argv is None else argv
    # Kept before the globals are stripped: this is the command line the
    # operation log records, and it should read as what was typed.
    invocation = list(raw)
    raw, globals_, config_args = _hoist_global_options(
        _drop_ignored_global_flags(raw)
    )
    args = parser.parse_args(raw)
    args.at_operation = globals_.get("at_operation")
    # Loading the repo at a past operation implies not touching the
    # working copy, the same way jj documents it.
    args.ignore_working_copy = bool(
        globals_.get("ignore_working_copy") or args.at_operation
    )
    # Imported here, not at module scope: it pulls in `pyjj`, and this
    # line sits after `autocomplete()`, which exits during completion.
    from pyjj_cli.commands import common
    common.set_ignore_working_copy(args.ignore_working_copy)
    common.set_ignore_immutable(bool(globals_.get("ignore_immutable")))
    common.set_allow_nonff(bool(globals_.get("allow_nonff")))
    common.set_config_args(config_args)
    common.set_operation_args(invocation)
    colour = globals_.get("color")
    if colour is not None and colour not in _COLOR_CHOICES:
        # jj's clap rejects anything else, and naming the accepted
        # values is what it prints.
        print(f"Error: invalid value '{colour}' for '--color <WHEN>'\n"
              f"  [possible values: {', '.join(_COLOR_CHOICES)}]",
              file=sys.stderr)
        return 2
    common.set_color_choice(colour)
    if args.show_version:
        from pyjj_cli.commands.crypto.version import version
        return version(args)
    if args.command is None:
        parser.print_help()
        return 1

    # Leaf parser set `_handler` (dotted "module:func"). Fall back to help
    # if a subcommand was omitted (e.g. `pyjj git` with no subcommand).
    handler_ref = getattr(args, "_handler", None)
    if handler_ref is None:
        parser.print_help()
        return 2

    handler = _load_handler(handler_ref)
    try:
        return handler(args)
    except common.ConfigArgsError:
        return 1
    except BrokenPipeError:
        # jj's `BROKEN_PIPE_EXIT_CODE`: the reader left (`| head`), which
        # is a reason to stop, not an error. Point stdout at /dev/null so
        # the interpreter's own flush at exit cannot raise again.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return _BROKEN_PIPE_EXIT_CODE


if __name__ == "__main__":
    sys.exit(main())
