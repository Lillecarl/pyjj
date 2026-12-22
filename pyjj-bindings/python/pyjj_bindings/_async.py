"""`*_async` siblings for the blocking methods of `ReadonlyRepo`, `Commit`
and `Workspace`.

Each sibling runs the sync method in `anyio.to_thread.run_sync`. The Rust
side releases the GIL for the whole call, so the event loop keeps running,
on asyncio and trio alike. `run_sync` waits for the thread on cancellation,
so a cancelled call never leaves a working-copy lock half held.

`Transaction` has no async API. jj_lib's `MutableRepo` is not `Send`, so
`PyTransaction` is `unsendable` and touching it from a worker thread panics.

Every public method of the three classes gets a sibling, except those in
`SYNC_ONLY`. A new binding method is therefore async too without a word
here, and has to release the GIL. The table is keyed by class name, not
class, so `fix_stub.py` reads it without importing the extension. It adds
each sibling to the generated stub with the sync method's signature.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any, Final

import anyio.to_thread

from . import _native

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

#: Methods with no async sibling: these answer from the loaded view, or
#: return a `Transaction`, which has to stay on the thread that made it.
SYNC_ONLY: Final[dict[str, tuple[str, ...]]] = {
    "ReadonlyRepo": (
        "bookmarks",
        "get_bookmark",
        "get_tag",
        "git_head",
        "git_remote_urls",
        "git_remotes",
        "git_remotes_with_url",
        "remote_bookmarks",
        "remote_tags",
        "remote_views",
        "start_transaction",
        "tags",
        "view",
    ),
    "Commit": (),
    "Workspace": (),
}


def _to_thread(
    func: Callable[..., Any], cls: type, name: str
) -> Callable[..., Coroutine[Any, Any, Any]]:
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await anyio.to_thread.run_sync(functools.partial(func, *args, **kwargs))

    wrapper.__name__ = f"{name}_async"
    wrapper.__qualname__ = f"{cls.__name__}.{name}_async"
    wrapper.__doc__ = f"Async sibling of `{cls.__name__}.{name}()`, run in a worker thread."
    return wrapper


def _install() -> None:
    for cls_name, sync_only in SYNC_ONLY.items():
        cls = getattr(_native, cls_name)
        for name, member in list(vars(cls).items()):
            func = getattr(cls, name)
            if name.startswith("_") or name in sync_only or not callable(func):
                continue
            sibling = _to_thread(func, cls, name)
            setattr(cls, f"{name}_async",
                    staticmethod(sibling) if isinstance(member, staticmethod) else sibling)


_install()
