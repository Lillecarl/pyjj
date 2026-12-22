from __future__ import annotations

import argparse

from .run import SANDBOX_HELP


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_bisect = sub.add_parser("bisect", help="Find a bad revision by bisection")
    bisect_sub = p_bisect.add_subparsers(dest="bisect_command")

    p_run = bisect_sub.add_parser(
        "run", help="Run a given command to find the first bad revision"
    )
    p_run.add_argument("-r", "--range", dest="range", action="append", metavar="REVSETS",
                       required=True,
                       help="Range of revisions to bisect (can be repeated)")
    p_run.add_argument("--find-good", dest="find_good", action="store_true",
                       help="Find the first good revision instead")
    p_run.add_argument("--trust-endpoints", dest="trust_endpoints", action="store_true",
                       help="Skip the pre-bisection checks")
    p_run.add_argument("--isolated", action="store_true",
                       help="Test each revision in a scratch checkout under .jj/run, as "
                            "`pyjj run` does: the working copy and the operation log stay "
                            "as they are. The checkout is not a workspace, so a command "
                            "that runs jj itself does not work there (pyjj-only)")
    p_run.add_argument("--sandbox", action="store_true",
                       help=f"{SANDBOX_HELP}. Implies --isolated")
    # `dest` must not be "command": the top-level subparser already owns
    # that name, and reusing it overwrites the dispatch key.
    p_run.add_argument("cmd", nargs="?", metavar="COMMAND",
                       help="Command to run to determine the status of a revision")
    p_run.add_argument("cmd_args", nargs="*", metavar="ARGS",
                       help="Arguments to pass to the command")
    p_run.set_defaults(_handler="pyjj_cli.commands.bisect.run:bisect_run")
