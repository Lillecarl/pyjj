from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

from .flags import (
    Flag,
    add_flags,
    add_into_flag,
    add_message_flag,
    add_revision_flag,
    add_stdin_flag,
)

if TYPE_CHECKING:
    import argparse


def _hunk_help(args: argparse.Namespace):
    import sys
    print("usage: pyjj hunk {list,split,commit,squash,schema}", file=sys.stderr)
    return 2


def _hunk_root(args: argparse.Namespace):
    if getattr(args, "json_schema", False):
        # lazy load heavy handler
        from pyjj_cli.commands.hunk.schema import hunk_schema

        return hunk_schema(args)
    return _hunk_help(args)


def _add_spec(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("spec", nargs="?", metavar="SPEC",
                        help="Selection spec, JSON or YAML; '-' reads it from stdin")
    parser.add_argument("--spec-file", dest="spec_file", default=None, metavar="PATH",
                        help="Read the spec from a file instead")


def _add_message(parser: argparse.ArgumentParser) -> None:
    add_message_flag(parser, help="Description of the commit holding the selection")
    add_stdin_flag(parser)


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_hunk = sub.add_parser("hunk", help="Select changes by hunk or line number, for agents")
    add_flags(p_hunk, [Flag.JSON_SCHEMA])
    p_hunk.set_defaults(_handler="pyjj_cli.cli.hunk:_hunk_root")
    hunk_sub = p_hunk.add_subparsers(dest="hunk_command")

    p_hunk_list = hunk_sub.add_parser("list", help="List a revision's hunks")
    mcp_tags.output(p_hunk_list, "json")
    add_revision_flag(p_hunk_list, dest="revision", default="@", help="Revision to list hunks for (default: @)")
    p_hunk_list.add_argument("--format", choices=["json", "yaml", "text"], default="json",
                             help="Output format (default: json). text numbers every changed line")
    p_hunk_list.add_argument("paths", nargs="*", metavar="PATHS",
                             help="Only files at or under these paths")
    p_hunk_list.set_defaults(_handler="pyjj_cli.commands.hunk.list:hunk_list")

    p_hunk_split = hunk_sub.add_parser("split", help="Split the selection out of a revision, before the rest")
    add_revision_flag(p_hunk_split, dest="revision", default="@", help="Revision to split (default: @)")
    _add_spec(p_hunk_split)
    _add_message(p_hunk_split)
    add_flags(p_hunk_split, [Flag.TRIAL])
    p_hunk_split.set_defaults(_handler="pyjj_cli.commands.hunk.split:hunk_split")

    p_hunk_commit = hunk_sub.add_parser("commit", help="Commit the selection from the working copy")
    _add_spec(p_hunk_commit)
    _add_message(p_hunk_commit)
    add_flags(p_hunk_commit, [Flag.TRIAL])
    p_hunk_commit.set_defaults(_handler="pyjj_cli.commands.hunk.commit:hunk_commit")

    p_hunk_squash = hunk_sub.add_parser("squash", help="Move the selection into another revision")
    # jj squash's shape: `-r REV` moves into REV's parent; `--from`/`--into`
    # name both ends and exclude `-r`.
    add_revision_flag(p_hunk_squash, dest="revision", default=None,
                      help="Move changes from this revision into its parent")
    p_hunk_squash.add_argument("-f", "--from", dest="from_rev", default=None, metavar="REVSET",
                               help="Revision to take changes from (default: @)")
    add_into_flag(p_hunk_squash)
    _add_spec(p_hunk_squash)
    add_flags(p_hunk_squash, [Flag.TRIAL])
    p_hunk_squash.set_defaults(_handler="pyjj_cli.commands.hunk.squash:hunk_squash")

    p_hunk_schema = hunk_sub.add_parser("schema", help="Dump JSON schema for LLM tool-calling")
    mcp_tags.output(p_hunk_schema, "json")
    p_hunk_schema.add_argument("--format", choices=["json", "yaml"], default="json",
                               help="Output format (default: json)")
    p_hunk_schema.set_defaults(_handler="pyjj_cli.commands.hunk.schema:hunk_schema")
