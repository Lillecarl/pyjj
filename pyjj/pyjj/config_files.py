"""Where jj keeps its config files, and how to edit them in place.

Repo- and workspace-level config live *outside* the repository, under
`$XDG_CONFIG_HOME/jj/{repos,workspaces}/<id>/`. The id is a 20-hex name
jj stores in the repository, and the directory also holds a
`metadata.binpb` recording which repository it belongs to.

**Minting the id here is not enough.** jj treats a directory without
that metadata as absent, and ignores config written there.
`pyjj_bindings.secure_config_file` makes jj create the directory, which
is the only way the two tools agree on it.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal, overload

import pyjj_bindings

Scope = Literal["user", "repo", "workspace"]


def config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg) if xdg else Path.home() / ".config"


def repo_dir(workspace_root: Path) -> Path:
    """The repository directory. In a workspace `workspace add` made,
    `.jj/repo` is a file that names it, relative to `.jj`."""
    pointer = workspace_root / ".jj" / "repo"
    if not pointer.is_file():
        return pointer
    return (pointer.parent / os.fsdecode(pointer.read_bytes())).resolve()


@overload
def config_path(workspace_root: str | None, scope: Scope, create: Literal[True]) -> Path: ...
@overload
def config_path(workspace_root: str | None, scope: Scope, create: bool = False) -> Path | None: ...
def config_path(workspace_root: str | None, scope: Scope, create: bool = False) -> Path | None:
    """`scope` is "user", "repo" or "workspace".

    **Only a caller that will write passes `create`.** Minting the id
    writes the directory and its metadata but not the config file, and
    jj refuses a directory in that state outright ("Failed to determine
    the secure config for a repo"). `config unset` on a missing key
    resolved the path and then failed, which left exactly that.

    Without `create`, a scope that has never been written returns
    `None` rather than minting anything.
    """
    if scope == "user":
        return config_home() / "jj" / "config.toml"
    if workspace_root is None:
        raise ValueError(f"the {scope} scope needs a workspace root")
    root = Path(workspace_root)
    found = pyjj_bindings.secure_config_file(
        str(root), str(repo_dir(root)), scope, create=create)
    if not found:
        return None
    path = Path(found)
    if create and not path.exists():
        # Minting the id writes the directory and its metadata; the
        # config file is the caller's to write. Leaving the pair
        # half-made is the state jj refuses outright, so the empty
        # file goes down with the rest of it.
        write_config(path, {})
    return path


def read_config(path: Path | None) -> dict[str, Any]:
    """A scope that has never been written reads as empty, and
    `config_path` gives `None` for one."""
    if path is None or not path.exists():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(_dump(data, [])).rstrip("\n")
    path.write_text(text + "\n" if text else "")


def split_key(dotted: str) -> list[str]:
    """A config name as TOML reads it: `revset-aliases."trunk()"` is two
    parts, the second without its quotes, and `"a.b"` is one."""
    try:
        node: Any = tomllib.loads(f"{dotted} = 0")
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"invalid config name {dotted!r}") from e
    parts = []
    while isinstance(node, dict):
        (name, node), = node.items()
        parts.append(name)
    return parts


def set_key(data: dict[str, Any], dotted: str, value: Any) -> None:
    *tables, leaf = split_key(dotted)
    node = data
    for name in tables:
        node = node.setdefault(name, {})
        if not isinstance(node, dict):
            raise ValueError(f"{dotted} is not a table")
    node[leaf] = value


def unset_key(data: dict[str, Any], dotted: str) -> bool:
    *tables, leaf = split_key(dotted)
    nodes = [data]
    for name in tables:
        node = nodes[-1].get(name)
        if not isinstance(node, dict):
            return False
        nodes.append(node)
    if nodes[-1].pop(leaf, _MISSING) is _MISSING:
        return False
    # Drop tables the removal emptied, the way jj's own file edit does:
    # a `[user]` left with no keys is not written back.
    for depth in range(len(tables), 0, -1):
        if nodes[depth]:
            break
        del nodes[depth - 1][tables[depth - 1]]
    return True


_MISSING = object()


def _dump(data: dict[str, Any], prefix: list[str]) -> list[str]:
    """A TOML rendering good enough for jj's config: scalars, strings,
    string lists and nested tables. jj re-parses it, so layout only has
    to be valid, not byte-identical to what jj itself writes."""
    lines = []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in data.items() if isinstance(v, dict)}
    if scalars and prefix:
        lines.append("[" + ".".join(map(_key, prefix)) + "]")
    for key, value in scalars.items():
        lines.append(f"{_key(key)} = {_value(value)}")
    if scalars:
        lines.append("")
    for key, value in tables.items():
        nested = _dump(value, [*prefix, key])
        if nested:
            lines += nested
        else:
            lines += ["[" + ".".join(map(_key, [*prefix, key])) + "]", ""]
    return lines


def _key(name: str) -> str:
    """A TOML key: bare when it can be, quoted otherwise (`"trunk()"`)."""
    if name and all(c.isascii() and (c.isalnum() or c in "-_") for c in name):
        return name
    return _value(name)


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
