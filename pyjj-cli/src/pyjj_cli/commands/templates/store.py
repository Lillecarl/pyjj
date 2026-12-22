"""Where `templates set`, `edit` and `unset` write: the config file of one
scope, as `config set --user` or `--repo` does."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj.config_files import Scope, config_path, read_config, set_key, unset_key, write_config

from ..common import CommandError, _workspace_path

if TYPE_CHECKING:
    import argparse

PREFIX = "pyjj.templates"


def _scope(args: argparse.Namespace) -> tuple[str | None, Scope]:
    """`config_path`'s first two arguments."""
    return (_workspace_path(args), "repo") if args.repo else (None, "user")


def store(args: argparse.Namespace, name: str, value: str) -> None:
    path = config_path(*_scope(args), create=True)
    data = read_config(path)
    set_key(data, f"{PREFIX}.{name}", value)
    write_config(path, data)


def remove(args: argparse.Namespace, name: str) -> None:
    path = config_path(*_scope(args))
    data = read_config(path)
    if path is None or not unset_key(data, f"{PREFIX}.{name}"):
        raise CommandError(f'"{PREFIX}.{name}" doesn\'t exist')
    write_config(path, data)
