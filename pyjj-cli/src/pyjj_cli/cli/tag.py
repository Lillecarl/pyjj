from __future__ import annotations

import argparse

from .flags import Flag, add_flags, add_list_filter_flags, add_revision_flag


def _tag_help(args: argparse.Namespace):
    import sys
    print("usage: pyjj tag {list,set,delete}", file=sys.stderr)
    return 2


def _add_remotes(p: argparse.ArgumentParser) -> None:
    p.add_argument("--remote", dest="remotes", action="append", default=None,
                   metavar="REMOTE",
                   help="Remotes to look in (repeatable, a pattern; default: all)")


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_tag = sub.add_parser("tag", help="Manage tags")
    p_tag.set_defaults(_handler="pyjj_cli.cli.tag:_tag_help")
    tag_sub = p_tag.add_subparsers(dest="tag_command")
    p_tag_list = tag_sub.add_parser("list", help="List tags")
    p_tag_list.add_argument("names", nargs="*", help="Tags to list")
    p_tag_list.add_argument("-a", "--all-remotes", "--all", dest="all_remotes",
                            action="store_true",
                            help="Show remote tags as well as local ones")
    # jj hides these two until remote tags are stable, so they carry no
    # help of their own here either.
    p_tag_list.add_argument("--remote", dest="remotes", action="append",
                            metavar="REMOTE", help=argparse.SUPPRESS)
    p_tag_list.add_argument("-t", "--tracked", action="store_true",
                            help=argparse.SUPPRESS)
    p_tag_list.add_argument("-c", "--conflicted", action="store_true",
                            help="Show conflicted tags only")
    add_list_filter_flags(p_tag_list, "tag")
    p_tag_list.add_argument("-T", "--template", default=None, metavar="TEMPLATE",
                            help="Render each tag with this Jinja template")
    p_tag_list.set_defaults(_handler="pyjj_cli.commands.tag.tag_list:tag_list")
    p_tag_set = tag_sub.add_parser("set", help="Create or update tags")
    p_tag_set.add_argument("names", nargs="+", help="Tags to set")
    add_revision_flag(p_tag_set, dest="revision", default="@", help="Revision to point at (default: @)", to_alias=True)
    p_tag_set.add_argument("--allow-move", dest="allow_move", action="store_true",
                           default=False, help="Allow moving an existing tag")
    p_tag_set.set_defaults(_handler="pyjj_cli.commands.tag.tag_set:tag_set")
    p_tag_delete = tag_sub.add_parser("delete", help="Delete existing tags")
    p_tag_delete.add_argument("names", nargs="+", help="Tags to delete")
    p_tag_delete.set_defaults(_handler="pyjj_cli.commands.tag.tag_delete:tag_delete")
    p_tag_track = tag_sub.add_parser("track", help="Start tracking given remote tags")
    p_tag_track.add_argument("names", nargs="+", help="Tags to track")
    _add_remotes(p_tag_track)
    p_tag_track.set_defaults(_handler="pyjj_cli.commands.tag.tag_track:tag_track")
    p_tag_untrack = tag_sub.add_parser("untrack", help="Stop tracking given remote tags")
    p_tag_untrack.add_argument("names", nargs="+", help="Tags to untrack")
    _add_remotes(p_tag_untrack)
    p_tag_untrack.set_defaults(_handler="pyjj_cli.commands.tag.tag_untrack:tag_untrack")
