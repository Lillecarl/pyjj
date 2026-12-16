"""Tests for the `pyjj templates` helper and `pyjj.templates.*` Jinja in log.

These tests drive the CLI as a subprocess, because the templates commands
shell out to `jj config`. `jj config set --repo` writes into the user's
config directory, not into the repo (see `_jj_config_get` in
`pyjj_cli.commands.common`), so every run needs its own HOME and
XDG_CONFIG_HOME. Without that the tests write to the developer's real
config.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import pyjj

from pyjj_cli.commands.templates.templates_set import _validate_template


@pytest.fixture
def cli(tmp_path_factory, workspace):
    """Run `pyjj` in the fixture workspace with an isolated config.

    HOME must sit outside the workspace. `jj config set --repo` writes
    under it, and anything written inside the workspace would show up as a
    working-copy change and force a re-snapshot on the next command.
    """
    home = tmp_path_factory.mktemp("home")
    (home / ".config").mkdir(parents=True)

    env = os.environ.copy()
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        JJ_USER="tester",
        JJ_EMAIL="tester@example.com",
        # _use_color() checks NO_COLOR first, so this wins over any
        # FORCE_COLOR the developer's shell exports.
        NO_COLOR="1",
    )
    # The commands shell out to `jj` from PATH. Use the pinned binary the
    # bindings were built against when the harness names one.
    pinned = os.environ.get("PYJJ_PARITY_JJ")
    if pinned:
        env["PATH"] = os.pathsep.join(
            [str(Path(pinned).parent), env.get("PATH", "")]
        )

    root = Path(workspace.workspace_root)

    def run(*args, **overrides):
        return subprocess.run(
            [sys.executable, "-m", "pyjj_cli", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            env={**env, **overrides},
        )

    return run


@pytest.fixture(autouse=True)
def _needs_jj():
    """Skip when no `jj` binary is reachable -- these tests shell out."""
    if not (os.environ.get("PYJJ_PARITY_JJ") or shutil.which("jj")):
        pytest.skip("no jj binary on PATH")


def test_validate_template_accepts_known_vars():
    ok, msg = _validate_template("{{ author_name }} -- {{ description }}")
    assert ok, msg


def test_log_template_names_empty_and_conflict(cli):
    """`empty` and `conflict` are in every other listing's context; a
    log template that named `empty` failed as undefined."""
    shown = cli("log", "-r", "@", "--no-graph",
                "-T", "{{ empty }} {{ conflict }}")
    assert shown.returncode == 0, shown.stderr
    assert shown.stdout.strip() == "True False"
    ok, msg = _validate_template("{{ empty }} {{ conflict }}")
    assert ok, msg


@pytest.mark.parametrize("argv", [
    ["log", "-r", "@", "--no-graph"],
    ["op", "log", "--no-graph", "--limit", "1"],
    ["tag", "list"],
    ["bookmark", "list"],
    ["workspace", "list"],
    ["file", "list"],
    ["config", "list", "user.name"],
])
def test_an_undefined_template_name_is_one_error_line(cli, argv):
    """Every templated listing reports an undefined name as jj reports a
    template error: one line and exit 1, never a traceback."""
    (Path(cli("root").stdout.strip()) / "f.txt").write_text("f\n")
    assert cli("tag", "set", "v1", "-r", "@").returncode == 0
    assert cli("bookmark", "create", "b1", "-r", "@").returncode == 0
    shown = cli(*argv, "-T", "{{ nosuch }}")
    assert shown.returncode == 1, shown.stderr
    assert "Traceback" not in shown.stderr
    assert "Error: template render failed: 'nosuch' is undefined" in shown.stderr


def test_validate_template_rejects_unknown():
    ok, msg = _validate_template("{{ unknown_var }}")
    assert not ok
    assert "unknown_var" in msg


def test_templates_set_get_list_unset_repo(cli):
    result = cli("templates", "set", "--repo", "log", "hello {{ author_name }}")
    assert result.returncode == 0, result.stderr
    assert "pyjj.templates.log" in result.stdout

    result = cli("templates", "get", "log")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "hello {{ author_name }}\n"

    result = cli("templates", "list", "--repo")
    assert result.returncode == 0, result.stderr
    assert "pyjj.templates.log" in result.stdout

    # `set` validates before it writes.
    result = cli("templates", "set", "--repo", "bad", "hi {{ unknown }}")
    assert result.returncode != 0
    assert "unknown" in result.stderr.lower()
    assert cli("templates", "get", "bad").returncode != 0

    result = cli("templates", "unset", "--repo", "log")
    assert result.returncode == 0, result.stderr
    assert cli("templates", "get", "log").returncode != 0


def test_templates_get_reads_repo_config(cli):
    """The point of `_jj_config_get`: UserSettings cannot see repo config."""
    assert cli("templates", "set", "--repo", "fromrepo", "x {{ description }}").returncode == 0
    result = cli("templates", "get", "fromrepo")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "x {{ description }}\n"


def test_templates_set_keeps_value_verbatim(cli):
    """Values are stored as TOML but must come back unquoted and intact."""
    value = "{{ author_name }} 'quoted' \"double\" | {{ description }}"
    assert cli("templates", "set", "--repo", "quoting", value).returncode == 0
    result = cli("templates", "get", "quoting")
    assert result.returncode == 0, result.stderr
    assert result.stdout == value + "\n"


def test_templates_edit_with_editor(cli):
    assert cli("templates", "set", "--repo", "editme", "original {{ description }}").returncode == 0

    # An editor that rewrites the file in place.
    result = cli(
        "templates", "edit", "--repo", "editme",
        JJ_EDITOR="sed -i s/original/edited/",
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "Updated" in result.stdout

    result = cli("templates", "get", "editme")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "edited {{ description }}\n"


def test_templates_edit_empty_aborts(cli):
    assert cli("templates", "set", "--repo", "emptytest", "keep {{ description }}").returncode == 0

    result = cli(
        "templates", "edit", "--repo", "emptytest", JJ_EDITOR="truncate -s 0"
    )
    assert result.returncode != 0
    assert "empty" in result.stderr.lower()

    # The stored value must survive an aborted edit.
    result = cli("templates", "get", "emptytest")
    assert result.stdout == "keep {{ description }}\n"


def test_log_uses_pyjj_templates_log(cli):
    """With no -T, `log` picks up `pyjj.templates.log` from repo config."""
    plain = cli("log", "-n", "1")
    assert plain.returncode == 0, plain.stderr

    assert cli(
        "templates", "set", "--repo", "log", "TPL {{ author_name }}|{{ subject }}"
    ).returncode == 0

    result = cli("log", "-n", "1")
    assert result.returncode == 0, result.stderr
    # The `workspace` fixture builds the repo with `load_config=False`, so
    # the commit has no author name and no description.
    assert "TPL |(no description set)" in result.stdout
    assert result.stdout != plain.stdout


def test_log_named_template_via_dash_t(cli):
    assert cli("templates", "set", "--repo", "mycool", "COOL {{ commit_id_short_raw }}").returncode == 0

    result = cli("log", "-n", "1", "-T", "mycool")
    assert result.returncode == 0, result.stderr
    assert "COOL " in result.stdout
    # `commit_id_short_raw` is the first 8 hex characters of the commit id.
    marker = result.stdout.split("COOL ", 1)[1][:8]
    assert len(marker) == 8
    assert all(c in "0123456789abcdef" for c in marker), marker


def test_log_unknown_named_template_is_refused(cli):
    """A bare name with no matching config is jj's template language,
    which Jinja would print as literal text (#42)."""
    result = cli("log", "-n", "1", "-T", "nosuchtemplate")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: -T takes a Jinja template, and `nosuchtemplate` is jj's template "
        "language; it would print as literal text.\n"
        "Hint: Put fields in braces, as in `{{ nosuchtemplate }}`.\n")


