"""config subcommand: config_list."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    _compile_template,
    _pyjj_template,
    print_error,
    settings_for,
)
from .config_set import _scope

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


_BUILTINS = {
    # jj's own detailed list: the winning value with its source, and
    # the file when the source has one (env and default rows have none).
    "builtin_config_list_detailed":
        "{{name}} = {{value}} # {{source}}"
        "{% if path %} {{path}}{% endif %}",
}

_DEFAULT_TEMPLATE = "{% if overridden %}# {% endif %}{{name}} = {{value}}"


def config_list(args: argparse.Namespace) -> int:
    """`jj config list [NAME]`: list what the config layers set.

    Every layer of the loaded settings reports its own entries, lowest
    precedence first, so shadowing is visible instead of guessed:
    without `--include-overridden` only each key's winning value
    prints; with it the shadowed values print too (jj marks those
    rows with `# `, which the default template reproduces).
    `--include-defaults` keeps the built-in default layers, which are
    otherwise left out. A scope flag keeps just that file's layer.
    """
    prefix = getattr(args, "name", None)
    include_defaults = bool(getattr(args, "include_defaults", False))
    include_overridden = bool(getattr(args, "include_overridden", False))
    try:
        settings = settings_for(args)
        layers = settings.config_layers()
    except (pyjj.JjError, CommandError, OSError) as e:
        print_error(e)
        return 1

    # jj marks what is overridden across every layer first, then keeps
    # the rows the flags ask for: a scoped value an env var hides stays
    # hidden.
    scope = _scope(args)
    rows = [row for row in _resolved_rows(layers, prefix)
            if (scope is None or row.source == scope)
            and (include_defaults or row.source != "default")
            and (include_overridden or not row.overridden)]

    template_str = getattr(args, "template", None)
    if template_str in _BUILTINS:
        template_str = _BUILTINS[template_str]
    if not template_str:
        template_str = (
            _pyjj_template(settings, "config_list", cwd=os.getcwd())
            or _DEFAULT_TEMPLATE
        )
    try:
        template = _compile_template(template_str)
    except Exception as e:
        print(f"Error: template compile failed: {e}", file=sys.stderr)
        return 1

    for row in rows:
        try:
            print(template.render(
                name=row.name,
                value=row.value,
                overridden=row.overridden,
                source=row.source,
                path=row.path,
            ))
        except CommandError as e:
            print_error(e)
            return 1
    if not rows:
        print("Warning: No config to list." if prefix is None
              else f"Warning: No matching config key for: {prefix}", file=sys.stderr)
    return 0


@dataclass(frozen=True, slots=True)
class _Row:
    name: str
    value: str
    source: str
    path: str
    overridden: bool


def _related(a: str, b: str) -> bool:
    """Whether one dotted name is the other or holds it: a value at
    either one shadows the other."""
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def _resolved_rows(layers: Sequence[pyjj.raw.ConfigLayer], prefix: str | None) -> list[_Row]:
    """jj's `resolved_config_values`: every value of every layer, lowest
    precedence first and in file order within a layer, each marked
    overridden when a later layer sets the same name, a table under it,
    or a value at a table above it."""
    rows = []
    for index, layer in enumerate(layers):
        upper = [name for later in layers[index + 1:] for name in later.entries]
        for name, value in layer.entries.items():
            if prefix and not (name == prefix or name.startswith(prefix + ".")):
                continue
            rows.append(_Row(name, value, layer.source, layer.path or "",
                             any(_related(name, other) for other in upper)))
    return rows
