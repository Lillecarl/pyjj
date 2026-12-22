from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

from ..flags import Flag, add_flags, add_no_graph_flag, add_template_flag

if TYPE_CHECKING:
    import argparse


# Every op subcommand that prints an operation's diff takes the whole
# diff format set, and `-p` asks for the default long format when no
# other flag names one.
_DIFF_FLAGS = [Flag.PATCH, Flag.SUMMARY, Flag.STAT, Flag.NAME_ONLY,
               Flag.TYPES, Flag.GIT, Flag.WHITESPACE_LONG, Flag.CONTEXT,
               Flag.DIFF_TOOL]


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    # `op` — short form
    p_op = sub.add_parser("op", help="Operation log commands")
    p_op.set_defaults(_handler="pyjj_cli.cli.operation:_op_help")
    op_sub = p_op.add_subparsers(dest="op_command")
    p_opr = op_sub.add_parser("restore", help="Restore to the state of an operation")
    p_opr.add_argument("operation_pos", metavar="OPERATION", help="The operation to restore to")
    p_opr.add_argument("--what", dest="what", action="append", metavar="WHAT",
                       help="What portions of the local state to restore "
                            "(repo, remote-tracking; can be repeated)")
    p_opr.set_defaults(_handler="pyjj_cli.commands.operation.op_restore:op_restore")
    p_op_log2 = op_sub.add_parser("log", help="Show the operation log")
    p_op_log2.add_argument("-n", "--limit", type=int, default=None,
                       metavar="LIMIT",
                       help="Limit number of operations to show")
    p_op_log2.add_argument("--reversed", action="store_true",
                       help="Show operations in the opposite order "
                            "(older operations first)")
    add_no_graph_flag(p_op_log2)
    add_template_flag(p_op_log2)
    p_op_log2.add_argument("-d", "--op-diff", action="store_true",
                       help="Show changes to the repository at each operation")
    p_op_log2.add_argument("--show-changes-in", default=None, metavar="REVSETS",
                       help="Show only changed revisions matching this revset")
    p_op_log2.add_argument("--dot", action="store_true",
                       help="Print the graph as Graphviz DOT instead of rows")
    p_op_log2.add_argument("--dot-fields", default=None, metavar="FIELDS",
                       help="Which fields --dot writes as node attributes: "
                            "a comma-separated list, or +name/-name to "
                            "adjust the default set")
    add_flags(p_op_log2, _DIFF_FLAGS)
    p_op_log2.set_defaults(_handler="pyjj_cli.commands.operation.op_log:op_log")
    p_op_show2 = op_sub.add_parser("show", help="Show changes to the repository in an operation")
    p_op_show2.add_argument("operation", nargs="?", help="Operation to show")
    p_op_show2.add_argument("--no-op-diff", action="store_true",
                       help="Do not show operation diff")
    p_op_show2.add_argument("--show-changes-in", default=None,
                       metavar="REVSETS",
                       help="Show only changed revisions matching this revset")
    add_no_graph_flag(p_op_show2)
    add_template_flag(p_op_show2)
    add_flags(p_op_show2, _DIFF_FLAGS)
    p_op_show2.set_defaults(_handler="pyjj_cli.commands.operation.op_show:op_show")
    p_op_abandon2 = op_sub.add_parser("abandon", help="Abandon operation history")
    p_op_abandon2.add_argument("operations", nargs="+", help="Operations to abandon")
    p_op_abandon2.set_defaults(_handler="pyjj_cli.commands.operation.op_abandon:op_abandon")
    p_op_diff2 = op_sub.add_parser("diff", help="Compare changes to the repository between two operations")
    p_op_diff2.add_argument("--operation", "--op", dest="operation", default=None,
                          metavar="OPERATION",
                          help="Show repository changes in this operation, compared to its parent")
    p_op_diff2.add_argument("-f", "--from", dest="from_", default=None, metavar="OPERATION",
                          help="Show repository changes from this operation")
    p_op_diff2.add_argument("-t", "--to", dest="to", default=None, metavar="OPERATION",
                          help="Show repository changes to this operation")
    p_op_diff2.add_argument("-G", "--no-graph", action="store_true",
                          help="Don't show the graph, show a flat list of modified changes")
    p_op_diff2.add_argument("--show-changes-in", default=None, metavar="REVSETS",
                          help="Show only changed revisions matching this revset")
    add_flags(p_op_diff2, _DIFF_FLAGS)
    p_op_diff2.set_defaults(_handler="pyjj_cli.commands.operation.op_diff:op_diff")
    p_op_integrate2 = op_sub.add_parser("integrate", help="Make an operation part of the operation log")
    p_op_integrate2.add_argument("operation", help="Operation to integrate")
    p_op_integrate2.set_defaults(_handler="pyjj_cli.commands.operation.op_integrate:op_integrate")
    p_op_revert2 = op_sub.add_parser("revert", help="Create a new operation that reverts an earlier operation")
    p_op_revert2.add_argument("operation", nargs="?", default="@",
                              help="Operation to revert (default: @)")
    p_op_revert2.add_argument("--what", dest="what", action="append", metavar="WHAT",
                              help="What portions of the local state to restore "
                                   "(repo, remote-tracking; can be repeated)")
    p_op_revert2.set_defaults(_handler="pyjj_cli.commands.operation.op_revert:op_revert")

    # `operation` — long form (duplicate of `op` for compatibility)
    p_oplog = sub.add_parser("operation", help="Commands for working with the operation log")
    p_oplog.set_defaults(_handler="pyjj_cli.cli.operation:_op_help")
    # the same commands as `op`, twice in a tool list
    mcp_tags.hide(p_oplog)
    oplog_sub = p_oplog.add_subparsers(dest="oplog_command")
    p_oplog_log = oplog_sub.add_parser("log", help="Show the operation log")
    p_oplog_log.add_argument("-n", "--limit", type=int, default=None,
                       metavar="LIMIT",
                       help="Limit number of operations to show")
    p_oplog_log.add_argument("--reversed", action="store_true",
                       help="Show operations in the opposite order "
                            "(older operations first)")
    add_no_graph_flag(p_oplog_log)
    add_template_flag(p_oplog_log)
    p_oplog_log.add_argument("-d", "--op-diff", action="store_true",
                       help="Show changes to the repository at each operation")
    p_oplog_log.add_argument("--show-changes-in", default=None, metavar="REVSETS",
                       help="Show only changed revisions matching this revset")
    p_oplog_log.add_argument("--dot", action="store_true",
                       help="Print the graph as Graphviz DOT instead of rows")
    p_oplog_log.add_argument("--dot-fields", default=None, metavar="FIELDS",
                       help="Which fields --dot writes as node attributes: "
                            "a comma-separated list, or +name/-name to "
                            "adjust the default set")
    add_flags(p_oplog_log, _DIFF_FLAGS)
    p_oplog_log.set_defaults(_handler="pyjj_cli.commands.operation.op_log:op_log")
    p_oplog_show = oplog_sub.add_parser("show", help="Show changes to the repository in an operation")
    p_oplog_show.add_argument("operation", nargs="?", help="Operation to show")
    p_oplog_show.add_argument("--no-op-diff", action="store_true",
                       help="Do not show operation diff")
    p_oplog_show.add_argument("--show-changes-in", default=None,
                       metavar="REVSETS",
                       help="Show only changed revisions matching this revset")
    add_no_graph_flag(p_oplog_show)
    add_template_flag(p_oplog_show)
    add_flags(p_oplog_show, _DIFF_FLAGS)
    p_oplog_show.set_defaults(_handler="pyjj_cli.commands.operation.op_show:op_show")
    p_oplog_abandon = oplog_sub.add_parser("abandon", help="Abandon operation history")
    p_oplog_abandon.add_argument("operations", nargs="+", help="Operations to abandon")
    p_oplog_abandon.set_defaults(_handler="pyjj_cli.commands.operation.op_abandon:op_abandon")
    p_oplog_diff = oplog_sub.add_parser("diff", help="Compare changes to the repository between two operations")
    p_oplog_diff.add_argument("--operation", "--op", dest="operation", default=None,
                          metavar="OPERATION",
                          help="Show repository changes in this operation, compared to its parent")
    p_oplog_diff.add_argument("-f", "--from", dest="from_", default=None, metavar="OPERATION",
                          help="Show repository changes from this operation")
    p_oplog_diff.add_argument("-t", "--to", dest="to", default=None, metavar="OPERATION",
                          help="Show repository changes to this operation")
    p_oplog_diff.add_argument("-G", "--no-graph", action="store_true",
                          help="Don't show the graph, show a flat list of modified changes")
    p_oplog_diff.add_argument("--show-changes-in", default=None, metavar="REVSETS",
                          help="Show only changed revisions matching this revset")
    add_flags(p_oplog_diff, _DIFF_FLAGS)
    p_oplog_diff.set_defaults(_handler="pyjj_cli.commands.operation.op_diff:op_diff")
    p_oplog_restore2 = oplog_sub.add_parser("restore", help="Restore to the state of an operation")
    p_oplog_restore2.add_argument("operation", help="Operation to restore to")
    p_oplog_restore2.add_argument("--what", dest="what", action="append", metavar="WHAT",
                                  help="What portions of the local state to restore "
                                       "(repo, remote-tracking; can be repeated)")
    p_oplog_restore2.set_defaults(_handler="pyjj_cli.commands.operation.op_restore:op_restore")
    p_oplog_integrate = oplog_sub.add_parser("integrate", help="Make an operation part of the operation log")
    p_oplog_integrate.add_argument("operation", help="Operation to integrate")
    p_oplog_integrate.set_defaults(_handler="pyjj_cli.commands.operation.op_integrate:op_integrate")
    p_oplog_revert = oplog_sub.add_parser("revert", help="Create a new operation that reverts an earlier operation")
    p_oplog_revert.add_argument("operation", nargs="?", default="@",
                                help="Operation to revert (default: @)")
    p_oplog_revert.add_argument("--what", dest="what", action="append", metavar="WHAT",
                                help="What portions of the local state to restore "
                                     "(repo, remote-tracking; can be repeated)")
    p_oplog_revert.set_defaults(_handler="pyjj_cli.commands.operation.op_revert:op_revert")
