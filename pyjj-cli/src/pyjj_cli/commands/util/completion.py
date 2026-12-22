"""util subcommand: completion — print a shell completion script.

pyjj completes through argcomplete, not clap, so the script registers
`pyjj` with argcomplete's protocol. It is the same text `package.nix`
installs.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import CommandError

if TYPE_CHECKING:
    import argparse

# jj's shell names, mapped to argcomplete's. argcomplete has no elvish
# or nushell support.
_SHELLS = {"bash": "bash", "zsh": "zsh", "fish": "fish",
           "power-shell": "powershell"}


def util_completion(args: argparse.Namespace) -> int:
    import argcomplete

    shell = args.shell
    if shell not in _SHELLS:
        raise CommandError(f"pyjj cannot generate {shell} completions; "
                           f"argcomplete supports {', '.join(sorted(_SHELLS))}")
    sys.stdout.write(argcomplete.shellcode(["pyjj"], shell=_SHELLS[shell]))
    return 0
