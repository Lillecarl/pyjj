"""The octopus labs, solved by the recipes in the pyjj skill's
references/octopus.md.

Each scenario's checker must fail on the fresh lab and pass after the
skill's recipe. A recipe that stops working here is a skill that tells
agents the wrong thing. The same labs feed the subagent runs; see the
docstring of `octolab.py`.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from octolab import ALPHA_PY, SCENARIOS, Lab, build, check, pj, set_line


def _skill_script() -> Path:
    # The checkout's copy when there is one: an edit is tested before a
    # rebuild installs it. The store-built check has only pyjj/.
    here = Path(__file__).resolve().parents[3] / "pyjj-cli/skills/pyjj/scripts/octopus.py"
    if here.exists():
        return here
    done = subprocess.run(
        ["pyjj", "skill", "path"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip(f"pyjj skill not installed: {done.stderr.strip()}")
    return Path(done.stdout.strip()).parent / "scripts" / "octopus.py"


def _octopus_check(lab: Lab) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["pyjj", "python", str(_skill_script()), "check"],
        cwd=lab.fork,
        capture_output=True,
        text=True,
        check=False,
    )


def _wc(lab: Lab) -> str:
    return pj(lab.fork, "log", "-r", "@", "--no-graph", "-T", "{{ change_id_short }}")


def solve_absorb(lab: Lab) -> None:
    pj(lab.fork, "absorb", "--into", "trunk()..octopus-")


def solve_move(lab: Lab) -> None:
    x = _wc(lab)
    pj(lab.fork, "rebase", "-r", x, "-A", "gamma")
    pj(lab.fork, "bookmark", "set", "gamma", "-r", x)
    pj(lab.fork, "new", "octopus")


def solve_squash(lab: Lab) -> None:
    pj(lab.fork, "squash", "--from", "@", "--into", "alpha", "alpha.py")


def solve_new_topic(lab: Lab) -> None:
    x = _wc(lab)
    pj(lab.fork, "rebase", "-r", x, "-d", "heads(::octopus & ::trunk())")
    pj(lab.fork, "bookmark", "create", "delta", "-r", x)
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "octopus-", "-d", "delta")
    pj(lab.fork, "new", "octopus")


def _on_octopus(at: Path) -> bool:
    revset = "@ & octopus+"
    return pj(at, "log", "-r", revset, "--no-graph", "-T", "{{ 'x' }}").strip() == "x"


def test_adding_a_topic_keeps_every_workspace_on_the_octopus(tmp_path: Path) -> None:
    """Recipe D step 3 with `-r` would leave the octopus's children, here
    both workspaces' @, on the old parents."""
    lab = build("new-topic", tmp_path / "lab")
    other = _add_workspace(lab, "b")
    pj(lab.fork, "new")
    x = pj(lab.fork, "log", "-r", "@-", "--no-graph", "-T", "{{ change_id_short }}")
    pj(lab.fork, "rebase", "-r", x, "-d", "heads(::octopus & ::trunk())")
    pj(lab.fork, "bookmark", "create", "delta", "-r", x)
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "octopus-", "-d", "delta")
    pj(other, "workspace", "update-stale")
    assert _on_octopus(lab.fork)
    assert _on_octopus(other)
    assert check("new-topic", lab.root) == []


def _resolve_k2(lab: Lab, value: str) -> None:
    """Recipe F, including its last step: back to the work commit W."""
    work = _wc(lab)
    root = pj(
        lab.fork,
        "log",
        "-r",
        "roots(conflicts())",
        "--no-graph",
        "-T",
        "{{ change_id_short }}",
    )
    pj(lab.fork, "new", root)
    text = (lab.fork / "config.txt").read_text().splitlines()
    out, inside = [], False
    for line in text:
        if line.startswith("<<<<<<<"):
            inside = True
            out.append(f"k2 = {value}")
        elif line.startswith(">>>>>>>"):
            inside = False
        elif not inside:
            out.append(line)
    (lab.fork / "config.txt").write_text("\n".join(out) + "\n")
    pj(lab.fork, "squash")
    # `pyjj new` abandoned W if it was empty; only work has to be returned to.
    if pj(lab.fork, "log", "-r", f"present({work})", "--no-graph", "-T", "{{ commit_id }}"):
        pj(lab.fork, "edit", work)
    else:
        pj(lab.fork, "new", "octopus")


def solve_sync(lab: Lab) -> None:
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    _resolve_k2(lab, "alpha")


