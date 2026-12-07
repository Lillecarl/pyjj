"""User extensions: identity hooks and workflows, loaded from the files
the `pyjj.extensions` config key lists."""

import os
import shutil
import subprocess
import sys
import textwrap

import pytest

JJ_ENV = dict(JJ_USER="tester", JJ_EMAIL="tester@example.com", NO_COLOR="1")


@pytest.fixture
def repo(tmp_path):
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    root = tmp_path / "repo"
    root.mkdir()
    env = os.environ.copy()
    env.update(JJ_ENV)
    env["XDG_CONFIG_HOME"] = str(home)

    class Repo:
        path = root

        def run(self, *args, cwd=None, extra_env=None):
            return subprocess.run(
                [sys.executable, "-m", "pyjj_cli", "-R", str(root), *args],
                capture_output=True, text=True, env={**env, **(extra_env or {})},
                cwd=cwd,
            )

        def extension(self, source: str):
            ext = tmp_path / "ext.py"
            ext.write_text(textwrap.dedent(source))
            (home / "jj" / "config.toml").write_text(
                f'[pyjj]\nextensions = ["{ext}"]\n')

        def author(self, rev="@"):
            # A rewrite keeps a commit's author, as in jj, so the tests
            # read commits the command created.
            result = self.run("log", "-r", rev, "--no-graph", "-T",
                              "{{ author_name }} <{{ author_email }}>")
            assert result.returncode == 0, result.stderr
            return result.stdout.strip()

    result = Repo().run("git", "init", cwd=str(root))
    assert result.returncode == 0, result.stderr
    result = Repo().run("git", "remote", "add", "origin",
                        "git@github.com:work/thing.git")
    assert result.returncode == 0, result.stderr
    return Repo()


WORK_IDENTITY = """
    import pyjj

    @pyjj.identity
    def pick(ctx):
        if "github.com:work/" in ctx.remotes.get("origin", ""):
            return pyjj.Identity(name="Worker", email="me@work.example")
        return None
"""


def test_identity_hook_picks_the_author_by_remote(repo):
    repo.extension(WORK_IDENTITY)
    (repo.path / "a.txt").write_text("a\n")
    result = repo.run("commit", "-m", "one")
    assert result.returncode == 0, result.stderr
    assert repo.author() == "Worker <me@work.example>"


def test_identity_hook_returning_none_keeps_the_config(repo):
    repo.extension("import pyjj\npyjj.identity(lambda ctx: None)\n")
    result = repo.run("commit", "-m", "one")
    assert result.returncode == 0, result.stderr
    assert repo.author() == "tester <tester@example.com>"


def test_command_line_config_outranks_the_hook(repo):
    repo.extension(WORK_IDENTITY)
    result = repo.run("--config", "user.email=cli@example.com",
                      "commit", "-m", "one")
    assert result.returncode == 0, result.stderr
    assert repo.author() == "Worker <cli@example.com>"


def test_a_failing_hook_fails_the_command_and_writes_nothing(repo):
    repo.extension("import pyjj\n\n@pyjj.identity\ndef boom(ctx):\n    raise RuntimeError('nope')\n")
    before = repo.run("--config", "pyjj.extensions=[]", "op", "log",
                      "--no-graph", "-T", "{{ id }}\n").stdout
    result = repo.run("commit", "-m", "one")
    assert result.returncode == 1
    assert "identity hook boom failed" in result.stderr
    after = repo.run("--config", "pyjj.extensions=[]", "op", "log",
                     "--no-graph", "-T", "{{ id }}\n").stdout
    assert before == after


def test_pyjj_python_commits_under_the_hook_identity(repo):
    repo.extension(WORK_IDENTITY)
    result = repo.run("python", "-c", textwrap.dedent("""
        with repo.transaction("new") as tx:
            tx.new("@", message="scripted")
    """))
    assert result.returncode == 0, result.stderr
    assert repo.author() == "Worker <me@work.example>"


WORKFLOW = """
    import pyjj

    class Ship(pyjj.Workflow):
        name = "ship"
        help = "Describe a revision and move a bookmark to it"

        def add_arguments(self, parser):
            parser.add_argument("-r", dest="revision", metavar="REVSET", default="@")
            parser.add_argument("message")

        def run(self, repo, args):
            with repo.transaction("ship") as tx:
                tx.describe(args.revision, message=args.message)
            return self.pyjj(repo, "bookmark", "set", "shipped", "-r", args.revision)
"""


def test_workflow_lists_and_runs(repo):
    repo.extension(WORKFLOW)
    listed = repo.run("workflow")
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout == "ship  Describe a revision and move a bookmark to it\n"
    result = repo.run("wf", "ship", "-r", "@", "shipped it")
    assert result.returncode == 0, result.stderr
    shown = repo.run("log", "-r", "shipped", "--no-graph", "-T", "{{ description }}")
    assert shown.stdout.strip() == "shipped it"


