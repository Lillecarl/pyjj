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


def test_a_hook_reading_remotes_leaves_concurrent_operations_unmerged(repo):
    """`ctx.remotes` reads the store, not a repo loaded at head: that load
    merged concurrent operations before the command could, so neither
    `--at-op` nor jj's merge notice saw two heads."""
    repo.extension(WORK_IDENTITY)
    assert repo.run("describe", "-m", "renamed").returncode == 0
    result = repo.run("new", "-m", "child", "--at-op", "@-")
    assert result.returncode == 0, result.stderr
    heads = repo.path / ".jj" / "repo" / "op_heads" / "heads"
    assert len(list(heads.iterdir())) == 2
    result = repo.run("log", "--at-op", "@")
    assert "resolved to more than one operation" in result.stderr, result.stderr
    assert len(list(heads.iterdir())) == 2
    result = repo.run("status")
    assert "Concurrent modification detected" in result.stderr, result.stderr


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


@pytest.mark.parametrize("argv", [
    "abandon @", "absorb", "bookmark create new", "bookmark set topic -r @",
    "bookmark move topic --to @", "bookmark delete topic", "bookmark forget topic",
    "bookmark rename topic other", "commit -m x", "describe -m x", "duplicate @",
    "edit topic", "metaedit --update-change-id", "new", "op revert",
    "op restore @-", "parallelize @-::@", "rebase -r @ -d topic-",
    "restore", "revert -r @- -o @", "run -r @ -- touch made", "simplify-parents -r @",
    "split -m x a.txt", "squash --into topic -m x", "tag delete v1", "tag set v2 -r topic", "undo",
], ids=lambda argv: argv.split(" -")[0])
def test_a_refused_write_does_not_claim_to_have_worked(repo, argv):
    """The refusal is the whole answer. `Deleted 1 bookmarks.` above it
    says the opposite of what happened."""
    assert repo.run("commit", "-m", "base").returncode == 0
    (repo.path / "a.txt").write_text("one\ntwo\n")
    for step in ("commit -m one", "bookmark create topic -r @-",
                 "tag set v1 -r topic-", "new topic topic- -m merge"):
        done = repo.run(*step.split())
        assert done.returncode == 0, done.stderr
    (repo.path / "a.txt").write_text("one\nTWO\n")
    assert repo.run("status").returncode == 0
    repo.extension("import pyjj\npyjj.before_write(lambda ctx: 'no')\n")
    before = _op_ids(repo)
    result = repo.run(*argv.split(), cwd=str(repo.path))
    assert result.returncode == 1, result.stderr
    told = [line for line in result.stderr.splitlines()
            if not line.startswith(("Error: Refused by extension hook", "Warning: ", "Hint: "))]
    assert told == []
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


REVIEW = """
    import pyjj

    @pyjj.before_write
    @pyjj.after_write
    def review(ctx):
        with open({record!r}, "a") as f:
            main = ctx.after.bookmarks.get("main")
            f.write(" ".join([
                type(ctx.base).__name__, type(ctx.after).__name__,
                ",".join(c.subject for c in ctx.written) or "-",
                ",".join(c.subject for c in ctx.hidden) or "-",
                main.target.subject if main else "-",
                ctx.after.working_copy.parent.subject or "-",
            ]) + "\\n")
        for commit in ctx.written:
            if commit.subject.startswith("WIP"):
                return f"{{commit.short_change_id}} is still WIP"
        return None
"""


def test_hooks_read_both_sides_of_a_write_as_repos(repo, tmp_path):
    """One hook body reads a pending write and a written one alike:
    commits, bookmarks and the working copy, through `pyjj` objects."""
    record = tmp_path / "review.log"
    assert repo.run("commit", "-m", "base").returncode == 0
    repo.extension(REVIEW.format(record=str(record)))
    result = repo.run("describe", "-r", "@-", "-m", "WIP base")
    assert result.returncode == 1
    assert "is still WIP" in result.stderr
    record.write_text("")
    result = repo.run("bookmark", "set", "main", "-r", "@-")
    assert result.returncode == 0, result.stderr
    assert record.read_text().splitlines() == [
        "Repo PendingRepo - - base base",
        "Repo Repo - - base base",
    ]
    record.write_text("")
    result = repo.run("describe", "-r", "@-", "-m", "better")
    assert result.returncode == 0, result.stderr
    # The rewrite rebases `@` too, an empty commit with no subject.
    assert record.read_text().splitlines() == [
        "Repo PendingRepo ,better ,base better better",
        "Repo Repo ,better ,base better better",
    ]


