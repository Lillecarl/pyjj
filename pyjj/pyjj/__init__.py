"""pyjj: scripting Jujutsu from Python.

``pyjj.open()`` is the way in. The bindings it stands on are
`pyjj.raw`; every wrapper reaches its binding object through
``.raw``. The binding exception classes are also here, because every
layer raises them.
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
from pyjj_bindings import ImmutableCommitError as ImmutableCommitError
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

from . import aio as aio
from . import bisect as bisect
from . import colocation as colocation
from . import bookmark_moves as bookmark_moves
from . import config_files as config_files
from . import converge as converge
from . import create as create
from . import extensions as extensions
from . import fast_forward as fast_forward
from . import fix as fix
from . import hunk as hunk
from . import lifecycle as lifecycle
from . import metaedit as metaedit
from . import mirror as mirror
from . import movement as movement
from . import neighbours as neighbours
from . import parallelize as parallelize
from . import push as push
from . import raw as raw
from . import ref_names as ref_names
from . import remotes as remotes
from . import run as run
from . import session as session
from . import signing as signing
from . import simplify as simplify
from . import workspace_clean as workspace_clean
from . import workspace_owner as workspace_owner
from . import workspace_status as workspace_status
from . import workspaces as workspaces
from . import wscopy as wscopy
from . import view_diff as view_diff
from .aio import AsyncCommit as AsyncCommit
from .aio import AsyncRepo as AsyncRepo
from .aio import AsyncRevset as AsyncRevset
from .aio import AsyncTransaction as AsyncTransaction
from .aio import AsyncTree as AsyncTree
from .aio import clone_async as clone_async
from .aio import init_async as init_async
from .aio import open_async as open_async
from .converge import ConvergeRefused as ConvergeRefused
from .create import CreateRefused as CreateRefused
from .run import RunFailed as RunFailed
from .extensions import HookPoint as HookPoint
from .extensions import HookRefusal as HookRefusal
from .extensions import Identity as Identity
from .extensions import IdentityContext as IdentityContext
from .extensions import PushContext as PushContext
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
from .objects import AbandonedOperations as AbandonedOperations
from .objects import Absorbed as Absorbed
from .objects import BisectOutcome as BisectOutcome
from .objects import Bisected as Bisected
from .objects import AnnotatedLine as AnnotatedLine
from .objects import Bookmark as Bookmark
from .objects import ChangeId as ChangeId
from .objects import ChangeKind as ChangeKind
from .objects import Commit as Commit
from .objects import CommitId as CommitId
from .objects import Conflict as Conflict
from .objects import Edge as Edge
from .objects import Fixed as Fixed
from .objects import Ran as Ran
from .objects import RunResult as RunResult
from .objects import EdgeKind as EdgeKind
from .objects import FileChange as FileChange
from .objects import FileKind as FileKind
from .objects import FileStat as FileStat
from .objects import GraphRow as GraphRow
from .objects import Hunk as Hunk
from .objects import Tag as Tag
from .objects import Remote as Remote
from .objects import RemoteBookmark as RemoteBookmark
from .objects import RemoteTag as RemoteTag
from .objects import WorkspaceRef as WorkspaceRef
from .objects import Exported as Exported
from .objects import Fetched as Fetched
from .objects import Imported as Imported
from .objects import HunkKind as HunkKind
from .objects import ChangeEdit as ChangeEdit
from .objects import Operation as Operation
from .objects import OperationDiff as OperationDiff
from .objects import RefMove as RefMove
from .objects import RefState as RefState
from .objects import Pushed as Pushed
from .objects import PushUpdate as PushUpdate
from .objects import Signature as Signature
from .objects import SignatureStatus as SignatureStatus
from .objects import Tree as Tree
from .objects import Verification as Verification
from .objects import Version as Version
from .objects import Whitespace as Whitespace
from .repo import Bookmarks as Bookmarks
from .repo import MutableBookmarks as MutableBookmarks
from .repo import PendingRepo as PendingRepo
from .repo import Repo as Repo
from .repo import RestoreWhat as RestoreWhat
from .repo import Tags as Tags
from .repo import RemoteBookmarks as RemoteBookmarks
from .repo import RemoteTags as RemoteTags
from .repo import MutableTags as MutableTags
from .repo import Transaction as Transaction
from .repo import clone as clone
from .repo import init as init
from .repo import open as open
from .mirror import Mirrored as Mirrored
from .mirror import MirrorUpdate as MirrorUpdate
from .push import PushRefused as PushRefused
from .revset import Revset as Revset
from .revset import bookmark as bookmark
from .revset import quote as quote
from .revset import symbol as symbol
from .session import ConflictError as ConflictError
from .errors import PyjjError as PyjjError
from .session import RevisionError as RevisionError
from .workspaces import RemoveRefused as RemoveRefused

__all__ = [
    "AbandonedOperations", "Absorbed", "AnnotatedLine", "AsyncCommit", "AsyncRepo",
    "AsyncRevset", "AsyncTransaction", "AsyncTree", "BackendError", "BisectOutcome", "Bisected",
    "Bookmark", "Bookmarks", "ChangeEdit", "ChangeId", "ChangeKind",
    "CheckoutError", "Commit", "CommitId", "ConfigError", "Conflict", "ConflictError",
    "ConvergeRefused", "CreateRefused", "CrossWorkspaceError", "Edge", "EdgeKind", "Exported",
    "Fetched", "FileChange", "FileKind", "FileStat", "Fixed", "GitExportError", "GitFetchError",
    "GitImportError", "GitObjectFormatMismatchError", "GitPushError", "GraphRow", "HookPoint",
    "HookRefusal", "Hunk", "HunkKind", "Identity", "IdentityContext", "ImmutableCommitError",
    "Imported", "JjError", "MirrorUpdate", "Mirrored",
    "MutableBookmarks", "MutableTags", "NonFastForwardError", "Operation", "OperationDiff",
    "PendingRepo", "PushContext", "PushRefused", "PushUpdate", "Pushed", "PyjjError", "Ran",
    "RefMove", "RefState", "Remote", "RemoteBookmark", "RemoteBookmarks", "RemoteTag",
    "RemoteTags", "RemoveRefused", "Repo", "RepoIndexError", "RepoInitError", "RepoLoadError",
    "RestoreWhat", "RevisionError", "Revset", "RevsetEvalError", "RevsetParseError",
    "RunFailed", "RunResult", "Signature", "SignatureStatus", "Tag", "Tags", "Transaction",
    "TransactionError", "Tree", "Verification", "Version", "Whitespace", "Workflow",
    "WorkingCopyError", "WorkspaceAddedContext", "WorkspaceInitError", "WorkspaceLoadError",
    "WorkspaceRef", "WriteContext", "after_write", "aio", "before_write", "bisect", "bookmark",
    "bookmark_moves", "clone", "clone_async", "colocation", "config_files", "converge",
    "create", "extensions", "fast_forward", "fix", "hunk", "identity", "init", "init_async",
    "lifecycle", "metaedit", "mirror", "movement", "neighbours", "open", "open_async",
    "parallelize", "post_push", "pre_push", "push", "quote", "raw", "ref_names", "remotes",
    "run", "session", "signing", "simplify", "symbol", "view_diff", "workspace_added",
    "workspace_clean", "workspace_owner", "workspace_status", "workspaces", "wscopy",
]
