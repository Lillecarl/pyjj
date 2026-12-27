from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from pyjj.workspace_clean import parse_duration

from .flags import Flag, add_flags

if TYPE_CHECKING:
    from datetime import timedelta


def _parse_duration(text: str) -> timedelta:
    try:
        return parse_duration(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_ws = sub.add_parser("workspace", help="Commands for working with workspaces")
    ws_sub = p_ws.add_subparsers(dest="workspace_command")
    p_ws_add = ws_sub.add_parser("add", help="Add a workspace")
    p_ws_add.add_argument("destination", help="Where to create the new workspace")
    p_ws_add.add_argument("--name", dest="name", default=None, help="A name for the workspace")
    add_flags(p_ws_add, [Flag.REVISION_APPEND, Flag.MESSAGE_APPEND])
    p_ws_add.add_argument("--colocate", dest="colocate",
                          action="store_true",
                          help="Create a corresponding Git worktree "
                               "for this workspace (default: "
                               "`pyjj.colocate-workspaces`, else when the "
                               "current workspace is colocated)")
    p_ws_add.add_argument("--no-colocate", dest="no_colocate",
                          action="store_true",
                          help="Do not create a Git worktree for this "
                               "workspace")
    p_ws_add.add_argument("--sparse-patterns", dest="sparse_patterns",
                          choices=("copy", "full", "empty"), default="copy",
                          help="What the new workspace's sparse patterns "
                               "start as (default: copy)")
    p_ws_add.add_argument("--no-wscopy", dest="no_wscopy", action="store_true",
                          help="Do not copy the paths `.wscopy` names into the "
                               "new workspace (pyjj-only)")
    p_ws_add.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_add:workspace_add")
    p_ws_forget = ws_sub.add_parser("forget", help="Stop tracking a workspace")
    p_ws_forget.add_argument("names", nargs="*", metavar="WORKSPACES",
                             help="Workspaces to forget (default: the current one)")
    p_ws_forget.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_forget:workspace_forget")
    p_ws_list = ws_sub.add_parser("list", help="List workspaces")
    add_flags(p_ws_list, [Flag.TEMPLATE])
    p_ws_list.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_list:workspace_list")
    p_ws_rename = ws_sub.add_parser("rename", help="Renames the current workspace")
    p_ws_rename.add_argument("new_name", metavar="NEW_WORKSPACE_NAME", help="New workspace name")
    p_ws_rename.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_rename:workspace_rename")
    p_ws_root = ws_sub.add_parser("root", help="Show the workspace root directory")
    p_ws_root.add_argument("--name", default=None, metavar="NAME",
                           help="Name of the workspace (defaults to current)")
    p_ws_root.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_root:workspace_root")
    p_ws_update = ws_sub.add_parser("update-stale", help="Update a workspace that has become stale")
    p_ws_update.set_defaults(_handler="pyjj_cli.commands.workspace.workspace_update_stale:workspace_update_stale")
    p_ws_remove = ws_sub.add_parser("remove", help="Remove a workspace and its files from disk")
    p_ws_remove.add_argument("names", nargs="+", metavar="WORKSPACES",
                             help="Workspaces to remove")
    p_ws_remove.set_defaults(_handler="pyjj_cli.commands.workspace.remove:workspace_remove")
    p_ws_clean = ws_sub.add_parser(
        "clean",
        help="Remove every workspace whose work is all in trunk()",
        description="Remove and forget every workspace whose work is in "
                    "trunk(): its working-copy commit has no ancestors "
                    "outside trunk() (ignoring an empty undescribed "
                    "working-copy commit), or trunk() already holds all its "
                    "changes as other commits, as after a squash-merge. "
                    "Workspaces whose directory is gone are forgotten. A "
                    "workspace with files changed on disk is always kept, "
                    "stale or not, and so is one holding files jj does not "
                    "have (ignored, too large, not auto-tracked) unless "
                    "--untracked is given. Nothing is written until --force; "
                    "without it the command only lists, like git clean. A workspace "
                    "that a process is using (working directory, executable "
                    "or open file, read from /proc and checked again just "
                    "before deleting) is never removed; without /proc nothing "
                    "is. The current workspace and the one holding the "
                    "repository are never removed. pyjj's own; jj has no such "
                    "command.")
    p_ws_clean.add_argument("-f", "--force", dest="force", action="store_true",
                            help="Remove the workspaces instead of listing them")
    p_ws_clean.add_argument(
        "--grace", dest="grace", metavar="DURATION", type=_parse_duration,
        default=None,
        help="Keep workspaces whose working-copy commit, or a parent of it, "
             "changed more recently than DURATION (default: "
             "`pyjj.workspace-clean.grace`, else 7d; never longer than "
             "--older-than; 0s turns it off). Covers an agent that is idle: "
             "no process shows which workspace it works in")
    p_ws_clean.add_argument(
        "--untracked", dest="untracked", action="store_true",
        help="Also remove workspaces holding files jj does not have. Caches, "
             "links into the Nix store, files identical in the workspace "
             "holding the repository and files that the "
             "`pyjj.workspace-clean.rebuildable` patterns match never keep a "
             "workspace")
    p_ws_clean.add_argument("--format", choices=["text", "json"], default="text",
                            help="json prints every workspace with its action "
                                 "and reason as one object on stdout")
    p_ws_clean.add_argument(
        "--older-than", dest="older_than", metavar="DURATION",
        type=_parse_duration, default=None,
        help="Also remove workspaces whose working-copy commit and its "
             "parents were last rewritten longer ago than DURATION (30d, 2w, 1d12h), merged "
             "or not. Only the directory goes: the commits stay, and an "
             "archive/<name> bookmark names work that trunk() lacks")
    p_ws_clean.set_defaults(_handler="pyjj_cli.commands.workspace.clean:workspace_clean")
