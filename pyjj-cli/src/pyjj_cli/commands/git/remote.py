"""git subcommand: git_remote."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    _finish,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_remote(args: argparse.Namespace) -> int:
    """`jj git remote` — manage Git remotes."""
    with write_tx(args) as (settings, ws, repo, tx):
        cmd = getattr(args, "remote_command", None)
        if cmd == "list":
            try:
                remotes = repo.git_remotes()
            except Exception:
                remotes = tx.git_remotes()
            # jj prints the URL beside each name, and says so when the
            # fetch and push URLs differ.
            try:
                urls: dict[str, tuple[str, str]] = {name: (fetch, push)
                        for name, fetch, push in repo.git_remote_urls()}
            except Exception:
                urls = {}
            for name in sorted(remotes):
                fetch, push = urls.get(name, ("", ""))
                if push and push != fetch:
                    print(f"{name} {fetch} (push: {push})")
                elif fetch:
                    print(f"{name} {fetch}")
                else:
                    print(name)
            return 0
        elif cmd == "add":
            try:
                tx.git_add_remote(
                    args.name, args.url,
                    push_url=getattr(args, "push_url", None))
            except pyjj.JjError as e:
                print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
                return 1
            _finish(tx, f"add git remote {args.name}", settings, ws, repo)
            return 0
        elif cmd == "remove":
            try:
                tx.git_remove_remote(args.name)
            except pyjj.JjError as e:
                print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
                return 1
            _finish(tx, f"remove git remote {args.name}", settings, ws, repo)
            return 0
        elif cmd == "rename":
            try:
                tx.git_rename_remote(args.old, args.new)
            except pyjj.JjError as e:
                print(f"Error: {getattr(e, 'message', str(e))}", file=sys.stderr)
                return 1
            _finish(tx, f"rename git remote {args.old} to {args.new}", settings, ws, repo)
            return 0
        elif cmd == "set-url":
            # A bare URL is the short form of --fetch.
            fetch = (getattr(args, "fetch", None)
                     or getattr(args, "url", None))
            push_url = getattr(args, "push", None)
            if fetch is None and push_url is None:
                # jj 0.48's clap group: at least one new URL is required.
                print("error: the following required arguments were not provided:\n"
                      "  <URL|--push <PUSH>|--fetch <FETCH>>", file=sys.stderr)
                return 2
            try:
                tx.git_set_remote_urls(args.name, url=fetch, push_url=push_url)
            except pyjj.JjError as e:
                print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
                return 1
            _finish(tx, f"set git remote {args.name} URL", settings, ws, repo)
            return 0
        else:
            print("usage: pyjj git remote {add,list,remove,rename,set-url}", file=sys.stderr)
            return 2
