"""Starting repositories for the documentation examples.

Each fixture drives the `pyjj` CLI as a user would. Every step runs in
a fresh process with its own pinned seed and timestamp, so change ids
and commit ids come out the same on every machine and the recorded
outputs stay comparable.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

PIN_TIME: Final = "2026-01-01T12:00:00+00:00"
SEED_BASE: Final = 1000


def pinned_env(home: Path, seed: int) -> dict[str, str]:
    """The environment every fixture step and every example runs in."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("JJ_")}
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "JJ_USER": "Alice Example",
        "JJ_EMAIL": "alice@example.com",
        "JJ_TIMESTAMP": PIN_TIME,
        "JJ_OP_TIMESTAMP": PIN_TIME,
        "JJ_OP_HOSTNAME": "host",
        "JJ_OP_USERNAME": "alice",
        "JJ_TZ_OFFSET_MINS": "60",
        "JJ_RANDOMNESS_SEED": str(seed),
        "NO_COLOR": "1",
    })
    return env


@dataclass
class Builder:
    root: Path
    home: Path
    steps: int = field(default=0)

    def env(self) -> dict[str, str]:
        self.steps += 1
        return pinned_env(self.home, SEED_BASE + self.steps)

    def pyjj(self, *argv: str) -> None:
        subprocess.run([sys.executable, "-m", "pyjj_cli", "-R", str(self.root), *argv],
                       env=self.env(), check=True, capture_output=True)

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _init(builder: Builder) -> None:
    builder.root.mkdir(parents=True)
    subprocess.run([sys.executable, "-m", "pyjj_cli", "git", "init", str(builder.root)],
                   env=builder.env(), check=True, capture_output=True)


def stack(builder: Builder) -> None:
    """`main` with a base commit, and three commits of work on it:
    `add parser`, `add lexer`, `wire them up`. `@` is empty on top."""
    _init(builder)
    builder.write("README.md", "# calc\n")
    builder.pyjj("commit", "-m", "Initial commit")
    builder.pyjj("bookmark", "create", "main", "-r", "@-")
    builder.write("src/parser.py", "def parse(text):\n    return text.split()\n")
    builder.pyjj("commit", "-m", "add parser")
    builder.write("src/lexer.py", "def lex(text):\n    return list(text)\n")
    builder.pyjj("commit", "-m", "add lexer")
    builder.write("src/main.py", "from parser import parse\nfrom lexer import lex\n")
    builder.write("README.md", "# calc\n\nA calculator.\n")
    builder.pyjj("commit", "-m", "wire them up")


def topics(builder: Builder) -> None:
    """`main` with two topic bookmarks off it, `alpha` and `beta`, and
    `main` itself moved on since `beta` was started."""
    _init(builder)
    builder.write("base.txt", "base\n")
    builder.pyjj("commit", "-m", "base")
    builder.pyjj("bookmark", "create", "main", "-r", "@-")
    builder.pyjj("new", "main", "-m", "alpha: add alpha")
    builder.write("alpha.txt", "alpha\n")
    builder.pyjj("bookmark", "create", "alpha", "-r", "@")
    builder.pyjj("new", "main", "-m", "beta: add beta")
    builder.write("beta.txt", "beta\n")
    builder.pyjj("bookmark", "create", "beta", "-r", "@")
    builder.pyjj("new", "main", "-m", "main moves on")
    builder.write("base.txt", "base, improved\n")
    builder.pyjj("bookmark", "set", "main", "-r", "@")
    builder.pyjj("new", "beta")


FIXTURES: Final[dict[str, Callable[[Builder], None]]] = {
    "stack": stack,
    "topics": topics,
}


def build(name: str, root: Path, home: Path) -> Builder:
    builder = Builder(root, home)
    (home / ".config").mkdir(parents=True, exist_ok=True)
    FIXTURES[name](builder)
    return builder
