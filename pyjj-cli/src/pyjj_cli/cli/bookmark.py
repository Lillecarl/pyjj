from __future__ import annotations

import argparse

from .flags import Flag, add_flags, add_list_filter_flags, add_revision_flag


def _bm_help(args: argparse.Namespace):
    import sys
    print("usage: pyjj bookmark {create,set,delete,forget,list,move,rename}", file=sys.stderr)
    return 2


def _add_remotes(p: argparse.ArgumentParser) -> None:
    p.add_argument("--remote", dest="remotes", action="append", default=None,
                   metavar="REMOTE",
                   help="Remotes to look in (repeatable, a pattern; default: all)")


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_bm = sub.add_parser("bookmark", aliases=["b"], help="Manage bookmarks")
    p_bm.set_defaults(_handler="pyjj_cli.cli.bookmark:_bm_help")
    bm_sub = p_bm.add_subparsers(dest="bookmark_command")

    p_bmc = bm_sub.add_parser("create", help="Create a new bookmark")
    p_bmc.add_argument("names", nargs="+", metavar="NAMES")
    add_revision_flag(p_bmc, dest="revision", default="@", help="Revision to point at (default: @)", to_alias=True)
    p_bmc.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bms = bm_sub.add_parser("set", help="Create or move a bookmark")
    p_bms.add_argument("names", nargs="+", metavar="NAMES",
                       help="Bookmarks to update")
    # jj writes this `-r`, `--revision` with `--to` as a visible alias.
    p_bms.add_argument("-r", "--revision", "--to", dest="revision",
                       default="@", metavar="REVSET",
                       help="The bookmark's target revision (default: @)")
    p_bms.add_argument("-B", "--allow-backwards", dest="allow_backwards",
                       action="store_true", default=False,
                       help=argparse.SUPPRESS)
    p_bms.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bmd = bm_sub.add_parser("delete", help="Delete a bookmark")
    p_bmd.add_argument("names", nargs="+", metavar="NAMES", help="Bookmarks to delete")
    p_bmd.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bmf = bm_sub.add_parser("forget", help="Forget a bookmark")
    p_bmf.add_argument("names", nargs="+", metavar="NAMES", help="Bookmarks to forget")
    p_bmf.add_argument("--include-remotes", dest="include_remotes",
                       action="store_true", default=False,
                       help="When forgetting a local bookmark, also forget "
                            "any corresponding remote bookmarks")
    p_bmf.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bml = bm_sub.add_parser("list", help="List bookmarks")
    p_bml.add_argument("names", nargs="*", metavar="NAMES", help="Bookmark names to list")
    p_bml.add_argument("-a", "--all-remotes", action="store_true", help=argparse.SUPPRESS)
    p_bml.add_argument("-t", "--tracked", action="store_true", help=argparse.SUPPRESS)
    p_bml.add_argument("--remote", dest="remotes", action="append",
                       metavar="REMOTE", help=argparse.SUPPRESS)
    p_bml.add_argument("-c", "--conflicted", action="store_true",
                       help="Show conflicted bookmarks only")
    add_list_filter_flags(p_bml, "bookmark")
    # jj drives this from `templates.bookmark_list`; pyjj-cli uses Jinja
    # under `pyjj.templates.bookmark_list`.
    p_bml.add_argument("-T", "--template", default=None, metavar="TEMPLATE",
                       help="Render each bookmark with this Jinja template")
    p_bml.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bmm = bm_sub.add_parser("move", help="Move bookmarks to a revision")
    p_bmm.add_argument("names", nargs="*", metavar="NAMES", help="Bookmark names to move")
    p_bmm.add_argument("-f", "--from", dest="from_", action="append",
                       default=None, metavar="REVSETS",
                       help="Move bookmarks from the given revisions")
    p_bmm.add_argument("-t", "--to", dest="to", default="@", metavar="REVSET",
                       help="Target revision (default: @)")
    p_bmm.add_argument("-B", "--allow-backwards", dest="allow_backwards",
                       action="store_true", default=False,
                       help=argparse.SUPPRESS)
    p_bmm.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bmr = bm_sub.add_parser("rename", help="Rename a bookmark")
    p_bmr.add_argument("old", metavar="OLD", help="Old bookmark name")
    p_bmr.add_argument("new", metavar="NEW", help="New bookmark name")
    p_bmr.add_argument("--overwrite-existing", dest="overwrite_existing",
                       action="store_true", default=False,
                       help="Allow renaming even if the new bookmark name "
                            "already exists")
    p_bmr.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark:bookmark")

    p_bmt = bm_sub.add_parser("track", help="Start tracking given remote bookmarks")
    p_bmt.add_argument("names", nargs="+", help="Bookmarks to track")
    _add_remotes(p_bmt)
    p_bmt.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark_track:bookmark_track")

    p_bmut = bm_sub.add_parser("untrack", help="Stop tracking given remote bookmarks")
    p_bmut.add_argument("names", nargs="+", help="Bookmarks to untrack")
    _add_remotes(p_bmut)
    p_bmut.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark_untrack:bookmark_untrack")

    p_bma = bm_sub.add_parser("advance", help="Advance the closest bookmarks to a target revision")
    p_bma.add_argument("names", nargs="*", metavar="NAMES",
                       help="Bookmarks to advance")
    p_bma.add_argument("-t", "--to", dest="to", default=None, metavar="REVSET",
                       help="Revision to advance the bookmarks to "
                            "(default: revsets.bookmark-advance-to)")
    p_bma.set_defaults(_handler="pyjj_cli.commands.bookmark.bookmark_advance:bookmark_advance")