def test_unconditional_new_octopus_strands_work(tmp_path: Path) -> None:
    """Why recipe F ends with `edit W`: `new octopus` would leave the
    unfinished work in a sibling, and the check says so."""
    lab = build("sync-dirty", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "unfinished work left on the octopus, outside @" in result.stdout


def solve_landed(lab: Lab) -> None:
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    pj(lab.fork, "simplify-parents", "-r", "octopus")
    pj(lab.fork, "bookmark", "delete", "alpha")


def solve_cross_lane(lab: Lab) -> None:
    x = _wc(lab)
    pj(lab.fork, "rebase", "-s", "roots(trunk()..beta)", "-d", "alpha")
    pj(lab.fork, "rebase", "-r", x, "-A", "beta")
    pj(lab.fork, "bookmark", "set", "beta", "-r", x)
    pj(lab.fork, "new", "octopus")


def solve_collide(lab: Lab) -> None:
    _resolve_k2(lab, "alpha+beta")


def solve_integ(lab: Lab) -> None:
    pj(lab.fork, "python", str(_skill_script()), "fold")


SOLUTIONS = {
    "collide": solve_collide,
    "integ": solve_integ,
    "absorb": solve_absorb,
    "move": solve_move,
    "squash": solve_squash,
    "new-topic": solve_new_topic,
    "sync": solve_sync,
    "sync-dirty": solve_sync,
    "landed": solve_landed,
    "cross-lane": solve_cross_lane,
}


def test_every_scenario_has_a_solution() -> None:
    assert set(SOLUTIONS) == set(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_recipe_solves_the_scenario(name: str, tmp_path: Path) -> None:
    lab = build(name, tmp_path / "lab")
    assert check(name, lab.root), "the fresh lab already passes its check"
    SOLUTIONS[name](lab)
    assert check(name, lab.root) == []
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout + result.stderr


def test_check_names_a_forgotten_bookmark_move(tmp_path: Path) -> None:
    lab = build("move", tmp_path / "lab")
    pj(lab.fork, "rebase", "-r", "@", "-A", "gamma")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "pyjj bookmark set gamma -r" in result.stdout


def test_check_predicts_the_sync_conflict(tmp_path: Path) -> None:
    lab = build("sync", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    result = _octopus_check(lab)
    assert "a sync would start conflicts at:" in result.stdout
    assert "alpha: tune k2" in result.stdout
    # The prediction wrote no operation.
    assert "fetch" in pj(lab.fork, "op", "log", "--no-graph", "--limit", "1")


def test_check_names_the_colliding_topics(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "new", "beta", "-m", "beta: tune k2")
    set_line(lab.fork / "config.txt", "k2", "beta")
    pj(lab.fork, "bookmark", "set", "beta", "-r", "@")
    pj(lab.fork, "rebase", "-r", "octopus", "-d", "alpha", "-d", "beta", "-d", "gamma")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert (
        "topics alpha and beta conflict with each other in config.txt" in result.stdout
    )


def test_check_finds_marker_lines_a_resolution_left(tmp_path: Path) -> None:
    """A hand edit that keeps part of a block is no conflict to jj."""
    lab = build("sync", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    root = pj(
        lab.fork,
        "log",
        "-r",
        "roots(conflicts())",
        "--no-graph",
        "-T",
        "{{ change_id_short }}",
    )
    pj(lab.fork, "new", root)
    text = (lab.fork / "config.txt").read_text()
    kept = [line for line in text.splitlines() if not line.startswith("<<<<<<<")]
    (lab.fork / "config.txt").write_text("\n".join(kept) + "\n")
    pj(lab.fork, "squash")
    pj(lab.fork, "new", "octopus")
    assert pj(lab.fork, "log", "-r", "conflicts()", "--no-graph") == ""
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "leaves conflict-marker lines in config.txt" in result.stdout


def test_check_predicts_a_landed_topic(tmp_path: Path) -> None:
    lab = build("landed", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    result = _octopus_check(lab)
    assert "upstream already has alpha" in result.stdout


def test_check_wants_trunk_on_upstream(tmp_path: Path) -> None:
    """The fork's own main moves ahead and the trunk() pin is gone:
    jj's default trunk() then picks the fork's main."""
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "config", "unset", "--repo", 'revset-aliases."trunk()"')
    pj(lab.fork, "new", "main", "-m", "fork-only change")
    pj(lab.fork, "bookmark", "set", "main", "-r", "@")
    pj(lab.fork, "git", "push", "--remote", "origin", "-b", "main")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "trunk() is not on the upstream remote" in result.stdout


def test_an_archive_bookmark_is_only_a_note(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "bookmark", "create", "archive/old", "-r", "alpha-")
    pj(lab.fork, "new", "main", "-m", "wip elsewhere")
    pj(lab.fork, "bookmark", "create", "wip", "-r", "@")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "NOTE     bookmark wip is not in the octopus" in result.stdout


def test_a_second_workspace_recovers_unsaved_work(tmp_path: Path) -> None:
    """Workspace B has a file jj never snapshotted when A rewrites a
    topic. update-stale leaves it in a divergent sibling of B's @; the
    check names it and the fix brings it back."""
    lab = build("absorb", tmp_path / "lab")
    other = tmp_path / "lab" / "wsb"
    pj(lab.fork, "workspace", "add", "--name", "b", "-r", "octopus", str(other))
    (other / "b-wip.txt").write_text("b work\n")
    pj(lab.fork, "absorb", "--into", "trunk()..octopus-")
    pj(other, "workspace", "update-stale")
    assert not (other / "b-wip.txt").exists()
    result = subprocess.run(["pyjj", "python", str(_skill_script()), "check"],
                            cwd=other, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "unfinished work left on the octopus, outside @" in result.stdout
    fix = next(line.split("fix: ", 1)[1] for line in result.stdout.splitlines()
               if "fix: pyjj squash --from" in line)
    pj(other, *fix.split()[1:])
    assert (other / "b-wip.txt").read_text() == "b work\n"
    assert pj(other, "log", "-r", "divergent()", "--no-graph") == ""


def _add_workspace(lab: Lab, name: str) -> Path:
    path = lab.root / name
    pj(lab.fork, "workspace", "add", "--name", name, "-r", "octopus", str(path))
    return path


def _stale_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stdout.splitlines() if "is stale" in line]


def test_check_lists_stale_workspaces(tmp_path: Path) -> None:
    """Adding a parent to the octopus changes the tree under every
    workspace on it. An empty @ is a problem the tool can fix; one with
    edits on disk is only a note, left to its owner."""
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    clean, busy = _add_workspace(lab, "clean"), _add_workspace(lab, "busy")
    (busy / "wip.txt").write_text("busy work\n")
    pj(lab.fork, "new", "main", "-m", "delta: add delta module")
    (lab.fork / "delta.py").write_text("DELTA = 1\n")
    pj(lab.fork, "bookmark", "create", "delta", "-r", "@")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "octopus-", "-d", "delta")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1, result.stdout
    note, problem = sorted(_stale_lines(result))
    assert note.startswith("NOTE     workspace busy is stale and it has edits")
    assert problem.startswith("PROBLEM  workspace clean is stale; its @ is empty")
    pj(clean, "workspace", "update-stale")
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert [line.split()[2] for line in _stale_lines(result)] == ["busy"]


def test_check_fix_applies_only_safe_fixes(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    clean, busy = _add_workspace(lab, "clean"), _add_workspace(lab, "busy")
    (busy / "wip.txt").write_text("busy work\n")
    pj(lab.fork, "new", "main", "-m", "delta: add delta module")
    (lab.fork / "delta.py").write_text("DELTA = 1\n")
    pj(lab.fork, "bookmark", "create", "delta", "-r", "@")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "octopus-", "-d", "delta")
    pj(lab.fork, "new", "alpha")
    code, out, err = _octopus(lab.fork, "check", "--fix", "--json")
    assert code == 0, err
    assert out["fixed"] == ["pyjj new octopus", "updated stale workspace clean"]
    assert _on_octopus(lab.fork)
    assert _on_octopus(clean)
    assert "delta.py" in pj(clean, "file", "list")
    assert (busy / "wip.txt").read_text() == "busy work\n"


def _octopus(at: Path, *argv: str) -> tuple[int, dict[str, object], str]:
    done = subprocess.run(["pyjj", "python", str(_skill_script()), *argv],
                          cwd=at, capture_output=True, text=True, check=False)
    return done.returncode, json.loads(done.stdout), done.stderr


def _last_op(lab: Lab) -> str:
    return pj(lab.fork, "op", "log", "--no-graph", "--limit", "1", "-T", "{{ id }}")


def test_lane_solves_new_topic_and_updates_an_idle_workspace(tmp_path: Path) -> None:
    lab = build("new-topic", tmp_path / "lab")
    idle = _add_workspace(lab, "idle")
    before = _last_op(lab)
    code, out, _ = _octopus(lab.fork, "lane", "delta", "--dry-run")
    assert (code, out["dry_run"]) == (0, True)
    assert _last_op(lab) == before
    code, out, err = _octopus(lab.fork, "lane", "delta")
    assert code == 0, err
    assert out["stale_updated"] == ["idle"]
    assert check("new-topic", lab.root) == []
    assert _on_octopus(idle)
    assert "delta.py" in pj(idle, "file", "list")
    assert _octopus_check(lab).returncode == 0


def test_lane_stays_on_the_trunk_the_octopus_has(tmp_path: Path) -> None:
    """After a fetch trunk() is ahead; a lane on it would pull upstream's
    new commit into the octopus."""
    lab = build("new-topic", tmp_path / "lab")
    old_main = pj(lab.fork, "log", "-r", "trunk()", "--no-graph", "-T", "{{ commit_id }}")
    lab.upstream_commit("project: add news", lambda at: (at / "NEWS.md").write_text("news\n"))
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    code, out, err = _octopus(lab.fork, "lane", "delta")
    assert code == 0, err
    assert out["onto"] == "trunk() under the octopus"
    parent = pj(lab.fork, "log", "-r", "delta-", "--no-graph", "-T", "{{ commit_id }}")
    assert parent == old_main
    assert "NEWS.md" not in pj(lab.fork, "file", "list", "-r", "octopus")


def test_check_folds_bookmarks_on_a_tip_and_outside_ones(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "bookmark", "create", "pr/alpha", "-r", "alpha")
    for name in ("wip/beta", "backup/gamma"):
        pj(lab.fork, "new", "main", "-m", name)
        pj(lab.fork, "bookmark", "create", name, "-r", "@")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "(also pr/alpha)" in result.stdout
    assert "topic    pr/alpha" not in result.stdout
    assert "bookmarks backup/gamma, wip/beta are not in the octopus" in result.stdout


def test_check_names_a_lane_upstream_took_as_other_commits(tmp_path: Path) -> None:
    """beta adds beta.py, then retunes it; upstream lands the final file in
    one commit. The sync conflicts instead of emptying the lane."""
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "new", "beta", "-m", "beta: retune BETA_1")
    set_line(lab.fork / "beta.py", "BETA_1", "10")
    pj(lab.fork, "bookmark", "set", "beta", "-r", "@")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "alpha", "-d", "beta", "-d", "gamma")
    pj(lab.fork, "new", "octopus")
    final = (lab.fork / "beta.py").read_text()
    lab.upstream_commit("beta module (#7)", lambda at: (at / "beta.py").write_text(final))
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    result = _octopus_check(lab)
    assert "trunk() already makes every change topic beta makes" in result.stdout
    assert "upstream already has beta" not in result.stdout
    assert "topic alpha makes" not in result.stdout


def _parents(lab: Lab, rev: str) -> list[str]:
    out = pj(lab.fork, "log", "-r", f"parents({rev})", "--no-graph", "-T", "{{ subject }}")
    return sorted(line for line in out.splitlines() if line)


def test_fold_takes_an_integration_merge_into_the_octopus(tmp_path: Path) -> None:
    lab = build("integ", tmp_path / "lab")
    before = _last_op(lab)
    code, out, err = _octopus(lab.fork, "fold", "--dry-run")
    assert code == 0, err
    assert _last_op(lab) == before
    code, out, err = _octopus(lab.fork, "fold")
    assert code == 0, err
    assert out["deleted"] == ["integ/alpha-beta"]
    assert [f.split(" ", 1)[1] for f in out["folded"]] == ["integrate: alpha + beta"]
    assert _parents(lab, "octopus") == ["alpha: tune k2", "beta: tune k2", "gamma: tune k8"]
    assert _octopus_k2(lab) == "k2 = alpha+beta"
    assert pj(lab.fork, "log", "-r", "conflicts()", "--no-graph") == ""
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "the octopus resolves conflicts between its topics in config.txt" in result.stdout


def test_fold_keeps_a_merge_with_work_of_its_own(tmp_path: Path) -> None:
    lab = build("integ", tmp_path / "lab")
    pj(lab.fork, "new", "integ/alpha-beta")
    (lab.fork / "extra.txt").write_text("lane work\n")
    pj(lab.fork, "squash")
    pj(lab.fork, "new", "octopus")
    code, out, _ = _octopus(lab.fork, "fold")
    assert code == 1
    assert "integrate: alpha + beta: changes extra.txt" in str(out["refused"])
    code, out, err = _octopus(lab.fork, "fold", "--include", "integ/alpha-beta")
    assert code == 0, err
    result = _octopus_check(lab)
    assert "changes extra.txt, which no conflict between its topics explains" in result.stdout


def test_fold_keeps_a_merge_another_workspace_builds_on(tmp_path: Path) -> None:
    lab = build("integ", tmp_path / "lab")
    pj(lab.fork, "workspace", "add", "--name", "w", "-r", "integ/alpha-beta",
       str(tmp_path / "lab" / "w"))
    code, out, _ = _octopus(lab.fork, "fold")
    assert code == 1
    assert "builds on it" in str(out["refused"])


def _add_to_topic(lab: Lab, topic: str, path: str, text: str) -> None:
    pj(lab.fork, "new", topic, "-m", f"{topic}: add {path}")
    (lab.fork / path).parent.mkdir(parents=True, exist_ok=True)
    (lab.fork / path).write_text(text)
    pj(lab.fork, "bookmark", "set", topic, "-r", "@")


def test_check_names_numbered_files_that_collide(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "config", "set", "--repo", "pyjj.octopus.numbered-dirs", '["patches"]')
    _add_to_topic(lab, "alpha", "patches/0002-alpha.patch", "alpha\n")
    _add_to_topic(lab, "beta", "patches/0002-beta.patch", "beta\n")
    _add_to_topic(lab, "gamma", "patches/0003-gamma.patch", "gamma\n")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "alpha", "-d", "beta", "-d", "gamma")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "topics alpha and beta both add number 2 in patches" in result.stdout
    assert "gamma" not in result.stdout.split("PROBLEM", 1)[1]

    def upstream(at: Path) -> None:
        (at / "patches").mkdir(exist_ok=True)
        (at / "patches" / "0003-upstream.patch").write_text("upstream\n")

    lab.upstream_commit("project: a patch of its own", upstream)
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    result = _octopus_check(lab)
    assert (
        "topic gamma adds patches/0003-gamma.patch; trunk() has number 3 as "
        "patches/0003-upstream.patch" in result.stdout
    )


