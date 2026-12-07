"""pyjj — pythonic API for Jujutsu VCS, built on pyjj_bindings.

The bindings themselves are `pyjj.raw`. Their exception classes are
also here, because every layer raises them.
"""

from __future__ import annotations

from pyjj_bindings import BackendError as BackendError
from pyjj_bindings import CheckoutError as CheckoutError
from pyjj_bindings import ConfigError as ConfigError
from pyjj_bindings import CrossWorkspaceError as CrossWorkspaceError
from pyjj_bindings import GitExportError as GitExportError
from pyjj_bindings import GitFetchError as GitFetchError
from pyjj_bindings import GitImportError as GitImportError
from pyjj_bindings import GitObjectFormatMismatchError as GitObjectFormatMismatchError
from pyjj_bindings import GitPushError as GitPushError
from pyjj_bindings import JjError as JjError
from pyjj_bindings import RepoIndexError as RepoIndexError
from pyjj_bindings import RepoInitError as RepoInitError
from pyjj_bindings import RepoLoadError as RepoLoadError
from pyjj_bindings import RevsetEvalError as RevsetEvalError
from pyjj_bindings import RevsetParseError as RevsetParseError
from pyjj_bindings import TransactionError as TransactionError
from pyjj_bindings import WorkingCopyError as WorkingCopyError
from pyjj_bindings import WorkspaceInitError as WorkspaceInitError
from pyjj_bindings import WorkspaceLoadError as WorkspaceLoadError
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

__all__ = [
    "AsyncAtomic", "Atomic", "BackendError", "CheckoutError", "ConfigError", "ConflictError",
    "CrossWorkspaceError", "GitExportError", "GitFetchError", "GitImportError",
    "GitObjectFormatMismatchError", "GitPushError", "HookPoint", "HookRefusal", "Identity",
    "IdentityContext", "JjError", "NonFastForwardError", "PushContext", "PushUpdate",
    "PyjjError", "Repo", "RepoIndexError", "RepoInitError", "RepoLoadError", "RevsetEvalError",
    "RevsetParseError", "TransactionError", "Workflow", "WorkingCopyError",
    "WorkspaceAddedContext", "WorkspaceInitError", "WorkspaceLoadError", "WriteContext",
    "after_write", "before_write", "extensions", "fast_forward", "hunk", "identity", "open",
    "open_async", "post_push", "pre_push", "raw", "view_diff", "workspace_added",
]
