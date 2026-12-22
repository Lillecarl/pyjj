"""Read both CLIs' argument surfaces and compare them.

`jj util markdown-help` prints the whole clap tree -- every subcommand,
every flag, every alias -- in one pass. That is the authoritative list,
straight from the binary, so it never drifts from the jj being tested.
pyjj-cli's surface comes from its own `argparse` tree.

The markdown is parsed with `markdown-it-py`, so the structure
(headings, list items, inline code) comes from a real CommonMark parser
rather than from line matching. Only the parts that are jj's own
convention are interpreted here: a level-2 heading whose text is a code
span names a subcommand, and a list item under "Options" starts with one
code span per flag spelling.

The comparison is coverage measurement, not parity: it says which argv
`jj` accepts and pyjj-cli does not, which is a different question from
whether the two behave the same on the argv both accept. The parity
suite answers the second question, and can only ask it about argv
pyjj-cli parses at all.

Hidden commands are absent by construction: clap leaves them out of
`markdown-help`, the same way it leaves them out of `--help`. So `debug`
shows up as pyjj-only here, and that is not a divergence.

One known under-report: `markdown-help` hides some of an option's
aliases, so `jj rebase -d` (for `--destination`) and `jj rebase
--revisions` (for `--revision`) do not appear. Command aliases
(`[default alias: b]` beside `bookmark`) are likewise unread: only
`Arguments`/`Options` sections are parsed, so a heading's own bracket
never becomes an item. The list is therefore a lower bound on jj's
surface. It is still authoritative for what it does
list, which is what the baselines and the coverage checklist are
measured against.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess

from typing import TYPE_CHECKING, Final

from markdown_it import MarkdownIt

from cli_surface_excluded import (EXCLUDED_COMMANDS, EXCLUDED_FLAGS,
                                  excluded_flags)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from markdown_it.token import Token

#: The key positional arguments share in `jj_values`; no flag is named so.
ARGUMENTS: Final = "(arguments)"

#: A value name in help: ``--revision <REVSET>``.
_VALUE_NAME = re.compile(r"<([^>]+)>")

# jj writes the help text after an em dash, and the alias list before it.
_EM_DASH = "—"


# jj lists an option's other spellings in a trailing bracket, and writes
# it two ways: `[alias: `destination`]` beside an option, and
# `[aliases: -r]` after the description of a positional. Both are jj's
# own convention, not markdown, which is why they are read from the text
# the parser hands back rather than by re-parsing the document.
# `alias(?:es)?`, not `aliases?`: the latter binds the `?` to the final
# `s` alone, so it matches "aliase" and never "alias".
_ALIAS_BRACKET = re.compile(r"\[alias(?:es)?:\s*([^\]]+)\]")


# The level-6 headings whose list items declare arguments. jj writes a
# third one, "Subcommands:", and puts the description above all three.
_ARGUMENT_SECTIONS = ("Arguments", "Options")


def _spelling(word: str) -> str | None:
    """One alias token as the flag jj would accept for it.

    jj writes short aliases with their dash (`-r`) and long ones without
    (`destination`), and wraps them in backticks in some sections but
    not others.
    """
    word = word.strip().strip("`,")
    if not word:
        return None
    if word.startswith("-"):
        return word
    return f"--{word}"


def _flags_from_item(token) -> set[str]:
    """Every flag spelling a single list item declares.

    An Options item reads `` `-r`, `--revision <REVSET>` [alias:
    `revisions`] — help ``: the code spans up to the em dash are the
    flags, and the bracket adds more spellings.

    An Arguments item reads ``` `<REVSETS>` — The revision(s)... [aliases:
    -r] ```. The positional itself is not a flag, but the bracket still
    is: `jj describe -r` and `jj metaedit -r` exist only this way, which
    is why the Arguments sections have to be read too.

    Some options are spelled as one token, `--branch/-b`, so a single
    code span can carry more than one flag.
    """
    flags: set[str] = set()
    for child in token.children or []:
        if child.type == "text" and _EM_DASH in child.content:
            break
        if child.type != "code_inline":
            continue
        for word in child.content.replace("/", " ").split():
            if word.startswith("-"):
                flags.add(word)
    for bracket in _ALIAS_BRACKET.findall(token.content):
        for word in bracket.split(","):
            spelling = _spelling(word)
            if spelling:
                flags.add(spelling)
    return flags


def jj_surface(jj_bin: str | None = None) -> dict[str, set[str]]:
    """{subcommand path: {every flag spelling it accepts}}.

    The root command is the empty string. Aliases count as spellings,
    because jj accepts them and so must pyjj-cli.
    """
    jj_bin = jj_bin or os.environ.get("PYJJ_PARITY_JJ") or "jj"
    out = subprocess.run(
        [jj_bin, "--no-pager", "util", "markdown-help"],
        capture_output=True, text=True, check=True,
    ).stdout
    return parse_markdown_help(out, "jj")


def parse_markdown_help(page: str, prog: str) -> dict[str, set[str]]:
    """`jj_surface`'s reading of one `util markdown-help` page, whose
    headings name commands as `prog ...`."""
    surface: dict[str, set[str]] = {}
    for command, token in _argument_items(page, prog):
        flags = surface.setdefault(command, set())
        if token is not None:
            flags |= _flags_from_item(token)
    return surface


def jj_values(jj_bin: str | None = None) -> dict[str, dict[str, str | None]]:
    """{subcommand path: {flag spelling: the value name its help shows}}.

    `None` for a flag that takes no value. Positional arguments come
    under `ARGUMENTS`, their names joined in order.
    """
    jj_bin = jj_bin or os.environ.get("PYJJ_PARITY_JJ") or "jj"
    page = subprocess.run([jj_bin, "--no-pager", "util", "markdown-help"],
                          capture_output=True, text=True, check=True).stdout
    values: dict[str, dict[str, str | None]] = {}
    for command, token in _argument_items(page, "jj"):
        names = values.setdefault(command, {})
        if token is None:
            continue
        spans = []
        for child in token.children or []:
            if child.type == "text" and _EM_DASH in child.content:
                break
            if child.type == "code_inline":
                spans.append(child.content)
        shown = _VALUE_NAME.search(" ".join(spans))
        value = shown.group(1) if shown else None
        if spans and spans[0].startswith("<"):
            names[ARGUMENTS] = " ".join(filter(None, [names.get(ARGUMENTS), value]))
        else:
            names.update(dict.fromkeys(_flags_from_item(token), value))
    return values


def _argument_items(page: str, prog: str) -> Iterator[tuple[str, Token | None]]:
    """Each argument or option a `util markdown-help` page declares, with
    its command. A command also comes once with `None`, so that one
    without arguments shows."""
    tokens = MarkdownIt().parse(page)

    current: str | None = None
    heading_level: str | None = None
    section: str | None = None
    in_list_item = False
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            heading_level = token.tag
            continue
        if token.type == "list_item_open":
            in_list_item = True
            continue
        if token.type == "list_item_close":
            in_list_item = False
            continue
        if token.type != "inline":
            continue

        if heading_level == "h2":
            # `## `jj bookmark set`` -- the whole path in one code span.
            heading_level = None
            section = None
            text = token.content.strip()
            if text.startswith(f"`{prog}") and text.endswith("`"):
                current = text[1:-1].removeprefix(prog).strip()
                yield current, None
            continue
        if heading_level == "h6":
            # `###### **Options:**` -- which of a subcommand's three
            # sections the list items that follow belong to.
            heading_level = None
            section = token.content.strip().strip("*").strip().rstrip(":")
            continue
        heading_level = None

        # Only the two sections that declare arguments count. A
        # subcommand's description is prose, and jj writes prose as a
        # bullet list too -- `jj commit`'s says it has no `-r` option,
        # and `jj tag list`'s names `git tag --contains`. Reading those
        # as flags invents surface that jj does not have.
        if section not in _ARGUMENT_SECTIONS:
            continue

        # Only the first paragraph of a list item declares flags; the
        # indented prose that follows is a paragraph of its own.
        if in_list_item and current is not None:
            previous = tokens[index - 1]
            if previous.type == "paragraph_open" and index >= 2 \
                    and tokens[index - 2].type == "list_item_open":
                yield current, token


def pyjj_surface() -> dict[str, set[str]]:
    """`jj_surface`'s shape, walked out of pyjj-cli's own `argparse` tree."""
    return {path: {flag for action in actions for flag in action.option_strings}
            for path, actions in _pyjj_actions().items()}


def pyjj_values() -> dict[str, dict[str, str | None]]:
    """`jj_values`' shape, from the same tree."""
    values: dict[str, dict[str, str | None]] = {}
    for path, actions in _pyjj_actions().items():
        names = values.setdefault(path, {})
        for action in actions:
            value = None if action.nargs == 0 else str(action.metavar or action.dest.upper())
            if action.option_strings:
                names.update(dict.fromkeys(action.option_strings, value))
            elif action.help != argparse.SUPPRESS:
                names[ARGUMENTS] = " ".join(filter(None, [names.get(ARGUMENTS), value]))
    return values


