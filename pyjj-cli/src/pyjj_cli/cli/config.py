from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

from .flags import add_config_file_flag, add_config_scope_flags

if TYPE_CHECKING:
    import argparse


def _config_help(args: argparse.Namespace):
    import sys
    print("usage: pyjj config {get,list,set,unset}", file=sys.stderr)
    return 2


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_config = sub.add_parser("config", help="Manage config options")
    p_config.set_defaults(_handler="pyjj_cli.cli.config:_config_help")
    config_sub = p_config.add_subparsers(dest="config_command")
    p_cfg_get = config_sub.add_parser("get", help="Get the value of a given config option")
    p_cfg_get.add_argument("name", help="Config option name")
    p_cfg_get.set_defaults(_handler="pyjj_cli.commands.config.config_get:config_get")
    p_cfg_list = config_sub.add_parser("list", help="List variables set in config files")
    p_cfg_list.add_argument("name", nargs="?", help="Optional config name prefix")
    add_config_scope_flags(p_cfg_list)
    p_cfg_list.add_argument("--include-defaults", dest="include_defaults",
                            action="store_true", default=False,
                            help="Whether to explicitly include built-in "
                                 "default values in the list")
    p_cfg_list.add_argument("--include-overridden", dest="include_overridden",
                            action="store_true", default=False,
                            help="Allow printing overridden values")
    p_cfg_list.add_argument("-T", "--template", dest="template", default=None,
                            metavar="TEMPLATE",
                            help="Render each variable using the given template")
    p_cfg_list.set_defaults(_handler="pyjj_cli.commands.config.config_list:config_list")
    p_cfg_set = config_sub.add_parser("set", help="Update config file to set the given option")
    add_config_scope_flags(p_cfg_set)
    add_config_file_flag(p_cfg_set)
    p_cfg_set.add_argument("name", help="Config option name")
    p_cfg_set.add_argument("value", help="Config value")
    p_cfg_set.set_defaults(_handler="pyjj_cli.commands.config.config_set:config_set")
    p_cfg_unset = config_sub.add_parser("unset", help="Update config file to unset the given option")
    add_config_scope_flags(p_cfg_unset)
    add_config_file_flag(p_cfg_unset)
    p_cfg_unset.add_argument("name", help="Config option name")
    p_cfg_unset.set_defaults(_handler="pyjj_cli.commands.config.config_unset:config_unset")
    p_cfg_edit = config_sub.add_parser("edit", help="Start an editor on a jj config file")
    mcp_tags.hide(p_cfg_edit)
    add_config_scope_flags(p_cfg_edit)
    add_config_file_flag(p_cfg_edit)
    p_cfg_edit.set_defaults(_handler="pyjj_cli.commands.config.config_edit:config_edit")
    p_cfg_gc = config_sub.add_parser("gc", help="Find and optionally delete repo-level config")
    p_cfg_gc.set_defaults(_handler="pyjj_cli.commands.config.config_gc:config_gc")
    p_cfg_path = config_sub.add_parser("path", help="Print the paths to the config files")
    add_config_scope_flags(p_cfg_path)
    p_cfg_path.set_defaults(_handler="pyjj_cli.commands.config.config_path:config_path_command")