def _pr_lab(tmp_path: Path) -> Lab:
    """alpha's PR branch up/alpha: the lane plus a changeset only upstream takes."""
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "config", "set", "--repo", "pyjj.octopus.pr-only", '[".changeset/*"]')
    code, out, err = _octopus(lab.fork, "pr", "alpha")
    assert code == 0, err
    assert out["branch"] == "up/alpha"
    pj(lab.fork, "new", "up/alpha", "-m", "alpha: changeset")
    (lab.fork / ".changeset").mkdir()
    (lab.fork / ".changeset" / "alpha.md").write_text("alpha\n")
    pj(lab.fork, "bookmark", "set", "up/alpha", "-r", "@")
    pj(lab.fork, "new", "octopus")
    return lab


def _in(lab: Lab, rev: str, path: str) -> bool:
    return path in pj(lab.fork, "file", "list", "-r", rev).splitlines()


def test_a_pr_branch_rides_along_with_its_lane(tmp_path: Path) -> None:
    lab = _pr_lab(tmp_path)
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "up/alpha" not in result.stdout
    (lab.fork / "alpha2.py").write_text("A2 = 2\n")
    pj(lab.fork, "describe", "-m", "alpha: second module")
    code, _, err = _octopus(lab.fork, "move", "alpha")
    assert code == 0, err
    assert pj(lab.fork, "log", "-r", "alpha & ::up/alpha", "--no-graph", "-T", "{{ 'x' }}").strip() == "x"
    assert _in(lab, "up/alpha", "alpha2.py")
    assert not _in(lab, "octopus", ".changeset/alpha.md")