def wrong_values(jj_bin: str | None = None) -> dict[str, dict[str, list[str | None]]]:
    """Where the two help pages name an argument's value differently, as
    `{subcommand: {flag: [jj's, pyjj's]}}`."""
    py = pyjj_values()
    found: dict[str, dict[str, list[str | None]]] = {}
    for command, names in jj_values(jj_bin).items():
        for flag, value in names.items():
            if flag in py.get(command, {}) and py[command][flag] != value:
                found.setdefault(command, {})[flag] = [value, py[command][flag]]
    return found


def _pyjj_actions() -> dict[str, list[argparse.Action]]:
    """{subcommand path: its arguments}, for every pyjj-cli command."""
    from pyjj_cli.__main__ import build_parser
    from pyjj_cli.cli.command_line import add_globals

    found: dict[str, list[argparse.Action]] = {}
    seen: set[int] = set()

    def walk(parser: argparse.ArgumentParser, path: str) -> None:
        actions: list[argparse.Action] = []
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    # An alias shares its parser object; argparse lists
                    # the canonical name first, so the first visit wins
                    # and `b list` never doubles `bookmark list`.
                    if id(sub) in seen:
                        continue
                    seen.add(id(sub))
                    walk(sub, f"{path} {name}".strip())
                continue
            actions.append(action)
        found[path] = actions

    parser = build_parser()
    # `command_line.scan` reads these, so the bare parser lacks them.
    add_globals(parser)
    walk(parser, "")
    return found


