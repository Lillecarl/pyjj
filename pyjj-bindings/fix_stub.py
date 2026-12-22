"""Finish the stub maturin generates.

- Add the `*_async` siblings. `_async.py` installs them at import time,
  so pyo3's introspection cannot see them. Each one gets the sync
  method's parameters and returns an awaitable of its result.
- Import `typing`. The `#[pyo3(signature)]` annotations name
  `typing.Literal`, and pyo3 writes them without the import.

Usage: `python3 fix_stub.py ASYNC_PY STUB_PYI`; the stub is rewritten in
place.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path


def _sync_only(source: str) -> dict[str, tuple[str, ...]]:
    """`SYNC_ONLY` of `_async.py`, read without importing."""
    for node in ast.parse(source).body:
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == "SYNC_ONLY" and node.value is not None):
            table: dict[str, tuple[str, ...]] = ast.literal_eval(node.value)
            return table
    raise ValueError("no SYNC_ONLY table")


def _sibling(method: ast.FunctionDef, cls: str, static: bool) -> str:
    returns = ast.unparse(method.returns) if method.returns else "None"
    decorator = "    @staticmethod\n" if static else ""
    return (
        f"{decorator}    async def {method.name}_async({ast.unparse(method.args)}) -> {returns}:\n"
        f'        """Async sibling of `{cls}.{method.name}()`, run in a worker thread."""\n'
    )


def add_siblings(stub: str, async_source: str) -> str:
    sync_only = _sync_only(async_source)
    classes = {node.name: node for node in ast.parse(stub).body if isinstance(node, ast.ClassDef)}
    lines = stub.splitlines(keepends=True)
    inserts: list[tuple[int, str]] = []
    for cls, skipped in sync_only.items():
        methods = {item.name: item for item in classes[cls].body
                   if isinstance(item, ast.FunctionDef) and not item.name.startswith("_")}
        if unknown := set(skipped) - set(methods):
            raise ValueError(f"SYNC_ONLY names what {cls} lacks: {sorted(unknown)}")
        for name, method in methods.items():
            decorators = {ast.unparse(d) for d in method.decorator_list}
            if name in skipped or decorators - {"staticmethod"}:
                continue
            if method.end_lineno is None:
                raise ValueError(f"{cls}.{name}: no end line")
            inserts.append((method.end_lineno, _sibling(method, cls, "staticmethod" in decorators)))
    for line, text in sorted(inserts, reverse=True):
        lines.insert(line, text)
    return "".join(lines)


def import_typing(stub: str) -> str:
    """`stub` with `import typing` after its docstring, when it uses it."""
    tree = ast.parse(stub)
    imported = any(isinstance(node, ast.Import) and any(a.name == "typing" for a in node.names)
                   for node in tree.body)
    if imported or "typing." not in stub:
        return stub
    first = tree.body[0]
    has_docstring = (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                     and isinstance(first.value.value, str))
    at = first.end_lineno if has_docstring and first.end_lineno is not None else 0
    lines = stub.splitlines(keepends=True)
    lines.insert(at, "\nimport typing\n")
    return "".join(lines)


def main() -> None:
    async_py, stub_pyi = (Path(arg) for arg in sys.argv[1:3])
    stub = add_siblings(stub_pyi.read_text(), async_py.read_text())
    stub_pyi.write_text(import_typing(stub))


if __name__ == "__main__":
    main()
