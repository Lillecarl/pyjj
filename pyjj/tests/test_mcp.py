"""`pyjj mcp`: pyjj's commands as MCP tools, through argparse2mcp."""

import os
import subprocess
import sys

import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _env(home):
    environment = os.environ.copy()
    environment.update(
        XDG_CONFIG_HOME=str(home / "config"),
        HOME=str(home),
        JJ_USER="Test",
        JJ_EMAIL="test@example.com",
    )
    return environment


@pytest.fixture
def server(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "git", "init", str(repo)],
        check=True, capture_output=True, env=_env(tmp_path),
    )

    def params(*args):
        return StdioServerParameters(
            command=sys.executable, args=["-m", "pyjj_cli", "mcp", *args],
            env=_env(tmp_path), cwd=str(repo),
        )

    return params, repo


@pytest.mark.anyio
async def test_the_default_set_is_the_everyday_commands(server):
    params, _ = server
    async with Client(params()) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert {"status", "log", "describe", "git_push", "bookmark_set", "hunk_split"} <= names
    assert not {"mcp", "python", "arrange", "debug_revset"} & names
    assert len(names) < 60


@pytest.mark.anyio
async def test_a_described_change_reads_back(server):
    params, repo = server
    async with Client(params()) as client:
        described = await client.call_tool("describe", {"messages": ["-starts with a dash"], "_cwd": str(repo)})
        assert not described.is_error, described.content[0].text
        log = await client.call_tool("log", {"revisions": "@", "no_graph": True, "_cwd": str(repo)})
    assert not log.is_error, log.content[0].text
    assert "-starts with a dash" in log.structured_content["stdout"]


@pytest.mark.anyio
async def test_a_command_that_wants_an_editor_fails_at_once(server):
    params, repo = server
    async with Client(params("--timeout", "60")) as client:
        result = await client.call_tool("describe", {"_cwd": str(repo)})
    assert result.is_error


@pytest.mark.anyio
async def test_include_replaces_the_default_set(server):
    params, _ = server
    async with Client(params("--include", "git *", "--exclude", "git init")) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert "git_fetch" in names
    assert "status" not in names
    assert "git_init" not in names
