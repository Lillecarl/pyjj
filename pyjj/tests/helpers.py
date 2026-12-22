"""Running the CLI from a test."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


#: `pinned_env(home, **CLOCK)`: every commit and operation at one moment.
#: No `JJ_RANDOMNESS_SEED`: one seed gives each new commit the same change
#: id, and the repository goes divergent.
CLOCK: Final = {
    "JJ_TIMESTAMP": "2001-02-03T04:05:06+00:00",
    "JJ_OP_TIMESTAMP": "2001-02-03T04:05:06+00:00",
    "JJ_TZ_OFFSET_MINS": "330",
}


def pinned_env(home: Path, **more: str) -> dict[str, str]:
    """An environment where jj reads no config but what is in `home`,
    which stands for the config directory too, and commits as a fixed
    user."""
    return {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "JJ_USER": "tester",
        "JJ_EMAIL": "tester@example.com",
        "NO_COLOR": "1",
        **more,
    }


def run_pyjj(*args: str | os.PathLike[str], cwd: str | os.PathLike[str] | None = None,
             env: Mapping[str, str] | None = None, input: str | None = None,
             check: bool = False) -> subprocess.CompletedProcess[str]:
    """`pyjj ARGS`, from the checkout under test."""
    return subprocess.run([sys.executable, "-m", "pyjj_cli", *args], cwd=cwd, env=env,
                          input=input, capture_output=True, text=True, check=check)
