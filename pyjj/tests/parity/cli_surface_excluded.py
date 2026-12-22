"""Parts of jj's argument surface pyjj-cli does not intend to accept.

Everything here is a decision, not a gap, so each entry carries the
reason. `cli_surface` subtracts these before it reports, and the test
asserts every entry still corresponds to something jj actually has --
an exclusion for a flag jj dropped is stale, and stale exclusions are
how a coverage ledger rots.

The bar for an entry is that implementing it would mean pretending:
either the behaviour cannot exist here (no built-in TUI), or accepting the flag silently would make
pyjj-cli disagree with jj while looking like it agreed.

"Not implemented yet" is NOT a reason. Those stay in the baseline,
where they are counted.
"""

# Whole subcommands.
EXCLUDED_COMMANDS = {
    "gerrit upload": (
        "Uploads a change to a Gerrit server. There is no server to talk "
        "to in the parity harness, and no way to compare the result "
        "against jj without one, so the command has no testable "
        "behaviour here. The parity suite excludes `gerrit` for the same "
        "reason."
    ),
}

# {subcommand: {flag: reason}}. The root command is "".
EXCLUDED_FLAGS: dict[str, dict[str, str]] = {}

# Flags that are interactive by nature: they hand control to a TUI jj
# builds in and pyjj-cli does not have. Listed per command so a future
# built-in editor can remove them one at a time.
_INTERACTIVE = (
    "Opens jj's built-in diff editor. pyjj-cli has no built-in editor "
    "and takes `--tool` instead, so accepting `-i` would either do "
    "nothing or silently pick a different editor than jj would. The "
    "parity harness cannot drive a TUI either -- its editor-based "
    "scenarios all script an external tool."
)
for _command in ("absorb", "commit", "split", "squash", "restore"):
    EXCLUDED_FLAGS.setdefault(_command, {})
    EXCLUDED_FLAGS[_command]["-i"] = "See --interactive."
    EXCLUDED_FLAGS[_command]["--interactive"] = _INTERACTIVE
del _command


#: Value names that differ from jj's on purpose: `{subcommand: {flag:
#: reason}}`. clap makes jj's from the field name where nobody chose one.
_OPERATION_VALUE = (
    "jj prints the option's own name again. `OPERATION` says what to pass, "
    "and it is what makes the shell complete operation ids.")
EXCLUDED_VALUES: dict[str, dict[str, str]] = {
    "": dict.fromkeys(("--at-operation", "--at-op"), _OPERATION_VALUE),
    "operation diff": dict.fromkeys(("-f", "--from", "-t", "--to"), _OPERATION_VALUE),
}


def excluded_flags(command: str) -> set[str]:
    return set(EXCLUDED_FLAGS.get(command, {}))


def reasons() -> dict[str, dict[str, str]]:
    """Everything excluded, for the report and for staleness checking."""
    return {"commands": EXCLUDED_COMMANDS, "flags": EXCLUDED_FLAGS}
