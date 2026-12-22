"""operation subcommand: op_integrate."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import _operation_args, read_repo, report_rebased_by_merge

if TYPE_CHECKING:
    import argparse


def op_integrate(args: argparse.Namespace) -> int:
    """`jj op integrate`: make an operation part of the operation log."""
    with read_repo(args, snapshot=False) as (settings, ws, repo):
        pyjj.lifecycle.refuse_read_only(settings)
        target = repo.resolve_operation(args.operation)
        rebased = ws.op_integrate(target, _operation_args())
    if rebased is not None:
        report_rebased_by_merge(rebased)
        print("The specified operation has been integrated with other existing "
              "operations.", file=sys.stderr)
    return 0
