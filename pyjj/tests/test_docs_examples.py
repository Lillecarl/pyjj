"""Every documentation example runs, and prints what the docs show.

An example is `docs/examples/<name>.py`, a plain script that a user
could run from a repository. Its first line names the fixture it
starts from (`# fixture: stack`). The script runs in its own process,
from the fixture repository's root, under the same pinned environment
the fixture was built with, and its stdout must equal `<name>.out`.
Sphinx includes both files, so the page cannot drift from the run.

`PYJJ_UPDATE_EXAMPLES=1` rewrites the `.out` files instead; read the
diff.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "docs" / "examples"
sys.path.insert(0, str(EXAMPLES))

import fixtures  # noqa: E402

SCRIPTS = sorted(p for p in EXAMPLES.glob("*.py") if p.name != "fixtures.py")
HEADER = re.compile(r"# fixture: (\w+)")


@pytest.mark.parametrize("script", SCRIPTS, ids=[p.stem for p in SCRIPTS])
def test_example(script: Path, tmp_path: Path) -> None:
    match = HEADER.match(script.read_text())
    if match is None:
        pytest.fail(f"{script.name} does not start with '# fixture: NAME'")
    root = tmp_path / "repo"
    builder = fixtures.build(match.group(1), root, tmp_path / "home")
    done = subprocess.run([sys.executable, str(script)], cwd=root, env=builder.env(),
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        pytest.fail(f"{script.name} exited {done.returncode}:\n{done.stderr}")
    expected = script.with_suffix(".out")
    if os.environ.get("PYJJ_UPDATE_EXAMPLES"):
        expected.write_text(done.stdout)
        return
    if not expected.exists():
        pytest.fail(f"{expected.name} is missing; run with PYJJ_UPDATE_EXAMPLES=1")
    assert done.stdout == expected.read_text()
