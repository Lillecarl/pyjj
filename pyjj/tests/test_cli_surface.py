"""The CLI coverage matrix, measured rather than maintained by hand.

`jj util markdown-help` prints clap's whole tree, so the list of
subcommands and flags jj accepts comes straight from the binary under
test. pyjj-cli's own `argparse` tree gives the other side. The
difference is checked against a recorded baseline.

The baseline is exact: adding a flag jj has turns this red until the baseline is
regenerated, and so does losing one. That is the point -- the file is a
ledger of what is not covered yet, and it only shrinks on purpose.

Regenerate with:

    nix run --file . tests -- -k test_no_new_gaps --write-surface-baseline
"""

import json
from pathlib import Path

import pytest

from cli_surface_excluded import EXCLUDED_VALUES
from parity import cli_surface

BASELINE = Path(__file__).parent / "parity" / "cli_surface_baseline.json"


@pytest.fixture(scope="module")
def measured():
    return cli_surface.compare()


def test_no_new_gaps(measured, pytestconfig):
    """Every difference between the two CLIs is one the baseline knows.

    A failure here means either that pyjj-cli lost coverage, or that jj
    grew a flag -- both worth a look before the baseline moves.
    """
    if pytestconfig.getoption("--write-surface-baseline"):
        expected = json.loads(BASELINE.read_text())
        grown_commands = sorted(
            set(measured["missing_commands"]) - set(expected["missing_commands"]))
        grown_flags = {
            name: sorted(set(measured["missing_flags"].get(name, []))
                         - set(expected["missing_flags"].get(name, [])))
            for name in measured["missing_flags"]
        }
        grown_flags = {k: v for k, v in grown_flags.items() if v}
        # "Only shrinks on purpose" is enforced, not just hoped for: a
        # rewrite that adds gaps is a regression (or a jj that grew),
        # and passes only with an explicit `--accept-growth`.
        if (grown_commands or grown_flags) and not pytestconfig.getoption(
                "--accept-growth"):
            pytest.fail(
                "baseline rewrite would add gaps "
                f"(commands: {grown_commands}, flags: {grown_flags}); "
                "pass --accept-growth to take them on purpose")
        BASELINE.write_text(json.dumps(measured, indent=2, sort_keys=True) + "\n")
        pytest.skip(f"baseline rewritten: {BASELINE}")
    expected = json.loads(BASELINE.read_text())
    assert measured == expected, (
        "the CLI surface moved; regenerate the baseline once you have "
        "read the diff (see this module's docstring)"
    )


def test_the_measurement_itself_works(measured):
    """A parser that silently found nothing would make the baseline
    vacuous, so pin the shape of what it reads."""
    jj = cli_surface.jj_surface()
    assert len(jj) > 100, "markdown-help should list every subcommand"
    # A command whose flags are stable and well known, as a canary for
    # the code-span reading: short form, long form and an alias.
    assert {"-r", "--revision", "-A", "--insert-after", "--after"} <= jj["split"]
    assert "" in jj, "the root command carries the global flags"
    assert "--at-operation" in jj[""]


def test_no_stale_exclusions():
    """Every documented exclusion still names something jj has.

    An exclusion outlives the flag it excuses if nobody checks, and the
    ledger then quietly under-reports.
    """
    assert cli_surface.stale_exclusions() == []


def test_an_argument_names_its_value_as_jj_does():
    """`git push --help` once said `--named NAME@REV` where the parser
    takes `NAME=REVISION`. jj's help is the second opinion, and an
    exclusion that no longer differs is stale."""
    wrong = {(command, flag): names
             for command, flags in cli_surface.wrong_values().items()
             for flag, names in flags.items()}
    excluded = {(command, flag) for command, flags in EXCLUDED_VALUES.items() for flag in flags}
    assert {key: names for key, names in wrong.items() if key not in excluded} == {}
    assert excluded <= set(wrong)
    assert cli_surface.jj_values()["split"]["-r"] == "REVSET", "the reading itself works"


def test_pyjj_surface_covers_its_own_commands():
    """The `argparse` walk must descend into subcommand groups, or the
    comparison would report every nested command as missing."""
    py = cli_surface.pyjj_surface()
    assert "bookmark set" in py
    assert "git remote add" in py
    assert {"-r", "--revision"} <= py["split"]
