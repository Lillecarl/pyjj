"""crypto subcommand: version."""

from __future__ import annotations

import platform
import sys
from importlib import resources
from typing import TYPE_CHECKING

import pyjj

from ... import report

if TYPE_CHECKING:
    import argparse


def build_rev() -> str | None:
    """The source revision the package build recorded in `build_rev.txt`.

    An editable install has no such file, and neither does a build from a
    tree with no revision to name.
    """
    try:
        rev = resources.files("pyjj_cli").joinpath("build_rev.txt").read_text().strip()
    except (FileNotFoundError, OSError):
        return None
    return rev or None


def version(args: argparse.Namespace) -> int:
    rev = build_rev()
    if (found := report.current()) is not None:
        found.update({"version": "0.1.0", "revision": rev, "bindings": pyjj.raw.VERSION,
                      "python": platform.python_version()})
        return 0
    # jj appends its commit id the same way: `jj 0.47.1-d16ee1fc...`.
    print(f"pyjj-cli v0.1.0-{rev}" if rev else "pyjj-cli v0.1.0")
    print(f"  pyjj (Rust bindings): v{pyjj.raw.VERSION}")
    print(f"  Python: {sys.version}")
    return 0