def test_hooks_see_pyjj_objects_inside_a_scripted_block(repo, tmp_path):
    record = tmp_path / "review.log"
    repo.extension(REVIEW.format(record=str(record)))
    result = repo.run("python", "-c", textwrap.dedent("""
        with repo.transaction("one") as tx:
            tx.describe("@", "scripted")
        try:
            with repo.transaction("two") as tx:
                tx.describe("@", "WIP scripted")
        except pyjj.HookRefusal as e:
            print(e.reason.split()[-1])
    """))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "WIP"
    lines = record.read_text().splitlines()
    assert lines[0].startswith("Repo PendingRepo scripted ")
    assert lines[1].startswith("Repo Repo scripted ")


def test_a_pending_merge_of_new_parents_reads_its_limit_clearly(repo):
    """The binding reads a commit's diff from the repository the write
    started from, which lacks parents the write made: a merge of two
    new commits says so instead of answering wrongly."""
    repo.extension("""
        import builtins
        import pyjj

        builtins.SEEN = []

        @pyjj.before_write
        def read(ctx):
            for commit in ctx.written:
                try:
                    builtins.SEEN.append((commit.subject, commit.is_empty))
                except pyjj.PyjjError as e:
                    builtins.SEEN.append((commit.subject, type(e).__name__))
    """)
    result = repo.run("python", "-c", textwrap.dedent("""
        import builtins
        with repo.transaction("merge") as tx:
            a = tx.new("@", "a")
            b = tx.new("@", "b")
            tx.new([a, b], "m")
        print(sorted(builtins.SEEN))
    """))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[('a', True), ('b', True), ('m', 'PyjjError')]"


def test_a_kept_pending_view_ends_with_the_dispatch(repo):
    """A hook may keep its context; the pending write it showed is not
    readable afterwards, while commits read from it keep their fields."""
    repo.extension("""
        import builtins
        import pyjj

        @pyjj.before_write
        def keep(ctx):
            builtins.KEPT = (ctx, ctx.after.working_copy)
    """)
    result = repo.run("python", "-c", textwrap.dedent("""
        import builtins
        with repo.transaction("kept") as tx:
            tx.describe("@", "kept")
        ctx, wc = builtins.KEPT
        assert isinstance(ctx.base, pyjj.Repo) and isinstance(ctx.after, pyjj.PendingRepo)
        print(wc.description.strip(), repr(ctx.after).split()[1])
        for read in (lambda: ctx.after["@"], lambda: ctx.bookmark_changes):
            try:
                read()
            except pyjj.PyjjError as e:
                print("ended:", "judged" in str(e))
    """))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["kept ended", "ended: True", "ended: True"]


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


def test_pre_push_reads_the_commits_it_would_send(pushable):
    pushable.extension("""
        import pyjj

        @pyjj.pre_push
        def no_wip(ctx):
            for update in ctx.updates:
                if update.new is None:
                    continue
                commit = ctx.repo[update.new]
                if commit.subject.startswith("WIP"):
                    return f"{update.name} would publish {commit.subject!r} ({type(ctx.repo).__name__})"
            return None
    """)
    assert pushable.run("describe", "-r", "main", "-m", "WIP one").returncode == 0
    result = pushable.run("git", "push", "--remote", "local", "--bookmark", "main")
    assert result.returncode == 1
    assert "main would publish 'WIP one' (Repo)" in result.stderr
    assert pushable.remote_main() is None
    assert pushable.run("describe", "-r", "main", "-m", "one").returncode == 0
    result = pushable.run("git", "push", "--remote", "local", "--bookmark", "main")
    assert result.returncode == 0, result.stderr


def test_pre_push_and_post_push_run_for_a_scripted_push(pushable, tmp_path):
    record = tmp_path / "push.log"
    pushable.extension(f"""
        import pyjj

        @pyjj.pre_push
        def gate(ctx):
            return "not yet" if ctx.command is None and ctx.dry_run else None

        @pyjj.post_push
        def note(ctx):
            with open({str(record)!r}, "w") as f:
                f.write(" ".join(ctx.pushed))
    """)
    result = pushable.run("python", "-c", textwrap.dedent("""
        try:
            repo.push("main", remote="local", dry_run=True)
        except pyjj.HookRefusal as e:
            print("refused:", e.reason)
        print(repo.push("main", remote="local").pushed)
    """))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["refused: not yet", "('refs/heads/main',)"]
    assert record.read_text() == "refs/heads/main"
    assert pushable.remote_main() is not None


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
