from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj_cli.cli import mcp_tags

if TYPE_CHECKING:
    import argparse
def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_skill = sub.add_parser(
        "skill", help="Work with the bundled agent skill")
    p_skill.set_defaults(_handler="pyjj_cli.commands.skill:skill_path",
                         name="pyjj")
    mcp_tags.hide(p_skill)
    skill_sub = p_skill.add_subparsers(dest="skill_command")

    p_path = skill_sub.add_parser(
        "path", help="Print the installed SKILL.md path")
    p_path.add_argument("name", nargs="?", default="pyjj",
                        help="Skill to locate (default: pyjj)")
    p_path.set_defaults(_handler="pyjj_cli.commands.skill:skill_path")