def test_pr_moves_a_review_fix_into_the_lane(tmp_path: Path) -> None:
    lab = _pr_lab(tmp_path)
    pj(lab.fork, "new", "up/alpha", "-m", "alpha: review fix")
    (lab.fork / "alpha.py").write_text(ALPHA_PY.replace("return 1", "return 'one'"))
    pj(lab.fork, "bookmark", "set", "up/alpha", "-r", "@")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "up/alpha has changes the lane and the octopus lack" in result.stdout
    code, out, err = _octopus(lab.fork, "pr", "alpha")
    assert code == 0, err
    assert [m.split(" ", 1)[1] for m in out["moved"]] == ["alpha: review fix"]
    assert pj(lab.fork, "log", "-r", "alpha", "--no-graph", "-T", "{{ subject }}").strip() == (
        "alpha: review fix"
    )
    assert "return 'one'" in pj(lab.fork, "file", "show", "-r", "octopus", "alpha.py")
    assert pj(lab.fork, "log", "-r", "up/alpha", "--no-graph", "-T", "{{ subject }}").strip() == (
        "alpha: changeset"
    )
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout


def test_pr_adopts_an_older_copy_on_trunk(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "config", "set", "--repo", "pyjj.octopus.pr-only", '[".changeset/*"]')
    pj(lab.fork, "new", "main", "-m", "beta: add beta module (upstream copy)")
    beta = pj(lab.fork, "file", "show", "-r", "beta", "beta.py")
    (lab.fork / "beta.py").write_text(beta.replace("BETA_1 = 1", "BETA_1 = 100"))
    (lab.fork / ".changeset").mkdir()
    (lab.fork / ".changeset" / "beta.md").write_text("beta\n")
    pj(lab.fork, "bookmark", "create", "up/beta", "-r", "@")
    pj(lab.fork, "new", "octopus")
    assert "not built on its lane, older copies that drift: up/beta" in _octopus_check(lab).stdout
    code, out, _ = _octopus(lab.fork, "pr", "beta")
    assert code == 1
    assert "--adopt" in str(out["refused"])
    code, out, err = _octopus(lab.fork, "pr", "beta", "--adopt")
    assert code == 0, err
    assert out["adopted"] == [".changeset/beta.md"]
    assert out["differs"] == ["beta.py"]
    assert pj(lab.fork, "log", "-r", "beta & ::up/beta", "--no-graph", "-T", "{{ 'x' }}").strip() == "x"
    assert _in(lab, "up/beta", ".changeset/beta.md")
    assert "BETA_1 = 1\n" in pj(lab.fork, "file", "show", "-r", "up/beta", "beta.py")


