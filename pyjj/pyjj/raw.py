"""The bindings pyjj stands on: every class and function of `pyjj_bindings`.

A wrapper's ``.raw`` attribute is an object from this module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj_bindings as _bindings
from pyjj_bindings import *  # noqa: F403
from pyjj_bindings import __version__ as __version__

# Type checkers take the public names of the stub; a computed `__all__`
# would hide them all.
if not TYPE_CHECKING:
    __all__ = list(dict.fromkeys(_bindings.__all__))
