use std::collections::HashMap;

use pyo3::prelude::*;

use jj_lib::absorb::{AbsorbSource, absorb_hunks, split_hunks_to_trees};
use jj_lib::repo::{MutableRepo, Repo as _};

use crate::commit::PyCommit;
use crate::errors::{JjError, map_py_err};
use crate::repo::PyTransaction;
use crate::rewrite::{overlay_contents, paths_matcher};
use crate::settings::PyUserSettings;

/// Result of `Transaction.absorb()`: which commits `jj absorb` touched.
#[pyclass(name = "AbsorbStats", frozen, get_all)]
pub struct PyAbsorbStats {
    /// The rewritten source commit with the absorbed hunks removed, or
    /// `None` if it was abandoned (all its changes were absorbed and it had
    /// no description) or nothing was moved out of it at all.
    source: Option<PyCommit>,
    /// The rewritten destination commits that hunks were absorbed into, in
    /// forward topological order (does not include `source`).
    destinations: Vec<PyCommit>,
    /// Number of descendant commits rebased as a side effect (not counting
    /// `destinations` themselves).
    num_rebased: usize,
}

/// `jj absorb`: splits the changes in `source` and moves each hunk into the
/// closest ancestor (among `destinations`) where the corresponding lines
/// were last modified, based on the same file-annotation machinery
/// `Commit.annotate()` uses. `source` is abandoned if every hunk was
/// absorbed away and it has no description, matching the CLI's own rule.
///
/// `destinations` is a revset expression (default `"mutable()"`, same as
/// the CLI) restricting which ancestors of `source` are eligible; `paths`
/// restricts which files are considered (default: all of them). Hunks that
/// can't be unambiguously attributed to a single destination are left
/// alone in `source`.
///
/// `check_immutable` adds jj's own policy check on the destinations a
/// hunk actually lands in. It is off by default, because it needs the
/// `immutable()` alias from jj's bundled `revsets.toml` and this is a
/// primitive, not the CLI. pyjj-cli turns it on.
///
/// `selections` is `--tool`'s diff-editor result, the same per-path map
/// `split_selected_edited` takes: only what it changes against `source`'s
/// parent is considered for absorption.
pub fn absorb(
    tx: &PyTransaction,
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    source_commit: &PyCommit,
    destinations: &str,
    paths: Option<crate::rewrite::PathSpec>,
    check_immutable: bool,
    selections: Option<HashMap<String, Option<Vec<u8>>>>,
) -> PyResult<PyAbsorbStats> {
    let matcher = paths_matcher(paths)?;
    let destinations_expr = crate::revset::resolve_revset(
        mut_repo,
        tx.workspace_root(),
        tx.workspace_name(),
        settings,
        destinations,
        None,
    )?;

    let source = match selections {
        None => pollster::block_on(AbsorbSource::from_commit(
            mut_repo,
            source_commit.inner.clone(),
        )),
        Some(selections) => {
            let commit = &source_commit.inner;
            let parent_tree =
                pollster::block_on(commit.parent_tree(mut_repo.index())).map_err(map_py_err)?;
            let selected = overlay_contents(parent_tree.clone(), Some(&commit.tree()), selections)?;
            if selected.tree_ids() == parent_tree.tree_ids() {
                return Err(JjError::new_err("No changes selected"));
            }
            pollster::block_on(AbsorbSource::from_tree(
                commit.clone(),
                selected,
                parent_tree,
            ))
        }
    }
    .map_err(map_py_err)?;
    let selected_trees = pollster::block_on(split_hunks_to_trees(
        mut_repo,
        &source,
        &destinations_expr,
        matcher.as_ref(),
    ))
    .map_err(map_py_err)?;
    if check_immutable {
        // The destinations that actually receive a hunk, which is
        // narrower than the candidate set: a candidate nothing lands in
        // is never rewritten, so jj does not check it either.
        crate::rewrite::check_rewritable(
            mut_repo,
            tx.workspace_root(),
            tx.workspace_name(),
            settings,
            selected_trees.target_commits.keys().cloned().collect(),
        )?;
    }
    let stats = pollster::block_on(absorb_hunks(
        mut_repo,
        &source,
        selected_trees.target_commits,
    ))
    .map_err(map_py_err)?;

    Ok(PyAbsorbStats {
        source: stats
            .rewritten_source
            .map(|inner| PyCommit { inner, _repo: None }),
        destinations: stats
            .rewritten_destinations
            .into_iter()
            .map(|inner| PyCommit { inner, _repo: None })
            .collect(),
        num_rebased: stats.num_rebased,
    })
}
