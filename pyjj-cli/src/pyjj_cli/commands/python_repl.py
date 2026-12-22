"""`pyjj python`: run a script with pyjj importable.

The point is the environment, not the interpreter. pyjj is a native
extension with a closure of its own, so outside a Nix shell built for
it there is no `python3` that can `import pyjj` -- and an agent driving
this from a plain shell has no way to build one. The CLI carries that
closure already, so the CLI can lend it.

    pyjj python - <<'EOF'
    with repo.transaction("tidy up") as tx:
        tx.squash("@", into="@-")
    EOF

The script starts with `pyjj`, `pyjj_bindings` and `repo` already
bound: `repo` is open on the `-R` path unless `--no-repo` says
otherwise, and the two modules are there either way. Nothing to
import, and nothing to get wrong on the first line.

`repo` is a `pyjj.Repo` at the operation the command loaded, with no
snapshot: a script that only reads writes no operation. A transaction
snapshots before it writes, and `repo.snapshot()` does it on request.
"""

from __future__ import annotations

import sys
import traceback
from typing import TYPE_CHECKING

from .common import (
    CommandError,
    ConfigFailure,
    _workspace_path,
    settings_for,
)

if TYPE_CHECKING:
    import argparse


def python_repl(args: argparse.Namespace) -> int:
    source = getattr(args, "file", None)
    script_args = list(getattr(args, "args", None) or [])

    if getattr(args, "source", None) is not None:
        text, name = args.source, "<pyjj python -c>"
    elif source in (None, "-"):
        text, name = sys.stdin.read(), "<pyjj python ->"
    else:
        try:
            with open(source, encoding="utf-8") as handle:
                text = handle.read()
        except OSError as e:
            raise CommandError(f"cannot read {source}: {e.strerror}", exit_code=2) from e
        name = source

    import pyjj_bindings

    import pyjj

    # Bound before anything can fail, and whatever `--no-repo` says: a
    # script that has to open with `import pyjj` first is a script an
    # agent gets wrong once per session for no reason.
    namespace: dict[str, object] = {
        "__name__": "__main__",
        "__file__": name,
        "pyjj": pyjj,
        "pyjj_bindings": pyjj_bindings,
        "repo": None,
    }
    if not getattr(args, "no_repo", False):
        try:
            # Not `pyjj.open()`: it cannot see `--config`/`--config-file`.
            settings = settings_for(args)
            workspace = pyjj.raw.Workspace.load(settings, _workspace_path(args))
            namespace["repo"] = pyjj.Repo.from_raw(workspace, settings)
        except ConfigFailure:
            raise
        except Exception as e:  # noqa: BLE001
            # Not fatal: a script may be about to `git init`, or may
            # only want the API. It says so rather than failing here.
            print(f"Warning: no repository opened: "
                  f"{getattr(e, 'message', e)}", file=sys.stderr)

    # argv reads as it would for `python script.py a b`, so a script
    # can take arguments without knowing it was run this way.
    saved, sys.argv = sys.argv, [name, *script_args]
    try:
        exec(compile(text, name, "exec"), namespace)  # noqa: S102
    except SystemExit as e:
        return int(e.code or 0)
    except CommandError:
        raise
    except (pyjj.JjError, pyjj.PyjjError, OSError):
        # The script is the user's, so the traceback is the answer.
        traceback.print_exc()
        return 1
    finally:
        sys.argv = saved
    return 0
