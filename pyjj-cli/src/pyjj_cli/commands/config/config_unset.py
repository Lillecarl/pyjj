"""config subcommand: config_unset."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import CommandError
from .config_set import _scope, _target_path, _workspace_root
from pyjj.config_files import config_path, read_config, unset_key, write_config

if TYPE_CHECKING:
    import argparse


def config_unset(args: argparse.Namespace) -> int:
    """`jj config unset --repo|--user|--workspace <name>`."""
    scope = _scope(args)
    if scope is None and getattr(args, "file", None) is None:
        print("Error: No config target given; pass --user, --repo, "
              "--workspace or --file", file=sys.stderr)
        return 2
    try:
        path = _target_path(args)
        if path is None:
            if scope is None:  # the check above returned already
                raise CommandError("no config scope given")
            root = _workspace_root(args) if scope != "user" else None
            # Not `create=True`: a key that is not there fails below, and
            # minting the directory on the way out leaves one jj refuses
            # to read.
            path = config_path(root, scope)
        if path is None:
            print(f'Error: "{args.name}" doesn\'t exist', file=sys.stderr)
            return 1
        data = read_config(path)
        if not unset_key(data, args.name):
            print(f'Error: "{args.name}" doesn\'t exist', file=sys.stderr)
            return 1
        write_config(path, data)
    except (pyjj.JjError, CommandError, OSError) as e:
        print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
        return 1
    return 0