def test_workflow_arguments_complete(repo):
    """The workflow's `REVSET` metavar completes like pyjj's own."""
    repo.extension(WORKFLOW)
    line = "pyjj workflow ship -r "
    answer = repo.path.parent / "completion-answer"
    environment = {
        **os.environ, **JJ_ENV,
        "XDG_CONFIG_HOME": str(repo.path.parent / "home"),
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_IFS": "\013",
        "_ARGCOMPLETE_SHELL": "bash",
        "_ARGCOMPLETE_STDOUT_FILENAME": str(answer),
        "COMP_LINE": line,
        "COMP_POINT": str(len(line)),
        "COMP_TYPE": "9",
        "_ARGCOMPLETE_COMP_WORDBREAKS": " \t\n\"'><=;|&(:",
    }
    done = subprocess.run(
        [sys.executable, "-c", "from pyjj_cli.__main__ import main; main()"],
        env=environment, cwd=str(repo.path), capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    candidates = [c.rstrip().replace("\\", "")
                  for c in answer.read_text().split("\013")]
    assert "@" in candidates
    assert "root()" in candidates


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen not available")
def test_identity_hook_picks_the_signing_key(repo, tmp_path):
    key = tmp_path / "work_key"
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key), "-C", "work"],
                   check=True, capture_output=True)
    repo.extension(f"""
        import pyjj

        pyjj.identity(lambda ctx: pyjj.Identity(
            email="me@work.example", signing_backend="ssh",
            signing_key="{key}", sign_behavior="own"))
    """)
    result = repo.run("new", "-m", "signed")
    assert result.returncode == 0, result.stderr
    signed = repo.run("python", "-c",
                      "print(repo['@'].raw.is_signed)")
    assert signed.stdout.strip() == "True", signed.stderr


def test_pyjj_python_honours_command_line_config(repo, tmp_path):
    """An extension named only by `--config` still picks the identity."""
    ext = tmp_path / "cli_ext.py"
    ext.write_text("import pyjj\npyjj.identity(lambda ctx: pyjj.Identity(email='cli@ext.example'))\n")
    result = repo.run("--config", f'pyjj.extensions=["{ext}"]', "python", "-c",
                      "print(repo.settings.get_string('user.email'))")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "cli@ext.example"


def _op_ids(repo):
    result = repo.run("--config", "pyjj.extensions=[]", "op", "log", "--no-graph", "-T", "{{ id }}\n")
    assert result.returncode == 0, result.stderr
    return result.stdout


GUARD_MAIN = """
    import pyjj

    @pyjj.before_write
    def guard(ctx):
        moved = [c.name for c in ctx.bookmark_changes]
        if "main" in moved:
            return f"main moves only by landing ({len(ctx.written)} written)"
        return None
"""


def test_before_write_refuses_and_writes_nothing(repo):
    repo.extension(GUARD_MAIN)
    assert repo.run("new", "-m", "fine").returncode == 0
    before = _op_ids(repo)
    result = repo.run("bookmark", "set", "main", "-r", "@")
    assert result.returncode == 1
    assert "Refused by extension hook guard: main moves only by landing (0 written)" in result.stderr
    assert _op_ids(repo) == before


def test_before_write_refusal_shows_under_dry_run(repo):
    repo.extension("import pyjj\npyjj.before_write(lambda ctx: 'no')\n")
    before = _op_ids(repo)
    result = repo.run("abandon", "--dry-run", "@")
    assert result.returncode == 1
    assert "Refused by extension hook" in result.stderr
    assert _op_ids(repo) == before


def test_before_write_runs_inside_repo_atomic(repo):
    repo.extension(GUARD_MAIN)
    before = _op_ids(repo)
    result = repo.run("python", "-c", textwrap.dedent("""
        try:
            with repo.transaction("move main") as tx:
                tx.bookmarks["main"] = "@"
        except pyjj.HookRefusal as e:
            print(e.hook, e.reason)
    """))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "guard main moves only by landing (0 written)"
    assert _op_ids(repo) == before


def test_before_write_cannot_refuse_a_fetch(repo, tmp_path):
    """A fetch records what a remote holds, so a refusal is a warning,
    as for the CLI's own fetch."""
    assert repo.run("commit", "-m", "base").returncode == 0
    assert repo.run("bookmark", "create", "main", "-r", "@-").returncode == 0
    bare = tmp_path / "local.git"
    subprocess.run(["git", "clone", "--quiet", "--bare", str(repo.path), str(bare)], check=True)
    assert repo.run("git", "remote", "add", "local", str(bare)).returncode == 0
    repo.extension("import pyjj\npyjj.before_write(lambda ctx: 'no')\n")
    result = repo.run("python", "-c", textwrap.dedent("""
        r = pyjj.open()
        r.fetch("local")
        print(r.operation.description)
    """), cwd=str(repo.path))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "fetch from git remote(s) local"