def test_check_names_lines_a_sync_resolution_dropped(tmp_path: Path) -> None:
    """Resolving alpha's sync conflict with upstream's side drops the line
    alpha exists to add. The recipe's resolution keeps it: no note."""
    lab = build("sync", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    _resolve_k2(lab, "upstream")
    result = _octopus_check(lab)
    assert "alpha: tune k2 lacks lines it added before its last rebase" in result.stdout
    assert "config.txt: 'k2 = alpha'" in result.stdout
    good = build("sync", tmp_path / "good")
    solve_sync(good)
    assert "lacks lines" not in _octopus_check(good).stdout


RESOLVER = """\
import os, pathlib
# Upstream's side with alpha's k2: what recipe F does by hand.
for side in ("OCTOPUS_LEFT", "OCTOPUS_RIGHT"):
    text = pathlib.Path(os.environ[side]).read_text()
    if "k5 = upstream" in text:
        lines = ["k2 = alpha" if l.startswith("k2 = ") else l for l in text.splitlines()]
        pathlib.Path(os.environ["OCTOPUS_PATH"]).write_text("\\n".join(lines) + "\\n")
"""


def _with_resolver(lab: Lab, glob: str = "config.txt") -> None:
    script = lab.root / "resolve_k2.py"
    script.write_text(RESOLVER)
    pj(lab.fork, "config", "set", "--repo", "pyjj.octopus.resolvers",
       json.dumps([f"{glob} = python3 {script}"]))


def test_resolve_settles_a_sync_with_the_configured_resolver(tmp_path: Path) -> None:
    lab = build("sync-dirty", tmp_path / "lab")
    _with_resolver(lab)
    work = _wc(lab)
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    result = _octopus_check(lab)
    assert "pyjj.octopus.resolvers cover every path" in result.stdout
    assert "fix: octopus.py resolve" in result.stdout
    code, out, err = _octopus(lab.fork, "resolve", "--dry-run")
    assert code == 0, err
    assert pj(lab.fork, "log", "-r", "conflicts()", "--no-graph") != ""
    code, out, err = _octopus(lab.fork, "resolve")
    assert code == 0, err
    assert out["stopped_at"] == "", out
    assert pj(lab.fork, "log", "-r", "conflicts()", "--no-graph") == ""
    assert _wc(lab) == work  # back on the unfinished work commit
    assert check("sync-dirty", lab.root) == []
    assert _octopus_check(lab).returncode == 0


def test_resolve_stops_at_a_path_no_resolver_covers(tmp_path: Path) -> None:
    lab = build("sync", tmp_path / "lab")
    _with_resolver(lab, glob="*.json")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")
    before = _last_op(lab)
    code, out, err = _octopus(lab.fork, "resolve")
    assert code == 0, err
    assert out["stopped_at"].endswith("alpha: tune k2")
    assert out["needs_person"] == ["config.txt"]
    assert "needs a person" in err
    assert _last_op(lab) == before or _on_octopus(lab.fork)


def _good_at(lab: Lab) -> str:
    return pj(lab.fork, "log", "-r", "octopus-good", "--no-graph", "-T", "{{ commit_id }}")


def _check_fix(lab: Lab) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["pyjj", "python", str(_skill_script()), "check", "--fix"],
        cwd=lab.fork, capture_output=True, text=True, check=False,
    )


