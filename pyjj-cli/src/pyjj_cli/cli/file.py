from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

from .flags import Flag, add_flags, add_revision_flag

if TYPE_CHECKING:
    import argparse


def _file_help(args: argparse.Namespace):
    import sys
    print("usage: pyjj file {list,show,annotate}", file=sys.stderr)
    return 2


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_file = sub.add_parser("file", help="File operations")
    p_file.set_defaults(_handler="pyjj_cli.cli.file:_file_help")
    file_sub = p_file.add_subparsers(dest="file_command")

    p_flist = file_sub.add_parser("list", help="List files in a revision")
    add_revision_flag(p_flist, dest="revision", default="@", help="Revision to list files for (default: @)")
    add_flags(p_flist, {Flag.FILESETS, Flag.TEMPLATE})
    p_flist.set_defaults(_handler="pyjj_cli.commands.file.list:file_list")

    p_fshow = file_sub.add_parser("show", help="Print contents of files in a revision")
    add_revision_flag(p_fshow, dest="revision", default="@", help="Revision to show files from (default: @)")
    add_flags(p_fshow, {Flag.FILESETS_REQUIRED, Flag.TEMPLATE})
    p_fshow.set_defaults(_handler="pyjj_cli.commands.file.show:file_show")

    p_fannot = file_sub.add_parser("annotate", help="Show line annotation (blame)")
    add_revision_flag(p_fannot, dest="revision", default="@", help="Revision to annotate (default: @)")
    p_fannot.add_argument("path", metavar="PATH", help="File to annotate")
    add_flags(p_fannot, {Flag.TEMPLATE})
    p_fannot.set_defaults(_handler="pyjj_cli.commands.file.annotate:file_annotate")

    p_fchmod = file_sub.add_parser("chmod", help="Sets or removes the executable bit for paths in the repo")
    add_revision_flag(p_fchmod, dest="revision", default="@", help="Revision to update (default: @)")
    p_fchmod.add_argument("mode", choices=["n", "x", "normal", "executable"], help="n: non-executable, x: executable")
    p_fchmod.add_argument("paths", nargs="+", help="Paths to update")
    add_flags(p_fchmod, [Flag.TRIAL])
    p_fchmod.set_defaults(_handler="pyjj_cli.commands.file.chmod:file_chmod")

    p_ftrack = file_sub.add_parser("track", help="Start tracking specified paths in the working copy")
    p_ftrack.add_argument("paths", nargs="+", help="Paths to track")
    add_flags(p_ftrack, [Flag.INCLUDE_IGNORED])
    p_ftrack.set_defaults(_handler="pyjj_cli.commands.file.track:file_track")

    p_funtrack = file_sub.add_parser("untrack", help="Stop tracking specified paths in the working copy")
    p_funtrack.add_argument("paths", nargs="+", help="Paths to untrack")
    p_funtrack.set_defaults(_handler="pyjj_cli.commands.file.untrack:file_untrack")

    p_fsearch = file_sub.add_parser("search", help="Search for content in files")
    add_revision_flag(p_fsearch, dest="revision", default="@", help="Revision to search in (default: @)")
    p_fsearch.add_argument("-p", "--pattern", dest="pattern", required=True, help="Pattern to search for")
    p_fsearch.add_argument("--name-only", dest="name_only", action="store_true",
                           help="Print only the paths of files that contain a match")
    p_fsearch.add_argument("-n", "--line-number", dest="line_number", action="store_true",
                           help="Prefix each matched line with its 1-based line number")
    binary = p_fsearch.add_mutually_exclusive_group()
    binary.add_argument("--binary-as-text", dest="binary_as_text", action="store_true",
                        help="Treat binary files as text, matching and printing raw bytes")
    binary.add_argument("--skip-binary", dest="skip_binary", action="store_true",
                        help="Skip binary files entirely")
    add_flags(p_fsearch, {Flag.FILESETS})
    p_fsearch.set_defaults(_handler="pyjj_cli.commands.file.search:file_search")

    p_fedit = file_sub.add_parser("edit", help="Edit the contents of a file in a revision")
    mcp_tags.hide(p_fedit)
    add_revision_flag(p_fedit, dest="revision", default="@", help="Revision to edit the file in (default: @)")
    p_fedit.add_argument("path", metavar="FILE", help="File to edit")
    p_fedit.add_argument("--restore-descendants", dest="restore_descendants",
                         action="store_true",
                         help="Preserve the content (not the diff) when rebasing descendants")
    add_flags(p_fedit, [Flag.TRIAL])
    p_fedit.set_defaults(_handler="pyjj_cli.commands.file.edit:file_edit")

    p_fdelete = file_sub.add_parser("delete", help="Delete files from a revision")
    add_revision_flag(p_fdelete, dest="revision", default="@", help="Revision to delete the files in (default: @)")
    p_fdelete.add_argument("filesets", nargs="+", metavar="FILESETS",
                           help="Files or directories to delete (filesets are accepted)")
    p_fdelete.add_argument("--restore-descendants", dest="restore_descendants",
                           action="store_true",
                           help="Preserve the content (not the diff) when rebasing descendants")
    add_flags(p_fdelete, [Flag.TRIAL])
    p_fdelete.set_defaults(_handler="pyjj_cli.commands.file.delete:file_delete")
