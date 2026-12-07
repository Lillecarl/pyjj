"""Sphinx configuration for the pyjj Python API documentation."""

from __future__ import annotations

project = "pyjj"
author = "pyjj contributors"
# No intersphinx: the Nix build is sandboxed and has no network.
extensions = ["sphinx.ext.autodoc"]
# The docstrings use single backticks for code, as in Markdown.
default_role = "py:obj"
autodoc_member_order = "bysource"
autodoc_typehints = "description"
autodoc_typehints_format = "short"
html_theme = "furo"
html_title = "pyjj"
exclude_patterns = ["_build", "examples"]
