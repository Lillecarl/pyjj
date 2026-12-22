"""git subcommand: git_remote."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ... import report
from ..common import PROG, _finish, read_repo, write_tx

if TYPE_CHECKING:
    import argparse


def git_remote(args: argparse.Namespace) -> int:
    """`jj git remote` — manage Git remotes."""
    match args.remote_command:
        case "list":
            return _list(args)
        case "add":
            return _add(args)
        case "remove":
            return _remove(args)
        case "rename":
            return _rename(args)
        case "set-url":
            return _set_url(args)
    print("usage: pyjj git remote {add,list,remove,rename,set-url}", file=sys.stderr)
    return 2


def _list(args: argparse.Namespace) -> int:
    with read_repo(args) as (_settings, _ws, repo):
        if (found := report.current()) is not None:
            rows = found.rows("remotes")
            for name, fetch, push in repo.git_remote_urls():
                rows.add({"name": name, "url": fetch, "push_url": push})
            return 0
        for name, fetch, push in repo.git_remote_urls():
            pushed = "" if push == fetch else f" (push: {push or '<no URL>'})"
            print(f"{pyjj.ref_names.symbol(name)} {fetch or '<no URL>'}{pushed}")
    return 0


def _add(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        same = pyjj.remotes.add(tx, repo, args.name, args.url, args.push_url)
        symbol = pyjj.ref_names.symbol(args.name)
        for other in same:
            print(f"Warning: Remote {other} already uses the same URL.", file=sys.stderr)
        if same:
            print(f"Hint: If this was a mistake, run `{PROG} git remote remove {symbol}`.",
                  file=sys.stderr)
        _finish(tx, f"add git remote {symbol}", settings, ws, repo)
    return 0


def _remove(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        if pyjj.remotes.remove(tx, ws, args.name):
            print("Resetting the revset alias `trunk()` to default value.", file=sys.stderr)
        # The remote named "git" leaves nothing to change in the view.
        if tx.has_changes():
            _finish(tx, f"remove git remote {pyjj.ref_names.symbol(args.name)}",
                    settings, ws, repo)
    return 0


def _rename(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        trunk = pyjj.remotes.rename(tx, ws, args.old, args.new)
        if trunk is not None:
            print(f"Updating the revset alias `trunk()` to `{trunk}`.", file=sys.stderr)
        if tx.has_changes():
            symbol = pyjj.ref_names.symbol
            _finish(tx, f"rename git remote {symbol(args.old)} to {symbol(args.new)}",
                    settings, ws, repo)
    return 0


def _set_url(args: argparse.Namespace) -> int:
    # A bare URL is the short form of --fetch.
    fetch = args.fetch or args.url
    if fetch is None and args.push is None:
        # jj 0.48's clap group: at least one new URL is required.
        print("error: the following required arguments were not provided:\n"
              "  <URL|--push <PUSH>|--fetch <FETCH>>", file=sys.stderr)
        return 2
    # Only the Git config changes, so there is no operation to write.
    with write_tx(args) as (_settings, _ws, _repo, tx):
        pyjj.remotes.set_urls(tx, args.name, fetch, args.push)
    return 0