def _same_tree(lab: Lab, a: str, b: str) -> bool:
    return pj(lab.fork, "diff", "--from", a, "--to", b, "--summary").strip() == ""


def test_check_fix_snapshots_the_octopus_as_octopus_good(tmp_path: Path) -> None:
    lab = build("new-topic", tmp_path / "lab")
    pj(lab.fork, "bookmark", "create", "octopus-good", "-r", "octopus")
    assert "follows every rewrite" in _octopus_check(lab).stdout
    fixed = _check_fix(lab)
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert "fixed: octopus-good = snapshot of the octopus" in fixed.stderr
    first = _good_at(lab)
    assert _same_tree(lab, "octopus", "octopus-good")
    assert pj(lab.fork, "log", "-r", "octopus-good & ::octopus", "--no-graph") == ""
    code, _, err = _octopus(lab.fork, "lane", "delta")
    assert code == 0, err
    result = _octopus_check(lab)
    assert "octopus-good holds an older octopus tree" in result.stdout
    assert "not in the octopus" not in result.stdout
    assert _good_at(lab) == first  # the rewrite left the snapshot alone
    _check_fix(lab)
    assert _good_at(lab) != first
    assert _same_tree(lab, "octopus", "octopus-good")
    # The old snapshot is abandoned, not left visible beside the new one.
    snapshots = pj(lab.fork, "log", "-r", "description(substring:snapshot)", "--no-graph",
                   "-T", "{{ commit_id }}")
    assert len([s for s in snapshots.splitlines() if s]) == 1
    assert "octopus-good" not in _octopus_check(lab).stdout


def test_check_fix_leaves_octopus_good_on_a_conflicted_octopus(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    pj(lab.fork, "bookmark", "create", "octopus-good", "-r", "octopus")
    _check_fix(lab)
    old = _good_at(lab)
    pj(lab.fork, "new", "beta", "-m", "beta: tune k2")
    set_line(lab.fork / "config.txt", "k2", "beta")
    pj(lab.fork, "bookmark", "set", "beta", "-r", "@")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "alpha", "-d", "beta", "-d", "gamma")
    pj(lab.fork, "new", "octopus")
    _check_fix(lab)
    assert _good_at(lab) == old


def test_lane_takes_the_committed_parent(tmp_path: Path) -> None:
    """After `pyjj commit`, the finished commit is @- under an empty @."""
    lab = build("new-topic", tmp_path / "lab")
    pj(lab.fork, "new")
    code, _, err = _octopus(lab.fork, "lane", "delta")
    assert code == 0, err
    assert check("new-topic", lab.root) == []


