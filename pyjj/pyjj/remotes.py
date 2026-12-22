"""What `jj git remote` changes besides the Git config, shared by `pyjj
git remote` and `pyjj.Repo`.

A local path is made absolute, since Git reads a relative one from
wherever it runs. The presets `git init` and `git clone` leave in the
repo config, `remotes.<name>` and a ``trunk()`` naming the remote, follow
a rename and go with a removal.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from pyjj_bindings import JjError, absolute_git_url, parse_names_or_remote_symbols

from .config_files import config_path, read_config, set_key, unset_key, write_config
from .ref_names import symbol as ref_symbol

if TYPE_CHECKING:
    from pyjj_bindings import ReadonlyRepo, Transaction, Workspace

_TRUNK_KEY: Final = 'revset-aliases."trunk()"'


def absolute_url(source: str) -> str:
    """`source` as jj stores it for a remote: a local path is read
    relative to the current directory, a URL stays as it is."""
    return absolute_git_url(str(Path.cwd()), source)


def add(tx: Transaction, repo: ReadonlyRepo, name: str, url: str,
        push_url: str | None = None) -> list[str]:
    """`jj git remote add`. Returns the other remotes that already use
    one of the URLs."""
    url = absolute_url(url)
    push_url = None if push_url is None else absolute_url(push_url)
    tx.git_add_remote(name, url, push_url=push_url)
    urls = [url] if push_url is None else [url, push_url]
    return [other for other in repo.git_remotes_with_url(urls) if other != name]


def set_urls(tx: Transaction, name: str, url: str | None = None,
             push_url: str | None = None) -> None:
    """`jj git remote set-url`. `None` keeps that URL."""
    tx.git_set_remote_urls(
        name, url=None if url is None else absolute_url(url),
        push_url=None if push_url is None else absolute_url(push_url))


def rename(tx: Transaction, workspace: Workspace, old: str, new: str) -> str | None:
    """`jj git remote rename`. Returns what ``trunk()`` names now, when
    the repo config had it on `old`."""
    tx.git_rename_remote(old, new)
    path = config_path(str(workspace.workspace_root), "repo")
    if path is None:
        return None
    data = read_config(path)
    remotes = data.get("remotes")
    moved = remotes.pop(old, None) if isinstance(remotes, dict) else None
    if isinstance(remotes, dict) and moved is not None:
        remotes[new] = moved
    trunk = _trunk(data)
    symbol = None
    if trunk is not None and trunk[1] == old:
        symbol = ref_symbol(trunk[0], new)
        set_key(data, _TRUNK_KEY, symbol)
    if moved is not None or symbol is not None:
        write_config(path, data)
    return symbol


def remove(tx: Transaction, workspace: Workspace, name: str) -> bool:
    """`jj git remote remove`. Returns whether the repo config had
    ``trunk()`` on `name`, which is then back at its default."""
    tx.git_remove_remote(name)
    path = config_path(str(workspace.workspace_root), "repo")
    if path is None:
        return False
    data = read_config(path)
    remotes = data.get("remotes")
    dropped = remotes.pop(name, None) if isinstance(remotes, dict) else None
    trunk = _trunk(data)
    reset = trunk is not None and trunk[1] == name and unset_key(data, _TRUNK_KEY)
    if dropped is not None or reset:
        write_config(path, data)
    return reset


# A TOML document: its shape is whatever the user wrote.
def _trunk(data: dict[str, Any]) -> tuple[str, str] | None:
    """The `(bookmark, remote)` the repo config's ``trunk()`` names, or
    `None` when it is unset or any other revset."""
    aliases = data.get("revset-aliases")
    text = aliases.get("trunk()") if isinstance(aliases, dict) else None
    if not isinstance(text, str):
        return None
    try:
        patterns, symbols = parse_names_or_remote_symbols([text])
    except JjError:
        return None
    return symbols[0] if patterns is None and len(symbols) == 1 else None
