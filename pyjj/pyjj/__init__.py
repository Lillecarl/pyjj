"""pyjj — pythonic API for Jujutsu VCS, built on pyjj_bindings."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj_bindings as _bindings
from pyjj_bindings import *  # noqa: F403
from pyjj_bindings import __version__ as __version__

from . import extensions as extensions
from . import fast_forward as fast_forward
from . import hunk as hunk
from . import raw as raw
from . import view_diff as view_diff
from .extensions import HookPoint as HookPoint
from .extensions import HookRefusal as HookRefusal
from .extensions import Identity as Identity
from .extensions import IdentityContext as IdentityContext
from .extensions import PushContext as PushContext
from .extensions import PushUpdate as PushUpdate
from .extensions import Workflow as Workflow
from .extensions import WorkspaceAddedContext as WorkspaceAddedContext
from .extensions import WriteContext as WriteContext
from .extensions import after_write as after_write
from .extensions import before_write as before_write
from .extensions import identity as identity
from .extensions import post_push as post_push
from .extensions import pre_push as pre_push
from .extensions import workspace_added as workspace_added
from .fast_forward import NonFastForwardError as NonFastForwardError
from .session import AsyncAtomic as AsyncAtomic
from .session import Atomic as Atomic
from .session import ConflictError as ConflictError
from .session import PyjjError as PyjjError
from .session import Repo as Repo
from .session import open as open
from .session import open_async as open_async

# Type checkers take the public names; a computed `__all__` would hide them.
if not TYPE_CHECKING:
    __all__ = [*_bindings.__all__, "AsyncAtomic", "Atomic", "ConflictError", "HookPoint",
                "HookRefusal", "Identity", "IdentityContext", "NonFastForwardError", "PushContext",
                "PushUpdate", "PyjjError", "Repo", "Workflow", "WorkspaceAddedContext",
                "WriteContext", "after_write", "before_write", "extensions", "fast_forward",
                "hunk", "identity", "open", "open_async", "post_push", "pre_push", "raw",
                "view_diff", "workspace_added"]
