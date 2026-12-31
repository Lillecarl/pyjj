"""Whose a workspace is: the agent session that last wrote in it.

The record is ``.jj/pyjj-owner.json`` in the workspace. ``PYJJ_OWNER``
names an owner; without it a Claude Code session is known by its id. A
write by neither, a person at a shell, leaves the record as it is.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterator

OWNER_FILE: Final = "pyjj-owner.json"
OWNER_ENV: Final = "PYJJ_OWNER"
_CLAUDE_SESSION_ENV: Final = "CLAUDE_CODE_SESSION_ID"

_log = logging.getLogger("pyjj")


@dataclass(frozen=True, slots=True)
class Owner:
    """The session that last wrote in a workspace.

    `session` is its Claude Code id. `running` is `None` for an owner
    ``PYJJ_OWNER`` named, whose process nobody can look up.
    """

    name: str
    session: str | None = None
    running: bool | None = None


def read(root: Path) -> Owner | None:
    """Who last wrote in the workspace at `root`, or `None` when nobody
    recorded it."""
    held = _load(root / ".jj" / OWNER_FILE)
    name, session = held.get("name"), held.get("session")
    if not isinstance(session, str):
        return Owner(name) if isinstance(name, str) else None
    live = _claude_session(session)
    if live is not None:
        return Owner(live, session, running=True)
    return Owner(name if isinstance(name, str) else session, session, running=False)


def record(root: Path) -> None:
    """Record this process's session as the owner of the workspace at
    `root`. It never fails a write: a record it cannot store is logged."""
    given = os.environ.get(OWNER_ENV)
    session = None if given else os.environ.get(_CLAUDE_SESSION_ENV)
    if not given and not session:
        return
    path = root / ".jj" / OWNER_FILE
    held = _load(path)
    if session is not None and held.get("session") == session and held.get("name") != session:
        return
    name = given or _claude_session(session or "") or session
    new = {"name": name, "session": session}
    if held == new:
        return
    # A reader never sees half a file.
    partial = path.with_name(f"{OWNER_FILE}.{os.getpid()}")
    try:
        partial.write_text(json.dumps(new), encoding="utf-8")
        partial.replace(path)
    except OSError as e:
        _log.debug("cannot record the owner of %s: %s", root, e)
        with contextlib.suppress(OSError):  # it may not exist either
            partial.unlink()


def _claude_session(session: str) -> str | None:
    """The name of a running Claude Code session. Claude Code keeps one
    file per process, and a session can be renamed while it runs."""
    for entry in _claude_sessions():
        pid = entry.get("pid")
        if entry.get("sessionId") == session and isinstance(pid, int) and _alive(pid):
            name = entry.get("name")
            return name if isinstance(name, str) and name else session
    return None


# Claude Code's own files: their fields are its business and may change.
def _claude_sessions() -> Iterator[dict[str, Any]]:
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for path in (home / "sessions").glob("*.json"):
        yield _load(path)


def _load(path: Path) -> dict[str, Any]:
    """The JSON object in `path`, empty when there is none to read."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


__all__ = ["OWNER_ENV", "OWNER_FILE", "Owner", "read", "record"]
