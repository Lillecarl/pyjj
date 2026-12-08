"""jj's `write_repo_presets`: the repo-level config `git init` and
`git clone` leave behind for a remote."""

from __future__ import annotations

import json
import re
import sys
from typing import TYPE_CHECKING

from pyjj.config_files import config_path, read_config, set_key, write_config

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyjj

_BARE_SYMBOL = re.compile(r"[\w*/+-]+(?:\.[\w*/+-]+)*")


def quote_symbol(name: str) -> str:
    """A name as a revset symbol: bare when jj's grammar allows it."""
    if _BARE_SYMBOL.fullmatch(name):
        return name
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_repo_presets(
    ws: pyjj.raw.Workspace,
    remote: str,
    *,
    trunk: str | None = None,
    fetch_bookmarks: Sequence[str] | None = None,
    fetch_tags: Sequence[str] | None = None,
) -> None:
    """Nothing to write leaves the repo config directory unmade, as in jj.

    An empty pattern list becomes `~*` (match nothing), jj's
    `join_string_expressions`."""
    if trunk is None and fetch_bookmarks is None and fetch_tags is None:
        return
    path = config_path(str(ws.workspace_root), "repo", create=True)
    data = read_config(path)
    remote_key = f"remotes.{json.dumps(remote)}"
    if fetch_bookmarks is not None:
        set_key(data, f"{remote_key}.fetch-bookmarks", " | ".join(fetch_bookmarks) or "~*")
    if fetch_tags is not None:
        set_key(data, f"{remote_key}.fetch-tags", " | ".join(fetch_tags) or "~*")
    symbol = None if trunk is None else f"{quote_symbol(trunk)}@{quote_symbol(remote)}"
    if symbol is not None:
        set_key(data, 'revset-aliases."trunk()"', symbol)
    write_config(path, data)
    if symbol is not None:
        print(f"Setting the revset alias `trunk()` to `{symbol}`.", file=sys.stderr)