def compare(jj_bin: str | None = None) -> dict[str, object]:
    """What pyjj-cli is missing, per subcommand.

    `missing_commands` are subcommands jj has and pyjj-cli does not.
    `missing_flags` are flags on a subcommand both have. Anything
    pyjj-cli has and jj does not is reported too: those are pyjj's own
    commands (`hunk`, `templates`), jj's hidden ones, plus any
    accidental divergence.
    """
    jj = jj_surface(jj_bin)
    py = pyjj_surface()
    # Both parsers generate `--help`, so it says nothing about coverage.
    ignore = {"-h", "--help"}
    missing_flags = {}
    for name in sorted(set(jj) & set(py)):
        gap = (jj[name] - py[name]) - ignore - excluded_flags(name)
        if gap:
            missing_flags[name] = sorted(gap)
    return {
        "missing_commands": sorted(set(jj) - set(py) - set(EXCLUDED_COMMANDS)),
        "extra_commands": sorted(set(py) - set(jj)),
        "missing_flags": missing_flags,
    }


def checklist(jj_bin: str | None = None) -> dict[str, set[str]]:
    """Everything a test could claim: jj's surface, minus the exclusions.

    `{subcommand: {flag spellings}}`. A subcommand with no flags still
    appears, with an empty set, because the subcommand itself is an item
    to check off.
    """
    jj = jj_surface(jj_bin)
    return {
        name: (flags - {"-h", "--help"}) - excluded_flags(name)
        for name, flags in jj.items()
        if name not in EXCLUDED_COMMANDS
    }