def test_lane_refuses_a_conflict_and_names_the_topic_to_stack_on(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    set_line(lab.fork / "config.txt", "k2", "alpha2")
    pj(lab.fork, "describe", "-m", "zeta: retune k2")
    before = _last_op(lab)
    code, out, _ = _octopus(lab.fork, "lane", "zeta")
    assert code == 1
    assert "stacked on: alpha" in str(out["refused"])
    assert _last_op(lab) == before
    code, out, err = _octopus(lab.fork, "lane", "zeta", "--onto", "alpha")
    assert code == 0, err
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "zeta: 1 commit(s)" in result.stdout
    assert "stacked on alpha" in result.stdout


def test_move_solves_move_and_updates_an_idle_workspace(tmp_path: Path) -> None:
    lab = build("move", tmp_path / "lab")
    idle = _add_workspace(lab, "idle")
    code, out, err = _octopus(lab.fork, "move", "gamma")
    assert code == 0, err
    assert out["stale_updated"] == ["idle"]
    assert check("move", lab.root) == []
    assert "gamma.md" in pj(idle, "file", "list")
    assert _octopus_check(lab).returncode == 0


def test_move_refuses_a_commit_that_needs_another_topic(tmp_path: Path) -> None:
    lab = build("cross-lane", tmp_path / "lab")
    before = _last_op(lab)
    code, out, _ = _octopus(lab.fork, "move", "beta")
    assert code == 1
    assert "stack beta on that one" in str(out["refused"])
    assert _last_op(lab) == before


def test_check_refuses_changes_in_the_octopus(tmp_path: Path) -> None:
    lab = build("squash", tmp_path / "lab")
    pj(lab.fork, "squash", "--from", "@", "--into", "octopus", "notes.txt")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "changes notes.txt, which no conflict between its topics explains" in result.stdout
    assert "--into TOPIC notes.txt" in result.stdout


def _octopus_k2(lab: Lab) -> str:
    text = pj(lab.fork, "file", "show", "-r", "octopus", "config.txt")
    return next(line for line in text.splitlines() if line.startswith("k2 = "))


def test_a_resolution_in_the_octopus_survives_rewrites(tmp_path: Path) -> None:
    """jj re-applies a merge's own diff on every rebase of it, so the
    resolution is made once: not after a move, not after a sync."""
    lab = build("collide", tmp_path / "lab")
    solve_collide(lab)
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "the octopus resolves conflicts between its topics in config.txt" in result.stdout
    assert "topics alpha and beta conflict with each other in config.txt; the octopus resolves it" in result.stdout

    (lab.fork / "gamma.md").write_text("gamma notes\n")
    pj(lab.fork, "describe", "-m", "gamma: notes")
    code, out, err = _octopus(lab.fork, "move", "gamma")
    assert (code, out["octopus_conflicts"]) == (0, []), err

    lab.upstream_commit("project: readme", lambda d: (d / "README.md").write_text("# p\n"))
    solve_sync_clean(lab)
    assert pj(lab.fork, "log", "-r", "conflicts()", "--no-graph", "-T", "{{ 'x' }}") == ""
    assert _octopus_k2(lab) == "k2 = alpha+beta"
    assert _octopus_check(lab).returncode == 0


def solve_sync_clean(lab: Lab) -> None:
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    pj(lab.fork, "rebase", "-b", "octopus", "-d", "trunk()", "--skip-emptied")


def test_a_topic_rewriting_the_resolved_line_conflicts_again(tmp_path: Path) -> None:
    """Only a change to the resolved line itself brings the conflict back,
    and the check then names the octopus, not a lane."""
    lab = build("collide", tmp_path / "lab")
    solve_collide(lab)
    pj(lab.fork, "new", "alpha", "-m", "alpha: retune k2")
    set_line(lab.fork / "config.txt", "k2", "alpha2")
    pj(lab.fork, "bookmark", "set", "alpha", "-r", "@")
    pj(lab.fork, "rebase", "-s", "octopus", "-d", "alpha", "-d", "beta", "-d", "gamma")
    pj(lab.fork, "new", "octopus")
    result = _octopus_check(lab)
    assert result.returncode == 1
    assert "the octopus is conflicted, its topics are not" in result.stdout
    assert "resolve it in the octopus: edit the files in @; pyjj squash" in result.stdout
    _resolve_k2(lab, "alpha2+beta")
    assert _octopus_check(lab).returncode == 0


def test_init_joins_topics_and_keeps_their_conflict_in_the_merge(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "restore")
    for name in ("delta", "epsilon"):
        pj(lab.fork, "new", "main", "-m", f"{name}: tune k5")
        set_line(lab.fork / "config.txt", "k5", name)
        pj(lab.fork, "bookmark", "create", name, "-r", "@")
    code, out, _ = _octopus(lab.fork, "init", "alpha", "beta")
    assert code == 1
    assert "bookmark octopus exists" in str(out["refused"])

    before = _last_op(lab)
    code, out, err = _octopus(lab.fork, "init", "delta", "epsilon", "--octopus", "side", "--dry-run")
    assert (code, out["octopus_conflicts"]) == (0, ["config.txt"]), err
    assert _last_op(lab) == before

    code, out, err = _octopus(lab.fork, "init", "delta", "epsilon", "--octopus", "side")
    assert (code, out["octopus_conflicts"]) == (0, ["config.txt"]), err
    assert "Resolve it in the side: edit them in @, then pyjj squash" in err
    subject = pj(lab.fork, "log", "-r", "side", "--no-graph", "-T", "{{ subject }}").strip()
    assert subject == "side: delta + epsilon"
    assert pj(lab.fork, "log", "-r", "@ & side+", "--no-graph", "-T", "{{ 'x' }}").strip() == "x"


def test_lane_keeps_the_octopus_resolution(tmp_path: Path) -> None:
    lab = build("collide", tmp_path / "lab")
    solve_collide(lab)
    (lab.fork / "delta.py").write_text("DELTA = 1\n")
    pj(lab.fork, "describe", "-m", "delta: add delta module")
    code, out, err = _octopus(lab.fork, "lane", "delta")
    assert (code, out["octopus_conflicts"]) == (0, []), err
    assert _octopus_k2(lab) == "k2 = alpha+beta"
    assert _octopus_check(lab).returncode == 0


def test_a_colliding_topic_lands_and_the_collision_moves_into_the_other_lane(
    tmp_path: Path,
) -> None:
    """Upstream takes alpha: beta's lane now meets alpha's k2 on trunk
    itself. That one conflict is resolved in beta's lane (recipe F), and
    after recipe G the octopus holds nothing of its own."""
    lab = build("collide", tmp_path / "lab")
    solve_collide(lab)

    def land_alpha(at: Path) -> None:
        (at / "alpha.py").write_text((lab.fork / "alpha.py").read_text())
        set_line(at / "config.txt", "k2", "alpha")

    lab.upstream_commit("alpha: add alpha module (#12)", land_alpha)
    solve_sync_clean(lab)
    roots = pj(lab.fork, "log", "-r", "roots(conflicts())", "--no-graph", "-T", "{{ subject }}")
    assert roots.strip() == "beta: tune k2"
    _resolve_k2(lab, "alpha+beta")
    # beta now carries the merged value, so the octopus's resolution of
    # the old collision re-applies onto a clean merge and conflicts.
    result = _octopus_check(lab)
    assert "resolution in config.txt is stale" in result.stdout
    assert "the octopus is conflicted" not in result.stdout
    pj(lab.fork, "restore", "--changes-in", "octopus", "config.txt")
    solve_landed_after_sync(lab)
    result = _octopus_check(lab)
    assert result.returncode == 0, result.stdout
    assert "the octopus resolves" not in result.stdout
    assert _octopus_k2(lab) == "k2 = alpha+beta"


def solve_landed_after_sync(lab: Lab) -> None:
    pj(lab.fork, "simplify-parents", "-r", "octopus")
    pj(lab.fork, "bookmark", "delete", "alpha")


def test_init_refuses_an_octopus_that_is_only_on_a_remote(tmp_path: Path) -> None:
    lab = build("absorb", tmp_path / "lab")
    pj(lab.fork, "git", "push", "--remote", "origin", "-b", "octopus")
    pj(lab.fork, "bookmark", "delete", "octopus")
    code, out, _ = _octopus(lab.fork, "init", "alpha", "beta")
    assert code == 1
    assert "exists only on a remote" in str(out["refused"])


def _apply_series(lab: Lab, where: Path, *series: Path) -> Path:
    """Upstream's main, with each series `git am`-ed on in turn."""
    subprocess.run(["git", "clone", "-q", str(lab.upstream), str(where)], check=True)
    for s in series:
        patches = [str(s / name) for name in (s / "series").read_text().split()]
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "am", "-q", *patches],
            cwd=where, check=True,
        )
    return where


