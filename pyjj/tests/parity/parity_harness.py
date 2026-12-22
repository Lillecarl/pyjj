"""Differential-testing harness: run identical scenarios through the real
`jj` CLI and through pyjj, each in its own fresh repository, then compare
the resulting repo states.

The whole suite rests on an empirically validated determinism contract.
Two independent repositories end up bit-identical -- down to change ids,
commit ids and bookmarks -- when:

- identity is pinned (`JJ_USER`/`JJ_EMAIL`),
- commit and operation timestamps are pinned (`JJ_TIMESTAMP`/
  `JJ_OP_TIMESTAMP`, both tools map these onto `debug.*-timestamp`
  config),
- machine config is suppressed by pointing `HOME`/`XDG_CONFIG_HOME` at a
  shared empty scratch dir (a real user config with e.g. GPG signing
  would otherwise leak non-deterministic signatures into commit ids),
- change-id minting randomness is seeded per *logical step* via
  `JJ_RANDOMNESS_SEED`. The seed restarts per process, so a fixed global
  seed would mint colliding change ids; instead every logical operation
  gets its own derived seed. `jj` is process-per-command by nature, so
  the pyjj side runs one fresh interpreter per operation too -- that
  keeps the two RNG streams aligned.

State extraction is uniform: the same `jj` binary reads BOTH repositories
afterwards. A mismatch therefore means the repos really diverged, never
that two extractors disagreed.

Only steps that invoke a tool consume a step index; plain working-copy
file writes do not (they draw no randomness).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DRIVER = Path(__file__).with_name("driver.py")
EDITOR = Path(__file__).with_name("editor.py")
DIFF_TOOL = Path(__file__).with_name("diff_tool.py")
MERGE_TOOL = Path(__file__).with_name("merge_tool.py")


def _install_script(path: Path, source: Path) -> None:
    """Install one scripted tool: the Python source beside a `/bin/sh`
    shim that execs it with this interpreter's absolute path.

    The sources carry `#!/usr/bin/env python3` shebangs, which work
    wherever `/usr/bin/env` exists -- but the Nix sandbox has no
    `/usr/bin/env`, so executing them there fails with ENOENT. The shim
    needs only `/bin/sh` (which the sandbox guarantees) and names the
    running interpreter outright, so no `PATH` lookup happens at all.
    """
    path.with_suffix(".py").write_bytes(source.read_bytes())
    path.write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" "{path.with_suffix(".py")}" "$@"\n'
    )
    path.chmod(0o755)

PIN_USER = "Alice"
PIN_EMAIL = "alice@example.com"
PIN_TIME = "2001-02-03T04:05:06+00:00"
# jj renders a timestamp in the offset in force *at run time*, not the
# one the commit carries, so an unpinned suite reads differently in
# summer and winter. The value is deliberately neither zero nor any
# offset this machine uses: a side that ignored the pin and fell back to
# UTC or to machine-local would still pass a zero pin.
PIN_TZ_OFFSET = "330"
SEED_BASE = 1000

_OPERATION_ID = re.compile(r"\b[0-9a-f]{12,128}\b")
_NAMES_OPERATION = re.compile(r"\boperations?\b|\bop\b", re.IGNORECASE)


#: Both sides mint the same config id, from the same seed under one HOME,
#: so whichever writes a repo config second is taken for a copy.
_COPIED_REPO = re.compile("Warning: Your repo appears to have been copied from ")


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a directory, sharing extents where the filesystem can.

    `cp --reflink=auto` is a copy-on-write clone on btrfs and xfs and a
    plain copy everywhere else, so this is fast where it can be and
    correct where it cannot. `cp` is used rather than `shutil.copytree`
    because Python has no portable reflink call.
    """
    result = subprocess.run(
        ["cp", "-a", "--reflink=auto", str(src), str(dst)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:  # pragma: no cover - fallback path
        shutil.copytree(src, dst, symlinks=True)


def make_bare_remote(base: Path) -> Path:
    """Create a bare git remote with a single branch 'main' seeded with one commit."""
    remote_dir = base / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote_dir)], check=True, capture_output=True)
    seed_dir = base / "seed"
    subprocess.run(["git", "init", "-b", "main", str(seed_dir)], check=True, capture_output=True)
    (seed_dir / "file.txt").write_text("hello\n")
    # The seed commit's hash has to be the same on every run and on
    # every machine, or the corpus goldens that name it would be
    # rewritten each capture. Two things decide that. Git takes the
    # timestamp from the environment, so it is pinned to the same
    # instant as everything else here. And a machine configured to sign
    # commits would embed a signature -- which carries its own clock --
    # so signing is turned off explicitly rather than inherited.
    env = {
        **os.environ,
        "GIT_EDITOR": "true",
        "EDITOR": "true",
        "GIT_AUTHOR_DATE": PIN_TIME,
        "GIT_COMMITTER_DATE": PIN_TIME,
    }
    subprocess.run(
        ["git", "-c", "user.email=a@b.c", "-c", "user.name=A",
         "-c", "tag.gpgsign=false", "-c", "commit.gpgsign=false", "add", "file.txt"],
        cwd=str(seed_dir), check=True, capture_output=True, env=env,
    )
    subprocess.run(
        ["git", "-c", "user.email=a@b.c", "-c", "user.name=A",
         "-c", "tag.gpgsign=false", "-c", "commit.gpgsign=false", "commit", "-m", "seed"],
        cwd=str(seed_dir), check=True, capture_output=True, env=env,
    )
    subprocess.run(["git", "push", str(remote_dir), "main"], cwd=str(seed_dir), check=True, capture_output=True, env=env)
    return remote_dir


