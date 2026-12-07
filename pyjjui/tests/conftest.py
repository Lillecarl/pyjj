"""Shared fixtures for the pyjjui test suite. Repo-construction logic lives
in testutils.py (shared with pyjjui/tools/screenshot.py); fixtures here are
thin pytest wrappers around it.
"""

from pathlib import Path

import pytest

import pyjj
from pyjjui.app import PyjjuiApp

from . import testutils

_DEV_SCREENSHOTS_DIR = Path(__file__).resolve().parent.parent / ".dev" / "screenshots"


@pytest.fixture(autouse=True)
def pyjjui_config_dir(tmp_path_factory, monkeypatch):
    """Isolates the confirmation "don't ask again ever" preference file
    (see `pyjjui.config`) from whatever real `~/.config/pyjjui` exists on
    the machine running the tests -- same isolation `settings()` gives
    jj's own config, just for pyjjui's own tiny preferences file.
    """
    config_dir = tmp_path_factory.mktemp("pyjjui_config")
    monkeypatch.setenv("PYJJUI_CONFIG_DIR", str(config_dir))


@pytest.fixture
def settings(tmp_path_factory, monkeypatch):
    """Deterministic settings, isolated from whatever real jj config exists
    on the machine running the tests. Lives in its own directory, never the
    workspace root a given test's `tmp_path` points at, so it never shows up
    as a stray file in a test's working copy.
    """
    config_dir = tmp_path_factory.mktemp("jj_config")
    config_file = config_dir / "config.toml"
    testutils.write_config(config_file)
    monkeypatch.setenv("JJ_CONFIG", str(config_file))
    return pyjj.raw.UserSettings()


@pytest.fixture
def workspace_and_repo(tmp_path, settings):
    return pyjj.raw.Workspace.init_internal_git(settings, str(tmp_path))


@pytest.fixture
def workspace(workspace_and_repo):
    ws, _repo = workspace_and_repo
    return ws


@pytest.fixture
def seeded_repo(workspace, settings):
    return testutils.seed_repo(workspace, settings)


@pytest.fixture
def app(workspace, settings, seeded_repo):
    return PyjjuiApp(workspace=workspace, settings=settings, revset="all()")


@pytest.fixture
def render(request):
    """`render(app, "label")` dumps a PNG of a running app's current screen
    into `pyjjui/.dev/screenshots/` (gitignored), named after the calling
    test so renders from a `pytest` run of interaction tests double as visual
    feedback while developing -- no separate script invocation, no
    interactive terminal. Purely a side-channel for a human/Claude to look
    at; never asserted against (that's what snapshot tests and the assertions
    already in the test body are for). Call it anywhere inside `async with
    app.run_test() as pilot:` -- `export_screenshot()` requires the app to
    actually be running.

    Rasterized small (`scale=0.25` by default) -- these renders are for
    checking layout (panels, borders, row highlights, footer key-hint
    colors), not for reading text, so blurring the text away costs nothing
    that was actually being checked. Pass `scale=1` for a crisp render when
    a test genuinely needs to eyeball specific text.
    """
    calls = {"n": 0}

    def _render(app: PyjjuiApp, label: str = "", scale: float = 0.25) -> Path:
        import cairosvg

        calls["n"] += 1
        _DEV_SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        suffix = f"-{label}" if label else ""
        out = _DEV_SCREENSHOTS_DIR / f"{request.node.name}-{calls['n']}{suffix}.png"
        svg = app.export_screenshot()
        cairosvg.svg2png(bytestring=svg.encode(), write_to=str(out), scale=scale)
        return out

    return _render