def _tree(lab: Lab, rev: str) -> dict[str, str]:
    files = pj(lab.fork, "file", "list", "-r", rev).split()
    return {f: pj(lab.fork, "file", "show", "-r", rev, f) for f in files}


def _disk(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): p.read_text()
        for p in root.rglob("*") if p.is_file() and ".git" not in p.parts
    }


def test_export_writes_lanes_that_apply_on_todays_trunk(tmp_path: Path) -> None:
    """The lanes sit on an older trunk; each series still applies to the
    new one, alone, and lands the lane's own tree. The collision the
    octopus resolves is listed, not combined."""
    lab = build("collide", tmp_path / "lab")
    solve_collide(lab)
    lab.upstream_commit("project: news", lambda d: (d / "NEWS.md").write_text("news\n"))
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    before = _last_op(lab)
    code, out, err = _octopus(lab.fork, "export", str(tmp_path / "out"))
    assert code == 0, err
    assert _last_op(lab) == before
    assert out["collide"] == [{"topics": ["alpha", "beta"], "files": ["config.txt"]}]
    assert out["lanes"]["alpha"]["patches"] == [
        "0001-alpha-add-alpha-module.patch", "0002-alpha-tune-k2.patch"
    ]
    for topic in ("alpha", "beta", "gamma"):
        got = _disk(_apply_series(lab, tmp_path / f"apply-{topic}", tmp_path / "out" / topic))
        want = _tree(lab, topic)
        want["NEWS.md"] = "news\n"
        assert got == want, topic
    assert json.loads((tmp_path / "out" / "export.json").read_text())["ok"] is True


def test_export_refuses_a_lane_that_no_longer_applies(tmp_path: Path) -> None:
    lab = build("sync", tmp_path / "lab")
    pj(lab.fork, "git", "fetch", "--remote", "upstream")
    code, out, err = _octopus(lab.fork, "export", str(tmp_path / "out"))
    assert code == 1
    assert set(out["stale"]) == {"alpha"}
    assert "sync and resolve" in out["stale"]["alpha"]
    assert "stale: alpha" in err
    assert not (tmp_path / "out" / "alpha").exists()
    assert set(out["lanes"]) == {"beta", "gamma"}


def test_export_writes_a_stacked_lane_against_the_lane_below(tmp_path: Path) -> None:
    lab = build("cross-lane", tmp_path / "lab")
    solve_cross_lane(lab)
    code, out, err = _octopus(lab.fork, "export", str(tmp_path / "out"))
    assert code == 0, err
    assert out["lanes"]["beta"]["on"] == "alpha"
    assert out["lanes"]["beta"]["patches"] == [
        "0001-beta-add-beta-module.patch", "0002-beta-read-k2-as-alpha-sets-it.patch"
    ]
    got = _disk(_apply_series(lab, tmp_path / "apply", tmp_path / "out" / "alpha",
                              tmp_path / "out" / "beta"))
    assert got == _tree(lab, "beta")
