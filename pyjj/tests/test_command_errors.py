"""A command raises; `run_command` prints. What this stops is a command
that prints its own `Error:` line and so loses the causes, the hints or
jj's exit code."""

from __future__ import annotations

import ast
from pathlib import Path

import pyjj_cli.commands

#: Where an `Error:` line is not the command's own failure.
ALLOWED = {
    ("common.py", "_trial"),  # the summary of a refused trial
    ("workspace/remove.py", "report_deleted"),  # follows a warning
    ("workspace/workspace_forget.py", "report_unlinked"),  # follows a warning
}


def _prints_an_error(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and ast.unparse(node.func) == "print" and bool(node.args)
            and "Error:" in ast.unparse(node.args[0]))


def test_no_command_prints_its_own_error():
    root = Path(pyjj_cli.commands.__file__).parent
    found = {
        (str(path.relative_to(root)), function.name)
        for path in root.rglob("*.py")
        for function in ast.walk(ast.parse(path.read_text()))
        if isinstance(function, ast.FunctionDef)
        and any(_prints_an_error(node) for node in ast.walk(function))
    }
    assert found == ALLOWED


def test_no_command_runs_the_jj_program():
    """pyjj has to work where jj is not installed."""
    root = Path(pyjj_cli.commands.__file__).parents[1]
    calls = [
        f"{path.relative_to(root)}:{node.lineno}"
        for path in root.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.List) and node.elts
        and isinstance(node.elts[0], ast.Constant) and node.elts[0].value == "jj"
    ]
    assert calls == []