def unclaimed(covered: dict[str, set[str]],
              jj_bin: str | None = None) -> dict[str, list[str]]:
    """What the checklist holds that no test has claimed.

    A subcommand appears under the key `"<name>"` with `"(command)"` in
    its list when the subcommand itself is unclaimed, so an entry always
    reads as the thing that needs a test.
    """
    result: dict[str, list[str]] = {}
    for name, flags in checklist(jj_bin).items():
        claimed = covered.get(name)
        missing = sorted(flags - (claimed or set()))
        if claimed is None:
            missing.insert(0, "(command)")
        if missing:
            result[name] = missing
    return result


def stale_claims(covered: dict[str, set[str]],
                 jj_bin: str | None = None) -> list[str]:
    """Claims that name something jj does not have, or something
    excluded. A mark for a flag jj dropped is a mark that checks off
    nothing, and it would quietly shrink the ledger."""
    jj = jj_surface(jj_bin)
    stale = []
    for name, flags in covered.items():
        if name not in jj:
            stale.append(f"jj {name} (no such subcommand)")
            continue
        if name in EXCLUDED_COMMANDS:
            stale.append(f"jj {name} (excluded)")
            continue
        for flag in sorted(flags):
            if flag not in jj[name]:
                stale.append(f"jj {name} {flag} (no such flag)")
            elif flag in excluded_flags(name):
                stale.append(f"jj {name} {flag} (excluded)")
    return sorted(stale)


def stale_exclusions(jj_bin: str | None = None) -> list[str]:
    """Exclusions that no longer name anything jj has.

    An exclusion outlives the flag it excuses if nobody checks, and then
    the ledger quietly under-reports. Every entry has to keep pointing at
    something real.
    """
    jj = jj_surface(jj_bin)
    stale = []
    for command in EXCLUDED_COMMANDS:
        if command not in jj:
            stale.append(f"jj {command}")
    for command, flags in EXCLUDED_FLAGS.items():
        if command not in jj:
            stale.append(f"jj {command} (whole command)")
            continue
        for flag in flags:
            if flag not in jj[command]:
                stale.append(f"jj {command} {flag}")
    return sorted(stale)


def report(jj_bin: str | None = None) -> str:
    jj = jj_surface(jj_bin)
    result = compare(jj_bin)
    missing_flag_count = sum(len(v) for v in result["missing_flags"].values())
    lines = [
        f"jj has {len(jj)} subcommands and "
        f"{sum(len(v) for v in jj.values())} flags.",
        f"pyjj-cli is missing {len(result['missing_commands'])} subcommands "
        f"and {missing_flag_count} flags on the ones it has.",
    ]
    if result["missing_commands"]:
        lines.append("\nSubcommands jj has and pyjj-cli does not:")
        lines += [f"  jj {name}" for name in result["missing_commands"]]
    if result["missing_flags"]:
        lines.append("\nFlags missing, by subcommand:")
        for name, flags in result["missing_flags"].items():
            lines.append(f"  jj {name}: {' '.join(flags)}")
    if result["extra_commands"]:
        lines.append("\nSubcommands pyjj-cli has and jj does not:")
        lines += [f"  pyjj {name}" for name in result["extra_commands"]]
    return "\n".join(lines)


if __name__ == "__main__":
    print(report())