def test_after_write_sees_the_operation_and_does_not_recurse(repo, tmp_path):
    record = tmp_path / "after.log"
    repo.extension(f"""
        import pyjj
        from pyjj_cli.__main__ import main

        @pyjj.after_write
        def note(ctx):
            with open({str(record)!r}, "a") as f:
                f.write(f"{{ctx.description}}|{{len(ctx.written)}}|{{'bookmark' in ctx.command}}\\n")
            if any(c.name == "main" for c in ctx.bookmark_changes):
                main(["-R", str(ctx.workspace_root), "bookmark", "set", "mirror", "-r", "main"])
    """)
    result = repo.run("bookmark", "set", "main", "-r", "@")
    assert result.returncode == 0, result.stderr
    lines = record.read_text().splitlines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("point bookmark main to commit ")
    assert lines[0].endswith("|0|True")
    shown = repo.run("log", "-r", "mirror", "--no-graph", "-T", "{{ commit_id }}")
    assert shown.returncode == 0, shown.stderr


def test_a_failing_after_write_hook_says_the_operation_was_written(repo):
    repo.extension("import pyjj\n\n@pyjj.after_write\ndef boom(ctx):\n    raise RuntimeError('late')\n")
    before = _op_ids(repo)
    result = repo.run("new", "-m", "x")
    assert result.returncode == 1
    assert "after_write hook boom failed" in result.stderr
    assert "The operation was written" in result.stderr
    assert _op_ids(repo) != before


@pytest.fixture
def pushable(repo, tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    result = repo.run("git", "remote", "add", "local", str(bare))
    assert result.returncode == 0, result.stderr
    (repo.path / "a.txt").write_text("a\n")
    result = repo.run("commit", "-m", "one")
    assert result.returncode == 0, result.stderr
    result = repo.run("bookmark", "set", "main", "-r", "@-")
    assert result.returncode == 0, result.stderr

    def remote_main():
        done = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "--verify", "-q", "refs/heads/main"],
                              capture_output=True, text=True)
        return done.stdout.strip() or None

    repo.remote_main = remote_main
    return repo


PRE_PUSH = """
    import pyjj

    @pyjj.pre_push
    def lock_first(ctx):
        names = [(u.name, u.old, bool(u.new)) for u in ctx.updates]
        return f"{ctx.remote} {names} dry={ctx.dry_run}"
"""


def test_pre_push_refuses_before_anything_is_sent(pushable):
    pushable.extension(PRE_PUSH)
    before = _op_ids(pushable)
    result = pushable.run("git", "push", "--remote", "local", "--bookmark", "main")
    assert result.returncode == 1
    assert "Refused by extension hook lock_first: local [('main', None, True)] dry=False" in result.stderr
    assert pushable.remote_main() is None
    assert _op_ids(pushable) == before


def test_pre_push_refusal_shows_under_dry_run(pushable):
    pushable.extension(PRE_PUSH)
    result = pushable.run("git", "push", "--remote", "local", "--bookmark", "main", "--dry-run")
    assert result.returncode == 1
    assert "dry=True" in result.stderr


def test_post_push_sees_what_was_pushed_and_push_records_despite_before_write(pushable, tmp_path):
    record = tmp_path / "push.log"
    pushable.extension(f"""
        import pyjj

        @pyjj.post_push
        def note(ctx):
            with open({str(record)!r}, "w") as f:
                f.write(" ".join(ctx.pushed))

        @pyjj.before_write
        def no_push(ctx):
            return "no pushing" if "push" in ctx.command else None
    """)
    result = pushable.run("git", "push", "--remote", "local", "--bookmark", "main")
    assert result.returncode == 0, result.stderr
    assert "Warning: Extension hook no_push: no pushing" in result.stderr
    assert record.read_text() == "refs/heads/main"
    assert pushable.remote_main() is not None
    tracked = pushable.run("log", "-r", "main@local", "--no-graph", "-T", "{{ commit_id }}")
    assert tracked.stdout.strip() == pushable.remote_main()


def test_workspace_added_hook_copies_files(repo, tmp_path):
    (repo.path / ".envrc").write_text("use nix\n")
    (repo.path / ".gitignore").write_text(".envrc\n")
    repo.extension("""
        import shutil
        import pyjj

        @pyjj.workspace_added
        def copy(ctx):
            shutil.copy(ctx.source_root / ".envrc", ctx.workspace_root / ".envrc")
            print(f"copied into {ctx.workspace_name}")
    """)
    dest = tmp_path / "second"
    result = repo.run("workspace", "add", str(dest), "--name", "second")
    assert result.returncode == 0, result.stderr
    assert "copied into second" in result.stdout
    assert (dest / ".envrc").read_text() == "use nix\n"