def refuse_traceback(argv: list[str], stderr: str) -> None:
    """A crash exits 1, as a refusal does, so an exit code cannot tell
    them apart. A script the command ran may crash; pyjj's own frames
    are in `pyjj_cli`."""
    _, _, frames = stderr.partition("Traceback (most recent call last)")
    assert "/pyjj_cli/" not in frames, f"{argv} crashed:\n{stderr}"


class RepoPair:
    """One scenario's worth of parallel repos: `cli/repo` driven by the jj
    binary, `py/repo` driven by pyjj through driver.py subprocesses."""

    def __init__(self, root: Path, jj_bin: str | None = None):
        self.root = root
        self.jj_bin = jj_bin or os.environ.get("PYJJ_PARITY_JJ") or "jj"
        self.cli_repo = root / "cli" / "repo"
        self.py_repo = root / "py" / "repo"
        self.home = root / "home"
        # The scripted editor lives in the pair dir (never chmod files in
        # the source tree); both CLIs find it via $EDITOR.
        self.editor_bin = root / "bin" / "parity-editor"
        self.editor_bin.parent.mkdir(parents=True, exist_ok=True)
        _install_script(self.editor_bin, EDITOR)
        self.diff_tool_bin = root / "bin" / "parity-diff-tool"
        _install_script(self.diff_tool_bin, DIFF_TOOL)
        self.merge_tool_bin = root / "bin" / "parity-merge-tool"
        _install_script(self.merge_tool_bin, MERGE_TOOL)
        # Scratch-home jj config, loaded identically by both sides
        # (load_config=True): registers the scripted diff tool (the
        # dir-based edit protocol split/diffedit use) and two scripted
        # 3-way merge tools sharing one program -- `parity-merge` runs in
        # marker mode ($output pre-populated with the materialized
        # conflict), `parity-write` verbatim ($output starts empty and
        # its final bytes are taken as fully resolved). `program` carries
        # the executable path; jj substitutes $left/$right/$base/$output.
        config_dir = self.home / ".config" / "jj"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "config.toml").write_text(
            "[merge-tools.parity-diff]\n"
            f'program = "{self.diff_tool_bin}"\n'
            'edit-args = ["--edit", "$left", "$right"]\n'
            "\n"
            # The same program, registered again for the other protocol:
            # `jj diff --tool` prints a diff rather than editing one, and
            # jj refuses a tool that has no `diff-args` for that job.
            "[merge-tools.parity-format]\n"
            f'program = "{self.diff_tool_bin}"\n'
            'diff-args = ["--format", "$left", "$right"]\n'
            "\n"
            "[merge-tools.parity-merge]\n"
            f'program = "{self.merge_tool_bin}"\n'
            'merge-args = ["--marker", "$base", "$left", "$right", "$output", "$path"]\n'
            "merge-tool-edits-conflict-markers = true\n"
            "\n"
            "[merge-tools.parity-write]\n"
            f'program = "{self.merge_tool_bin}"\n'
            'merge-args = ["--verbatim", "$base", "$left", "$right", "$output"]\n'
        )
        # jj creates missing intermediate dirs on init; pyjj requires the
        # destination to exist, so create both up front (empty is fine).
        self.cli_repo.mkdir(parents=True)
        self.py_repo.mkdir(parents=True)
        (self.home / ".config").mkdir(parents=True, exist_ok=True)
        self._step = 0
        self._last_stderr = ""
        self._last_stdout = ""
        #: Both sides' stderr from the last `op`, jj's first.
        self.stderr: tuple[str, str] = ("", "")
        #: Both sides' stdout from the last `op`, jj's first.
        self.stdout: tuple[str, str] = ("", "")

    def add_config(self, toml: str) -> None:
        """Add to the scratch-home jj config both sides load.

        A setting a scenario needs -- `git.private-commits`, say -- has
        nowhere else to live: `.jj/repo/config.toml` does not exist, and
        the user's own config is deliberately out of reach.
        """
        path = self.home / ".config" / "jj" / "config.toml"
        path.write_text(path.read_text() + "\n" + toml + "\n")

    def _env(self, *, bump: bool) -> dict[str, str]:
        if bump:
            self._step += 1
        # Inherit the parent environment (the dev-shell vars the editable
        # installs need), then layer the determinism pins on top and point
        # HOME at the scratch dir so no real user config leaks in. The
        # caller's environment is never mutated: strip `JJ_*` from a copy.
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("JJ_")}
        env.update(
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.home / ".config"),
                "JJ_USER": PIN_USER,
                "JJ_EMAIL": PIN_EMAIL,
                "JJ_TIMESTAMP": PIN_TIME,
                "JJ_OP_TIMESTAMP": PIN_TIME,
                "JJ_TZ_OFFSET_MINS": PIN_TZ_OFFSET,
                "JJ_RANDOMNESS_SEED": str(SEED_BASE + self._step),
                "EDITOR": str(self.editor_bin),
                "VISUAL": str(self.editor_bin),
            }
        )
        # Real jj resolves the editor as ui.editor -> JJ_EDITOR -> VISUAL
        # -> EDITOR; pin every layer so a stray host setting can't win.
        env.pop("JJ_EDITOR", None)
        return env

    def _run(self, argv: list[str], env: dict[str, str],
             stdin: str | None = None, cwd: Path | None = None,
             editor_spec: dict | None = None,
             diff_spec: dict | None = None,
             merge_spec: dict | None = None,
             may_fail: bool = False) -> int:
        if editor_spec is not None:
            env["PARITY_EDITOR_SPEC"] = json.dumps(editor_spec)
        if diff_spec is not None:
            env["PARITY_DIFF_SPEC"] = json.dumps(diff_spec)
        if merge_spec is not None:
            env["PARITY_MERGE_SPEC"] = json.dumps(merge_spec)
        proc = subprocess.run(
            argv,
            env=env,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            text=True,
            cwd=str(cwd) if cwd else None,
        )
        env.pop("PARITY_EDITOR_SPEC", None)
        env.pop("PARITY_DIFF_SPEC", None)
        env.pop("PARITY_MERGE_SPEC", None)
        self._last_stderr = proc.stderr
        self._last_stdout = proc.stdout
        refuse_traceback(argv, proc.stderr)
        if proc.returncode != 0 and not may_fail:
            raise AssertionError(
                f"command failed ({proc.returncode}): {argv}\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc.returncode

    # -- templating ---------------------------------------------------
    #
    # Building a scenario's starting state costs two CLI runs per step,
    # and the common `chain` prefix is five steps: ~3.7s per test, on a
    # suite where 164 tests start from it. Building it once and copying
    # the result costs ~34ms, because /tmp is btrfs and `cp --reflink`
    # shares the extents rather than reading and writing them.
    #
    # Only the two repository trees are copied. `home/` holds a jj config
    # naming the scripted tools by ABSOLUTE path, and `bin/` holds the
    # tools themselves, so both have to be rebuilt per test -- which
    # `__init__` already does without spawning anything.

    def save_template(self, dest: Path) -> int:
        """Copy both repositories into `dest`. Returns the step counter,
        which the restoring pair has to resume from so the two sides keep
        drawing the same `JJ_RANDOMNESS_SEED` sequence."""
        dest.mkdir(parents=True, exist_ok=True)
        for side in ("cli", "py"):
            _copy_tree(self.root / side, dest / side)
        return self._step

    def load_template(self, src: Path, step: int) -> None:
        """Replace both repositories with a copy of `src`."""
        for side in ("cli", "py"):
            shutil.rmtree(self.root / side, ignore_errors=True)
            _copy_tree(src / side, self.root / side)
        self._step = step

    def outputs(self, argv: list[str]) -> tuple[str, str]:
        """Runs a READ-ONLY argv on both sides and returns both stdouts.

        `assert_output` is the usual tool. This is for the handful of
        commands whose output *should* differ: `jj root` prints the
        workspace root, and the two workspaces are at different paths by
        construction. A test then asserts each side against its own
        repository rather than against the other.
        """
        cli, py = self._both(argv, check=True)
        return cli.stdout, py.stdout

    def outputs_asymmetric(self, jj_argv: list[str], py_argv: list[str]) -> tuple[str, str]:
        """Both stdouts when the two sides need different argv.

        Templates are the case this exists for: jj has a template
        language of its own and pyjj-cli uses Jinja, so a request for
        the same output is spelled differently on each side. Everything
        else in the suite shares one argv on purpose, and should.
        """
        cli, _ = self._both(jj_argv, check=True, side="cli")
        _, py = self._both(py_argv, check=True, side="py")
        return cli.stdout, py.stdout

    def _both(self, argv: list[str], *, check: bool, side: str | None = None):
        """Runs one read-only argv on each side and returns both results.

        `side` runs only that one, for the asymmetric case; the other
        result is a stand-in that is never read.

        `--ignore-working-copy` is passed for the reason `_extract_repo`
        gives: reading must not snapshot, or the act of looking could
        hide a missing snapshot on the pyjj side.
        """
        env = self._env(bump=False)
        common = ["--no-pager", "--ignore-working-copy", *argv]
        blank = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        cli = blank if side == "py" else subprocess.run(
            [self.jj_bin, "-R", str(self.cli_repo), *common],
            env=env, capture_output=True, text=True, cwd=str(self.cli_repo),
            stdin=subprocess.DEVNULL,
        )
        py = blank if side == "cli" else subprocess.run(
            [sys.executable, str(DRIVER), str(self.py_repo), *common],
            env=env, capture_output=True, text=True, cwd=str(self.py_repo),
            stdin=subprocess.DEVNULL,
        )
        refuse_traceback(argv, py.stderr)
        if check:
            for name, proc in (("jj", cli), ("pyjj", py)):
                if proc.returncode != 0:
                    raise AssertionError(
                        f"{name} failed ({proc.returncode}) on {argv}\n"
                        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
                    )
        return cli, py

    def assert_output(self, argv: list[str], *, may_fail: bool = False) -> str:
        """Run a READ-ONLY argv on both sides and compare stdout verbatim.

        `assert_parity()` compares repository state, which says nothing
        about what a command printed -- and for a command that writes
        nothing, `log`, `diff`, `show` and the rest, it says nothing at
        all. This is the other half.

        Verbatim is the right bar here: the two repos are bit-identical
        down to commit ids by the time this runs, and both commands run
        with the repo as cwd, so every id, path and column should match.
        A difference is a real difference.

        `--ignore-working-copy` is passed for the reason `_extract_repo`
        gives: reading must not snapshot, or the act of looking could
        hide a missing snapshot on the pyjj side.
        """
        cli, py = self._both(argv, check=not may_fail)
        assert cli.returncode == py.returncode, (
            f"exit codes differ on {argv}: "
            f"jj={cli.returncode} pyjj={py.returncode}\n"
            f"jj stderr:\n{cli.stderr}\npyjj stderr:\n{py.stderr}"
        )
        if cli.stdout != py.stdout:
            diff = "\n".join(difflib.unified_diff(
                cli.stdout.splitlines(), py.stdout.splitlines(),
                fromfile="jj", tofile="pyjj", lineterm="",
            ))
            raise AssertionError(f"output differs on {argv}:\n{diff}")
        return cli.stdout

    # -- driving -----------------------------------------------------------

    def init(self) -> None:
        self.op(["git", "init", str(self.cli_repo)], py=["git", "init", str(self.py_repo)])

    def op(
        self,
        jj: list[str],
        py: list[str] | None = None,
        files: dict[str, bytes | None] | None = None,
        stdin: str | None = None,
        cli_files: dict[str, bytes | None] | None = None,
        py_files: dict[str, bytes | None] | None = None,
        editor_spec: dict | tuple[dict, dict] | None = None,
        diff_spec: dict | None = None,
        merge_spec: dict | None = None,
        may_fail: bool = False,
        cwd: str | None = None,
        any_exit: bool = False,
        stderr_differs: str = "",
    ) -> int | None:
        """Run one logical operation on both sides.

        `jj` args go to the binary verbatim (`-R <cli-repo>` is prepended
        automatically). `py` goes to the pyjj-cli driver against
        `<py-repo>`; when omitted, the SAME argv runs on both sides --
        which is the point: pyjj-cli must speak jj's argument dialect for
        parity to pass at all. `files` are written into BOTH working
        copies first (both CLIs pick them up via implicit snapshot);
        `cli_files`/`py_files` additionally write per-side bytes, for
        content that legitimately differs across repos (conflict-marker
        text embeds repo-local change ids). `stdin` is piped verbatim to
        both commands (--stdin scenarios). `editor_spec` arms the scripted
        $EDITOR for editor-based flows; a single dict goes to both sides,
        a (cli, py) tuple differentiates when the buffer embeds repo-local
        ids. `diff_spec` arms the scripted dir-based diff tool;
        `merge_spec` arms the scripted 3-way merge tool. `may_fail`
        accepts nonzero exits from BOTH sides (expected-failure flows like
        partial resolution); state comparison still applies. `cwd` names a
        directory under each working copy to run from, for the commands
        that answer differently depending on where they were invoked --
        `jj run --root` is the one that has no other way to be told
        apart. `any_exit` accepts whatever jj exits with, for a scenario
        that runs over many command lines. Both sides must exit with the
        same code and print the same stderr (`told`); `stderr_differs`
        gives the reason where they do not on purpose.
        """
        env = self._env(bump=True)
        self._write_files({**(files or {}), **(cli_files or {})}, self.cli_repo)
        self._write_files({**(files or {}), **(py_files or {})}, self.py_repo)
        cli_spec = py_spec = editor_spec
        if isinstance(editor_spec, tuple):
            cli_spec, py_spec = editor_spec
        rc = 0
        cli_rc = 0
        if jj:
            # `git init` and `git clone` must not carry `-R`: that flag makes
            # every other command search for an existing repo upward. Commands run with
            # their repo as CWD so relative FILESETS resolve identically.
            if jj[:2] in (["git", "init"], ["git", "clone"]):
                cli_rc = rc = self._run([self.jj_bin, *jj], env, stdin=stdin,
                                        cwd=self.cli_repo,
                                        editor_spec=cli_spec, may_fail=may_fail or any_exit)
            else:
                cli_rc = rc = self._run([self.jj_bin, "-R", str(self.cli_repo), *jj], env,
                                        stdin=stdin,
                                        cwd=self.cli_repo / cwd if cwd else self.cli_repo,
                                        editor_spec=cli_spec,
                                        diff_spec=diff_spec, merge_spec=merge_spec,
                                        may_fail=may_fail or any_exit)
            cli_stderr = self._last_stderr
            cli_stdout = self._last_stdout
        if jj or py:
            py_rc = self._run(
                [sys.executable, str(DRIVER), str(self.py_repo), *(py if py is not None else jj)],
                env,
                stdin=stdin,
                cwd=self.py_repo / cwd if cwd else self.py_repo,
                editor_spec=py_spec,
                diff_spec=diff_spec,
                merge_spec=merge_spec,
                may_fail=may_fail or any_exit,
            )
            self.stderr = (cli_stderr if jj else "", self._last_stderr)
            self.stdout = (cli_stdout if jj else "", self._last_stdout)
            if jj:
                self._compare_told(jj, (cli_rc, py_rc), stderr_differs)
            if may_fail and jj:
                # State comparison cannot tell "both refused" from "one
                # side succeeded without writing", and this return value
                # only carries the py side -- so a `may_fail` run where
                # real jj succeeded is a broken premise, failed here
                # rather than mistaken for agreement.
                assert cli_rc != 0, f"jj accepted {jj} with rc 0 under may_fail"
            return py_rc
        return rc

    def _compare_told(self, argv: list[str], codes: tuple[int, int],
                      differs: str) -> None:
        """Both sides must tell the user the same on stderr, and exit with
        the same code. State comparison cannot see either.

        A command line both refuse as wrong (exit code 2) compares by code
        alone: clap and argparse word it differently."""
        cli, py = (self.told(text) for text in self.stderr)
        if codes == (2, 2):
            cli = py = ""
        same = codes[0] == codes[1] and cli == py
        if log := os.environ.get("PYJJ_PARITY_STDERR_LOG"):
            # For working through many differences in one run.
            if not same and not differs:
                with open(log, "a") as out:
                    out.write(json.dumps([os.environ.get("PYTEST_CURRENT_TEST"),
                                          argv, codes, cli, py]) + "\n")
            return
        if differs:
            assert not same, f"{argv} tells the same on both sides; drop `stderr_differs`"
            return
        assert codes[0] == codes[1], (
            f"exit codes differ on {argv}: jj={codes[0]} pyjj={codes[1]}\n"
            f"jj stderr:\n{cli}\npyjj stderr:\n{py}")
        if cli != py:
            diff = "\n".join(difflib.unified_diff(
                cli.splitlines(), py.splitlines(),
                fromfile="jj", tofile="pyjj", lineterm=""))
            raise AssertionError(f"stderr differs on {argv}:\n{diff or (cli, py)}")

    def told(self, text: str) -> str:
        """`text` without what differs between the sides by construction:
        the paths, the program's name, and the ids of operations, which
        hash the recorded command line."""
        for side in ("cli", "py"):
            text = text.replace(str(self.root / side), "<SIDE>")
        text = re.sub(r"(?<=[`'])jj |(?m:(?<=^  )jj )", "pyjj ", text)
        # The sides of a conflict come in the order of the operations that
        # made it, and those ids differ.
        text = re.sub("(?<=select single revision from: ).*",
                      lambda ids: ", ".join(sorted(ids[0].split(", "))), text)
        return "\n".join(
            _OPERATION_ID.sub("<OP>", line) if _NAMES_OPERATION.search(line) else line
            for line in text.splitlines() if not _COPIED_REPO.match(line))

    def _write_files(self, files: dict[str, bytes | None], ws: Path) -> None:
        """Writes each file into a working copy. `None` deletes instead.

        Deletion is a file shape of its own -- a git-format diff prints
        `deleted file mode` for it -- and a scenario has no other way to
        produce one.
        """
        for name, content in files.items():
            path = ws / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def read_wc_file(self, side: str, name: str) -> bytes:
        """Read a raw working-copy file from one side ('cli' or 'py') --
        for scenarios that transform each side's own text (conflict
        markers embed repo-local ids)."""
        root = self.cli_repo if side == "cli" else self.py_repo
        return (root / name).read_bytes()

    def write_wc_file(self, side: str, name: str, content: bytes) -> None:
        root = self.cli_repo if side == "cli" else self.py_repo
        (root / name).write_bytes(content)

    # -- extracting & comparing --------------------------------------------

    def _op_id(self, repo: Path, depth: int) -> str:
        """The operation id `depth` steps back from the head op (depth 0 =
        current head). Op ids differ between the two repos (hostnames,
        snapshot-op folding), so scenarios address them PER SIDE.

        Reads with `--ignore-working-copy` for the reason `_extract_repo`
        gives -- and here it also keeps the depth honest, since a
        snapshot taken while looking would itself become the head op."""
        out = self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "op", "log",
             "--no-graph", "--limit", str(depth + 1), "-T", 'self.id() ++ "\\n"'],
            repo,
        )
        ids = [line for line in out.splitlines() if line]
        return ids[-1]

    def op_id(self, side: str, depth: int) -> str:
        """The operation id `depth` steps back on one side ('cli' or
        'py'). Scenarios that name an operation on the command line need
        this per side, because op ids differ between the two repos."""
        return self._op_id(self.cli_repo if side == "cli" else self.py_repo, depth)

    def op_restore(self, depth: int) -> None:
        """Restore both sides to their own state `depth` operations back."""
        self.op(
            jj=["op", "restore", self._op_id(self.cli_repo, depth)],
            py=["op", "restore", self._op_id(self.py_repo, depth)],
        )

    def _extract_repo(self, repo: Path) -> dict:
        """Canonical state of one repository, read through the pinned jj.

        Every read here passes `--ignore-working-copy`, so extraction
        observes and never mutates. Without it, reading snapshots -- and
        that hides a whole class of bug: if pyjj failed to snapshot
        where jj does, the extractor would fold the file in on the pyjj
        side, and with pinned timestamps it could rebuild the identical
        commit id. It also makes `--ignore-working-copy` itself testable,
        since a harness that snapshots cannot see a command that didn't.
        """
        out = self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "log", "-r", "all()",
             "--no-graph", "-T", 'commit_id.short(40) ++ "\\n"'],
            repo,
        )
        commits: dict[str, dict] = {}
        for cid in out.splitlines():
            if not cid:
                continue
            meta = self._out(
                [
                    self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "log", "-r", cid,
                    "--no-graph", "-T",
                    'description ++ "\x1f" ++ author.name() ++ "\x1f"'
                    ' ++ author.email() ++ "\x1f" ++ committer.name() ++ "\x1f"'
                    ' ++ committer.email() ++ "\x1f"'
                    ' ++ parents.map(|p| p.commit_id().short(40)).join(" ")'
                    ' ++ "\x1f" ++ bookmarks.join(" ") ++ "\x1f"'
                    ' ++ working_copies.join(" ") ++ "\x1f"'
                    ' ++ tags.join(" ")',
                ]
            )
            desc, aname, amail, cname, cmail, parents, bookmarks, wcs, tags = (
                meta.split("\x1f")
            )
            files = {}
            for path in self._out(
                [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "file", "list", "-r", cid],
                repo,
            ).splitlines():
                content = subprocess.run(
                    [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "file", "show",
                     "-r", cid, path],
                    env=self._env(bump=False),
                    capture_output=True,
                    check=True,
                    cwd=str(repo),
                ).stdout
                files[path] = hashlib.sha256(content).hexdigest()
            commits[cid] = {
                "description": desc,
                "author": [aname, amail],
                "committer": [cname, cmail],
                # Parent order is significant (and hashed into the commit
                # id), so it compares raw -- a swap shows here directly
                # instead of as one bare changed hash.
                "parents": parents.split(),
                "bookmarks": sorted(bookmarks.split()),
                "working_copies": sorted(wcs.split()),
                "tags": sorted(tags.split()),
                "files": files,
            }
        return {"commits": commits, "remote_refs": self._remote_refs(repo),
                "git": self._git_state(repo), "remotes": self._remotes(repo)}

    def _git_state(self, repo: Path) -> dict | None:
        """What Git itself sees in a colocated workspace. Nothing jj
        reads shows HEAD or the index, so a command that skips the HEAD
        reset compares equal without this."""
        if not (repo / ".git").exists():
            return None

        def git(*argv: str) -> str:
            # No `check`: an unborn HEAD fails `rev-parse` and must read as "".
            return subprocess.run(
                ["git", "-C", str(repo), *argv],
                env=self._env(bump=False), capture_output=True, text=True,
            ).stdout.strip()

        return {
            "head": git("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
            "status": git("status", "--porcelain"),
        }

    def _remote_refs(self, repo: Path) -> dict:
        """Remote-tracking refs live outside the commit graph, so nothing
        that reads commits sees them. Without this, a command that moves a
        bookmark but never exports it to git compares equal: the local
        bookmark moves on both sides and only `<name>@git` stays behind."""
        tracking = self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy",
             "bookmark", "list", "--all-remotes", "-T",
             'name ++ "@" ++ remote ++ "\x1f"'
             ' ++ normal_target.commit_id().short(40) ++ "\n"'],
            repo,
        )
        tracking += self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy",
             "tag", "list", "--all-remotes", "-T",
             '"tag " ++ name ++ "@" ++ remote ++ "\x1f"'
             ' ++ normal_target.commit_id().short(40) ++ "\n"'],
            repo,
        )
        remote_refs = {}
        for line in tracking.splitlines():
            if not line:
                continue
            symbol, target = line.split("\x1f")
            remote_refs[symbol] = target
        return remote_refs

    def _remotes(self, repo: Path) -> dict[str, list[str]]:
        """What each remote that is a directory holds: a push that sends
        nothing, or the wrong thing, looks right in the repository."""
        remotes = {}
        for line in self._out([self.jj_bin, "-R", str(repo), "--ignore-working-copy",
                               "git", "remote", "list"], repo).splitlines():
            name, _, url = line.partition(" ")
            if not (Path(url) / "objects").is_dir():
                continue
            remotes[name] = subprocess.run(
                ["git", "--git-dir", url, "for-each-ref", "--format=%(refname) %(objectname)"],
                env=self._env(bump=False), capture_output=True, text=True, check=True,
            ).stdout.splitlines()
        return remotes

    def _operations(self, repo: Path) -> list[str]:
        """What `jj op log` says was done, newest first."""
        out = self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy", "op", "log",
             "--no-graph", "-T", 'description ++ "\x1e"'],
            repo,
        )
        return [self.told(description) for description in out.split("\x1e")]

    def _compare_operations(self) -> None:
        cli, py = self._operations(self.cli_repo), self._operations(self.py_repo)
        if "reconcile divergent operations" in cli:
            # Concurrent operations are listed by their ids, which differ.
            cli, py = sorted(cli), sorted(py)
        if cli == py:
            return
        if log := os.environ.get("PYJJ_PARITY_STDERR_LOG"):
            with open(log, "a") as out:
                out.write(json.dumps([os.environ.get("PYTEST_CURRENT_TEST"), ["operations"],
                                      (0, 0), "\n".join(cli), "\n".join(py)]) + "\n")
            return
        diff = "\n".join(difflib.unified_diff(cli, py, "jj", "pyjj", lineterm=""))
        raise AssertionError(f"operation logs diverged:\n{diff}")

    def _out(self, argv: list[str], repo: Path | None = None) -> str:
        # With cwd at the repo root, `jj file list` prints workspace-relative
        # paths, so extracted trees from the two repos are comparable.
        proc = subprocess.run(
            argv,
            env=self._env(bump=False),
            capture_output=True,
            text=True,
            cwd=str(repo) if repo else None,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"extraction failed: {argv}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc.stdout

    def _extract_fast(self, repo: Path) -> dict:
        """The same comparison, in one `jj log` per side instead of one
        per commit plus one per file.

        A jj commit id hashes the commit's root tree, so equal commit ids
        already mean equal file contents -- the per-file hashes in
        `_extract_repo` prove nothing beyond them. They are diagnostics:
        worth reading when something differs, not worth 34 process
        launches when nothing does.

        `\x1e` separates records because a description may contain
        newlines, and `\x1f` separates fields within one.
        """
        template = (
            'commit_id.short(40) ++ "\x1f" ++ description ++ "\x1f"'
            ' ++ author.name() ++ "\x1f" ++ author.email() ++ "\x1f"'
            ' ++ committer.name() ++ "\x1f" ++ committer.email() ++ "\x1f"'
            ' ++ parents.map(|p| p.commit_id().short(40)).join(" ") ++ "\x1f"'
            ' ++ bookmarks.join(" ") ++ "\x1f" ++ working_copies.join(" ")'
            ' ++ "\x1f" ++ tags.join(" ") ++ "\x1e"'
        )
        out = self._out(
            [self.jj_bin, "-R", str(repo), "--no-pager", "--ignore-working-copy",
             "log", "-r", "all()", "--no-graph", "-T", template],
            repo,
        )
        commits = {}
        for record in out.split("\x1e"):
            if not record.strip("\n"):
                continue
            fields = record.lstrip("\n").split("\x1f")
            cid, desc, aname, amail, cname, cmail, parents, bm, wcs, tags = fields
            commits[cid] = {
                "description": desc,
                "author": [aname, amail],
                "committer": [cname, cmail],
                # Parent order is significant (and hashed into the commit
                # id), so it compares raw -- a swap shows here directly
                # instead of as one bare changed hash.
                "parents": parents.split(),
                "bookmarks": sorted(bm.split()),
                "working_copies": sorted(wcs.split()),
                "tags": sorted(tags.split()),
            }
        return {"commits": commits, "remote_refs": self._remote_refs(repo),
                "git": self._git_state(repo), "remotes": self._remotes(repo)}

    def assert_parity(self) -> None:
        fast = {
            side: self._extract_fast(repo)
            for side, repo in (("cli", self.cli_repo), ("py", self.py_repo))
        }
        if fast["cli"] == fast["py"]:
            self._compare_operations()
            return
        # Something differs. Pay for the detailed extraction now, so the
        # failure names the file rather than only the commit.
        got = {
            side: self._extract_repo(repo)
            for side, repo in (("cli", self.cli_repo), ("py", self.py_repo))
        }
        if got["cli"] == got["py"]:  # pragma: no cover - defensive
            raise AssertionError(
                "the fast comparison disagreed with the detailed one; the "
                f"fast extraction is wrong:\n{fast}"
            )
        a = json.dumps(got["cli"], indent=1, sort_keys=True).splitlines()
        b = json.dumps(got["py"], indent=1, sort_keys=True).splitlines()
        diff = "\n".join(difflib.unified_diff(a, b, "cli", "py", lineterm=""))
        raise AssertionError(f"repos diverged:\n{diff}")