def test_log_refuses_a_template_in_jjs_language(cli):
    template = 'change_id.short() ++ " " ++ description'
    result = cli("log", "-n", "1", "-T", template)
    assert result.returncode == 1
    assert "Hint: Put fields in braces, as in `{{ change_id_short }} {{ description }}`" in result.stderr


def test_log_keeps_literal_text_as_text(cli):
    """pyjj takes plain text where jj would not; it is no jj syntax."""
    result = cli("log", "-n", "1", "--no-graph", "-T", "row\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "row\n"


def test_log_template_builtin_and_custom(cli):
    result = cli("log", "-n", "1", "-T", "builtin_log_oneline")
    assert result.returncode == 0, result.stderr

    result = cli("log", "-n", "1", "-T", "{{ author_email }}")
    assert result.returncode == 0, result.stderr


def test_log_template_prints_only_what_it_asks_for(cli):
    """A template is the whole row, like `jj log -T`.

    `log` used to append a description row whenever the template text did
    not contain the substring "description", which guessed wrong both ways.

    The two spaces after the glyph are jj's: it puts one lane every two
    characters and leaves two before the text.
    """
    result = cli("log", "-n", "1", "-T", "{{ 'MARKER' }}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["@  MARKER"]

    # The old heuristic keyed on the literal word, so static text suppressed
    # the row that a template without the word still got.
    result = cli("log", "-n", "1", "-T", "a description of nothing")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["@  a description of nothing"]


def test_log_builtin_compact_puts_description_on_its_own_row(cli):
    """`jj log -T builtin_log_compact` is two rows; ours matches."""
    result = cli("log", "-n", "1", "-T", "builtin_log_compact")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 2
    assert "(no description set)" not in lines[0]
    assert lines[1].endswith("(no description set)")


def test_log_builtin_full_description_shows_the_body(cli):
    """The compact builtin shows the subject; the full one, the body."""
    assert cli("describe", "-m", "subject line", "-m", "body paragraph").returncode == 0

    compact = cli("log", "-n", "1", "-T", "builtin_log_compact")
    assert compact.returncode == 0, compact.stderr
    assert "body paragraph" not in compact.stdout
    assert compact.stdout.splitlines()[1].endswith("subject line")

    full = cli("log", "-n", "1", "-T", "builtin_log_compact_full_description")
    assert full.returncode == 0, full.stderr
    assert "subject line" in full.stdout
    assert "body paragraph" in full.stdout


def test_description_is_the_whole_message_as_in_jj(cli):
    """`{{ description }}` is jj's `description` keyword: the message as
    stored, so reading it and describing with it again changes nothing.
    `{{ subject }}` is its first line."""
    message = "subject line\n\nbody paragraph\n\nTrailer: value\n"
    assert cli("describe", "-m", message).returncode == 0

    read = cli("log", "-r", "@", "--no-graph", "-T", "{{ description }}")
    assert read.returncode == 0, read.stderr
    assert read.stdout == message
    assert cli("describe", "-m", read.stdout).returncode == 0
    again = cli("log", "-r", "@", "--no-graph", "-T", "{{ description }}")
    assert again.stdout == message

    subject = cli("log", "-r", "@", "--no-graph", "-T", "{{ subject }}")
    assert subject.stdout == "subject line\n"


def test_log_template_rejects_unknown_variable(cli):
    """StrictUndefined makes a bad template fail loudly, not render empty."""
    result = cli("log", "-n", "1", "-T", "{{ nope_not_a_var }}")
    assert result.returncode != 0
    assert "nope_not_a_var" in result.stderr


def test_evolog_template_names_conflict(cli, workspace, repo, settings):
    """`evolog`'s Jinja context names `conflict`, like `log`'s does.

    It was the one listing context without it: `log` and the shared
    `_commit_context` both carry `conflict`, so a template using it
    rendered under `log` and failed under `evolog` with StrictUndefined.
    Both versions here stay conflicted (a describe rewrites metadata,
    not the tree), so both rows render True.
    """
    root = Path(workspace.workspace_root)
    (root / "a.txt").write_text("line1\nline2\nline3\n")
    repo, _ = workspace.snapshot(settings)
    base = repo.resolve_single(settings, "@")

    sides = []
    for content in ("line1\nSIDE1\nline3\n", "line1\nSIDE2\nline3\n"):
        tx = repo.start_transaction(settings)
        seed = tx.new_commit(settings, [base.id])
        seed.set_description("side seed")
        side_seed = seed.write(repo)
        tx.set_wc_commit("default", side_seed.id)
        tx.rebase_descendants()
        repo = tx.commit("advance to side")
        workspace.check_out(repo, side_seed)
        (root / "a.txt").write_text(content)
        repo, _ = workspace.snapshot(settings)
        sides.append(repo.resolve_single(settings, "@"))

    tx = repo.start_transaction(settings)
    merge_builder = tx.new_commit(settings, [s.id for s in sides])
    merge_builder.set_description("merge")
    merged = merge_builder.write(repo)
    tx.set_wc_commit("default", merged.id)
    tx.rebase_descendants()
    repo = tx.commit("create merge conflict")
    assert merged.has_conflict

    tx = repo.start_transaction(settings)
    v2 = tx.rewrite_commit(settings, repo.resolve_single(settings, "@"))
    v2.set_description("merge v2")
    rewritten = v2.write(repo)
    tx.rebase_descendants()
    repo = tx.commit("describe the merge")
    # The merge was never checked out, so the disk still holds side2's
    # text: without this the CLI's load-time snapshot would resolve the
    # conflict from the stale files and add a third, non-conflicted
    # version (correct behavior, wrong test).
    workspace.check_out(repo, rewritten)

    result = cli("evolog", "--no-graph", "-T", "{{conflict}}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["True", "True"]
