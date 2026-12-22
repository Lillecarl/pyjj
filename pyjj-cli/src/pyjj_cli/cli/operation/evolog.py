from __future__ import annotations

from typing import TYPE_CHECKING

from ..flags import Flag, add_flags

if TYPE_CHECKING:
    import argparse


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("evolog", aliases=["evolution-log", "obslog"],
                       help="Show how a change has evolved over time")
    add_flags(p, [Flag.REVISIONS, Flag.LIMIT, Flag.NO_GRAPH, Flag.PATCH,
                  Flag.SUMMARY, Flag.STAT, Flag.NAME_ONLY, Flag.TYPES,
                  Flag.GIT, Flag.WHITESPACE_LONG, Flag.CONTEXT,
                  Flag.DIFF_TOOL])
    p.add_argument("--reversed", action="store_true",
                   help="Show oldest versions first")
    p.add_argument("--dot", action="store_true",
                   help="Print the graph as Graphviz DOT instead of rows")
    p.add_argument("--dot-fields", default=None, metavar="FIELDS",
                   help="Which fields --dot writes as node attributes: "
                        "a comma-separated list, or +name/-name to adjust "
                        "the default set")
    # jj drives `evolog` from `templates.evolog`; pyjj-cli uses Jinja
    # for the same job, under `pyjj.templates.evolog`.
    p.add_argument("-T", "--template", default=None, metavar="TEMPLATE",
                   help="Render each entry with this Jinja template")
    p.set_defaults(_handler="pyjj_cli.commands.operation.evolog:evolog")
