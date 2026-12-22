from __future__ import annotations

import argparse
import os
from typing import TYPE_CHECKING, Final

from pyjj_cli.cli import mcp_tags

if TYPE_CHECKING:
    from pyjj_cli.cli.command_line import CommandLine

NAME: Final = "workflow"


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser(
        NAME, aliases=["wf"],
        help="Run a workflow from a pyjj extension (pyjj-only)",
        description="Run a workflow: a `pyjj.Workflow` subclass in a file "
                    "the `pyjj.extensions` config key lists. With no name, "
                    "list them.")
    mcp_tags.hide(p)
    p.set_defaults(_handler="pyjj_cli.commands.workflow:workflow",
                   _workflow=None)


def declare(line: CommandLine) -> bool:
    """Give the `workflow` command `line` enters a subcommand for each of
    the user's workflows. False when their files cannot be loaded, which
    the command reports when it runs."""
    p = line.parsers[1]
    nested = p.add_subparsers(dest="workflow_name", metavar="WORKFLOW")
    try:
        found = _discover(line)
    except Exception as e:  # noqa: BLE001 -- reported when the command runs
        p.set_defaults(_workflow_error=getattr(e, "message", str(e)))
        return False
    for name, cls in found.items():
        wp = nested.add_parser(name, help=cls.help, description=cls.help)
        cls().add_arguments(wp)
        wp.set_defaults(_workflow=name)
    return True


def _discover(line: CommandLine):
    import pyjj

    def layers(settings: pyjj.raw.UserSettings,
               _workspace: pyjj.raw.Workspace | None) -> pyjj.raw.UserSettings:
        return settings.with_command_args(line.config_args)

    settings = pyjj.lifecycle.settings_or_user(
        line.repository or pyjj.lifecycle.workspace_dir(os.getcwd()), layers)
    pyjj.extensions.load(settings)
    return pyjj.extensions.workflows()
