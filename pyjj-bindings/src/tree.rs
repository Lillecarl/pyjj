use futures::StreamExt as _;
use futures::TryStreamExt as _;
use bstr::BString;
use jj_lib::repo::Repo as _;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use jj_lib::backend::{FileId, MergedTreeValue, TreeValue};
use jj_lib::commit::Commit;
use jj_lib::conflict_labels::ConflictLabels;
use jj_lib::copies::{CopyOperation, CopyRecords};
use jj_lib::merge::Merge;
use jj_lib::merged_tree::{MergedTree, TreeDiffEntry};
use jj_lib::repo_path::{RepoPath, RepoPathBuf};

use crate::commit::{PyCommit, PyReadonlyRepo};
use crate::errors::map_backend_err;

/// A path prefix in internal syntax: a file, a directory, or `""` for the
/// root. Raises `ValueError` for a malformed path, and for `.` or `..`
/// components, which no tree jj builds contains.
pub(crate) fn repo_path(path: &str) -> PyResult<RepoPathBuf> {
    let invalid =
        |why: &str| PyValueError::new_err(format!("invalid repository path {path:?}: {why}"));
    let parsed =
        RepoPathBuf::from_internal_string(path).map_err(|err| invalid(&err.to_string()))?;
    if parsed
        .components()
        .any(|c| matches!(c.as_internal_str(), "." | ".."))
    {
        return Err(invalid("`.` and `..` are not path components"));
    }
    Ok(parsed)
}

/// A path a tree edit writes: `repo_path()`, and neither the root nor
/// anything under `.git` or `.jj`, which jj never tracks. Reads take
/// `repo_path()`: asking whether `.git` exists is a fair question. jj_lib asserts on a
/// root path when it writes a tree, and the assertion would surface as a
/// `PanicException`.
pub(crate) fn repo_file_path(path: &str) -> PyResult<RepoPathBuf> {
    let parsed = repo_path(path)?;
    if parsed.is_root() {
        return Err(PyValueError::new_err("empty repository path"));
    }
    if parsed
        .components()
        .any(|c| matches!(c.as_internal_str(), ".git" | ".jj"))
    {
        return Err(PyValueError::new_err(format!(
            "invalid repository path {path:?}: `.git` and `.jj` are reserved"
        )));
    }
    Ok(parsed)
}

/// Look a path up in a merged tree, mapping backend errors the one way
/// every call site already does by hand.
pub(crate) fn tree_value(tree: &MergedTree, path: &RepoPath) -> PyResult<MergedTreeValue> {
    pollster::block_on(tree.path_value(path)).map_err(map_backend_err)
}

/// One changed path between two commits' trees.
#[pyclass(name = "DiffEntry", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyDiffEntry {
    #[pyo3(get)]
    pub path: String,
    /// One of `"added"`, `"removed"`, `"modified"`, `"executable"`,
    /// `"copied"`, `"renamed"`.
    ///
    /// `"executable"` means only the executable bit changed (content
    /// identical) — distinguished from a content `"modified"` by comparing
    /// the resolved file ids on both sides, not just presence. Anything
    /// with an unresolved conflict on either side (or a symlink/tree/
    /// submodule value) falls back to `"modified"`. `"copied"`/`"renamed"`
    /// are only ever produced by `Commit.diff_with_copies()` — plain
    /// `Commit.diff()` never detects copies, so a rename there shows up as
    /// a `"removed"` + `"added"` pair.
    #[pyo3(get)]
    pub status: String,
    /// For `"copied"`/`"renamed"` entries (from `diff_with_copies()`), the
    /// path this entry's content came from. `None` otherwise.
    #[pyo3(get)]
    pub source_path: Option<String>,
    /// The executable bit of the file at `path` after the change (or
    /// before, for a `"removed"` entry) — `None` if this path isn't a
    /// resolvable regular file on either side (e.g. a symlink, a
    /// directory, or a conflict).
    #[pyo3(get)]
    pub executable: Option<bool>,
    /// What the path *is* on each side, as the single character `jj
    /// diff --types` prints: `-` absent, `F` file, `L` symlink, `G`
    /// Git submodule, `C` conflict.
    ///
    /// This is a different question from `status`, which says how the
    /// path changed. A symlink that became a regular file is
    /// `"modified"` with types `L` and `F`.
    #[pyo3(get)]
    pub before_type: String,
    #[pyo3(get)]
    pub after_type: String,
}

/// Resolves `value` to a plain `TreeValue::File`'s `(id, executable)`, or
/// `None` for anything else (conflicted, symlink, tree, submodule, absent).
fn resolved_file(value: &MergedTreeValue) -> Option<(FileId, bool)> {
    match value.as_resolved()?.as_ref()? {
        TreeValue::File { id, executable, .. } => Some((id.clone(), *executable)),
        _ => None,
    }
}

/// jj's `diff_summary_char`: what a path is, in one character.
fn type_char(value: &MergedTreeValue) -> String {
    match value.as_resolved() {
        Some(None) => "-",
        Some(Some(TreeValue::File { .. })) => "F",
        Some(Some(TreeValue::Symlink(_))) => "L",
        Some(Some(TreeValue::GitSubmodule(_))) => "G",
        // A tree cannot appear in a diff, so anything left is a
        // conflict.
        _ => "C",
    }
    .to_string()
}

#[pymethods]
impl PyDiffEntry {
    fn __repr__(&self) -> String {
        match &self.source_path {
            Some(source) => format!("DiffEntry({}, {} -> {})", self.status, source, self.path),
            None => format!("DiffEntry({}, {})", self.status, self.path),
        }
    }
}

/// Path-level diff between `from`'s and `to`'s trees (no file content, no
/// copy/rename detection — every changed path is added/removed/modified; a
/// rename shows up as a "removed" + "added" pair at the two paths). Use
/// `diff_commits_with_copies` for copy/rename-aware diffing.
///
/// `paths`, if given, restricts the diff to those repo-relative paths (and
/// anything under them, if a path names a directory) — like `jj diff
/// <path>...`. `None` (the default) diffs the whole tree, matching
/// `EverythingMatcher`.
pub fn diff_commits(
    from: &DiffSide,
    to: &DiffSide,
    paths: Option<crate::rewrite::PathSpec>,
) -> PyResult<Vec<PyDiffEntry>> {
    diff_trees(&from.tree(), &to.tree(), paths)
}

/// Several commits' trees merged into one, as jj merges them for a diff
/// base: `merge_commit_trees`. A merge's parents give the tree `jj diff
/// -r MERGE` compares against, so a merge that resolves nothing shows no
/// change. No commits give the empty tree, as the root commit has.
///
/// `restored`, `overlaid` and a diff editor give trees no commit has;
/// `CommitBuilder.set_tree()` puts one in a commit.
///
/// It has the diffing methods of `Commit`, and either can stand on
/// either side of one. Trees with the same content are equal.
#[pyclass(name = "MergedTree", module = "pyjj_bindings", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyMergedTree {
    tree: MergedTree,
    /// Empty for a tree no commit has, so it has no copy records.
    commit_ids: Vec<jj_lib::backend::CommitId>,
    /// What a conflict calls a side that comes from here.
    label: String,
}

impl PyMergedTree {
    /// A tree no commit has.
    pub(crate) fn bare(tree: MergedTree) -> Self {
        Self::labelled(tree, String::new())
    }

    /// The same, with what a conflict calls a side from it.
    pub(crate) fn labelled(tree: MergedTree, label: String) -> Self {
        Self { tree, commit_ids: vec![], label }
    }

    pub(crate) fn inner(&self) -> &MergedTree {
        &self.tree
    }
}

/// One side of a diff: a commit's tree, or several merged.
#[derive(FromPyObject)]
pub enum DiffSide {
    Commit(PyCommit),
    Merged(PyMergedTree),
}

impl DiffSide {
    pub(crate) fn tree(&self) -> MergedTree {
        match self {
            Self::Commit(commit) => commit.inner.tree(),
            Self::Merged(merged) => merged.tree.clone(),
        }
    }

    fn store(&self) -> &std::sync::Arc<jj_lib::store::Store> {
        match self {
            Self::Commit(commit) => commit.inner.store(),
            Self::Merged(merged) => merged.tree.store(),
        }
    }

    fn label(&self) -> String {
        match self {
            Self::Commit(commit) => commit.inner.conflict_label(),
            Self::Merged(merged) => merged.label.clone(),
        }
    }

    /// The commits whose copy records the backend holds for this side.
    fn commit_ids(&self) -> Vec<jj_lib::backend::CommitId> {
        match self {
            Self::Commit(commit) => vec![commit.inner.id().clone()],
            Self::Merged(merged) => merged.commit_ids.clone(),
        }
    }
}

/// Copy records between every commit of `from` and every commit of `to`,
/// as `jj diff -r` gathers them between each parent and each head.
fn copy_records(from: &DiffSide, to: &DiffSide) -> PyResult<CopyRecords> {
    let mut records = CopyRecords::default();
    for from_id in from.commit_ids() {
        for to_id in to.commit_ids() {
            let stream = from
                .store()
                .get_copy_records(None, &from_id, &to_id)
                .map_err(map_backend_err)?;
            let found: Vec<_> =
                pollster::block_on(stream.try_collect()).map_err(map_backend_err)?;
            records.add_records(found);
        }
    }
    Ok(records)
}

#[pymethods]
impl PyMergedTree {
    #[new]
    fn new(py: Python<'_>, repo: &PyReadonlyRepo, commits: Vec<PyCommit>) -> PyResult<Self> {
        py.detach(|| {
            let commits: Vec<Commit> = commits.into_iter().map(|c| c.inner).collect();
            let tree = pollster::block_on(jj_lib::rewrite::merge_commit_trees(
                repo.inner.as_ref(),
                &commits,
            ))
            .map_err(map_backend_err)?;
            Ok(Self {
                tree,
                commit_ids: commits.iter().map(|c| c.id().clone()).collect(),
                label: jj_lib::commit::conflict_label_for_commits(&commits),
            })
        })
    }

    fn __eq__(&self, other: &Self) -> bool {
        self.tree.tree_ids() == other.tree.tree_ids()
    }

    /// This tree with `paths` taken from `source`: `restore_tree`. What
    /// `jj restore --from source --into self PATHS` writes, and, from a
    /// commit's parents with the commit as `source`, what `jj split
    /// PATHS` selects.
    #[pyo3(signature = (source, paths=None))]
    fn restored(
        &self,
        py: Python<'_>,
        source: DiffSide,
        paths: Option<crate::rewrite::PathSpec>,
    ) -> PyResult<Self> {
        py.detach(|| {
            let matcher = crate::rewrite::paths_matcher(paths)?;
            pollster::block_on(jj_lib::rewrite::restore_tree(
                &source.tree(),
                &self.tree,
                source.label(),
                self.label.clone(),
                matcher.as_ref(),
            ))
            .map(Self::bare)
            .map_err(map_backend_err)
        })
    }

    /// This tree with the files of `contents` written over it: bytes for
    /// a file's content, `None` to remove it. A file keeps the executable
    /// bit it has in `like`, or here.
    #[pyo3(signature = (contents: "dict[str, bytes | None]", like))]
    fn overlaid(
        &self,
        py: Python<'_>,
        contents: std::collections::HashMap<String, Option<Vec<u8>>>,
        like: DiffSide,
    ) -> PyResult<Self> {
        py.detach(|| {
            crate::rewrite::overlay_contents(self.tree.clone(), Some(&like.tree()), contents)
                .map(Self::bare)
        })
    }

    /// `Commit.diff()`, from this tree.
    #[pyo3(signature = (other, paths=None))]
    fn diff(
        &self,
        py: Python<'_>,
        other: DiffSide,
        paths: Option<crate::rewrite::PathSpec>,
    ) -> PyResult<Vec<PyDiffEntry>> {
        py.detach(|| diff_commits(&DiffSide::Merged(self.clone()), &other, paths))
    }

    /// `Commit.diff_with_copies()`, from this tree.
    #[pyo3(signature = (other, paths=None))]
    fn diff_with_copies(
        &self,
        py: Python<'_>,
        other: DiffSide,
        paths: Option<crate::rewrite::PathSpec>,
    ) -> PyResult<Vec<PyDiffEntry>> {
        py.detach(|| diff_commits_with_copies(&DiffSide::Merged(self.clone()), &other, paths))
    }

    /// `Commit.diff_stats()`, from this tree.
    #[pyo3(signature = (other, settings, paths=None, *, compare: "typing.Literal['exact', 'ignore-all-space', 'ignore-space-change']" = "exact"))]
    fn diff_stats(
        &self,
        py: Python<'_>,
        other: DiffSide,
        settings: &crate::settings::PyUserSettings,
        paths: Option<crate::rewrite::PathSpec>,
        compare: &str,
    ) -> PyResult<Vec<PyDiffStat>> {
        py.detach(|| diff_stats(&DiffSide::Merged(self.clone()), &other, settings, paths, compare))
    }

    /// `Commit.git_diff()`, from this tree.
    #[pyo3(signature = (other, settings, paths=None, *, copies=true))]
    fn git_diff(
        &self,
        py: Python<'_>,
        other: DiffSide,
        settings: &crate::settings::PyUserSettings,
        paths: Option<crate::rewrite::PathSpec>,
        copies: bool,
    ) -> PyResult<Vec<PyGitDiffFile>> {
        py.detach(|| {
            git_diff_files(&DiffSide::Merged(self.clone()), &other, settings, paths, copies)
        })
    }

    /// `Commit.file_kind()`, in this tree.
    #[pyo3(signature = (path) -> "typing.Literal['file', 'symlink', 'dir', 'submodule', 'absent', 'file-conflict', 'other-conflict']")]
    fn file_kind(&self, py: Python<'_>, path: &str) -> PyResult<String> {
        py.detach(|| crate::file::tree_file_kind(&self.tree, path))
    }

    /// The commits merged, in the order given.
    #[getter]
    fn commit_ids(&self) -> Vec<crate::ids::PyCommitId> {
        self.commit_ids.iter().cloned().map(crate::ids::PyCommitId).collect()
    }
}

/// The shared half of `diff_commits`: two trees in, diff entries out.
fn diff_trees(
    from_tree: &MergedTree,
    to_tree: &MergedTree,
    paths: Option<crate::rewrite::PathSpec>,
) -> PyResult<Vec<PyDiffEntry>> {
    let matcher = crate::rewrite::paths_matcher(paths)?;
    let stream = from_tree.diff(to_tree, matcher.as_ref());
    let entries: Vec<TreeDiffEntry> = pollster::block_on(stream.collect());

    entries
        .into_iter()
        .map(|entry| {
            let values = entry.values.map_err(map_backend_err)?;
            let before_file = resolved_file(&values.before);
            let after_file = resolved_file(&values.after);
            let status = match (values.before.is_present(), values.after.is_present()) {
                (false, true) => "added",
                (true, false) => "removed",
                _ => match (&before_file, &after_file) {
                    (Some((bid, bexec)), Some((aid, aexec))) if bid == aid && bexec != aexec => {
                        "executable"
                    }
                    _ => "modified",
                },
            };
            let executable = after_file.or(before_file).map(|(_, executable)| executable);
            Ok(PyDiffEntry {
                path: entry.path.as_internal_file_string().to_string(),
                status: status.to_string(),
                source_path: None,
                executable,
                before_type: type_char(&values.before),
                after_type: type_char(&values.after),
            })
        })
        .collect()
}

/// A commit's changes against its parents merged, the way `jj status`
/// computes them.
pub fn diff_from_parents(
    commit: &PyCommit,
    repo: &PyReadonlyRepo,
    paths: Option<crate::rewrite::PathSpec>,
) -> PyResult<Vec<PyDiffEntry>> {
    let parent_tree = pollster::block_on(commit.inner.parent_tree(repo.inner.index()))
        .map_err(map_backend_err)?;
    diff_trees(&parent_tree, &commit.inner.tree(), paths)
}

/// `jj interdiff --from A --to B`: the difference between two commits'
/// *diffs*, rather than between their contents.
///
/// `jj_lib::rewrite::rebase_to_dest_parent` rebases `from`'s tree onto
/// `to`'s parents, and the answer is that tree diffed against `to`'s. The
/// distinction from a plain diff only shows when the two commits have
/// different parents: a plain diff includes everything that changed
/// between those parents, and this does not.
pub fn interdiff_commits(
    repo: &PyReadonlyRepo,
    from: &PyCommit,
    to: &PyCommit,
    paths: Option<crate::rewrite::PathSpec>,
) -> PyResult<Vec<PyDiffEntry>> {
    let from_tree = pollster::block_on(jj_lib::rewrite::rebase_to_dest_parent(
        repo.inner.index(),
        std::slice::from_ref(&from.inner),
        &to.inner,
    ))
    .map_err(map_backend_err)?;
    diff_trees(&from_tree, &to.inner.tree(), paths)
}

/// Whether `onto` already holds every change `base` -> `tip` makes:
/// applying that change to `onto` with a three-way merge leaves `onto`'s
/// tree as it is. This finds work that reached `onto` as other commits,
/// such as a squash- or rebase-merge. One tree merge, proportional to the
/// paths that differ; nothing is written to the operation log.
///
/// False when `base` -> `tip` changes nothing: every tree contains an
/// empty change, so it is no evidence of a merge.
pub fn contains_changes(onto: &PyCommit, base: &PyCommit, tip: &PyCommit) -> PyResult<bool> {
    if base.inner.tree().tree_ids() == tip.inner.tree().tree_ids() {
        return Ok(false);
    }
    let onto_tree = onto.inner.tree();
    let merged = pollster::block_on(MergedTree::merge(jj_lib::merge::Merge::from_vec(vec![
        (onto_tree.clone(), "onto".to_owned()),
        (base.inner.tree(), "base".to_owned()),
        (tip.inner.tree(), "tip".to_owned()),
    ])))
    .map_err(map_backend_err)?;
    Ok(merged.tree_ids() == onto_tree.tree_ids())
}

/// Like `diff_commits`, but detects copies and renames using the backend's
/// `get_copy_records` (content-similarity-based for the git backend, via
/// `gix`'s tree-diff rewrite tracking — the same mechanism `jj diff --git`
/// and `jj log --summary` use). A rename shows up as a single `"renamed"`
/// entry (`path` = new location, `source_path` = old location) rather than
/// a "removed" + "added" pair; a copy (source still present) shows up as
/// `"copied"`.
///
/// `paths` restricts the diff the same way as `diff_commits`.
pub fn diff_commits_with_copies(
    from: &DiffSide,
    to: &DiffSide,
    paths: Option<crate::rewrite::PathSpec>,
) -> PyResult<Vec<PyDiffEntry>> {
    let copy_records = copy_records(from, to)?;
    let from_tree = from.tree();
    let to_tree = to.tree();
    let matcher = crate::rewrite::paths_matcher(paths)?;
    let stream = from_tree.diff_with_copies(&to_tree, matcher.as_ref(), &copy_records);
    let entries: Vec<_> = pollster::block_on(stream.collect());

    entries
        .into_iter()
        .map(|entry| {
            let values = entry.values.map_err(map_backend_err)?;
            let source_path = entry.path.source.as_ref().map(|(path, _)| path.clone());
            let before_file = resolved_file(&values.before);
            let after_file = resolved_file(&values.after);
            let status = match entry.path.copy_operation() {
                Some(CopyOperation::Copy) => "copied",
                Some(CopyOperation::Rename) => "renamed",
                None => match (values.before.is_present(), values.after.is_present()) {
                    (false, true) => "added",
                    (true, false) => "removed",
                    _ => match (&before_file, &after_file) {
                        (Some((bid, bexec)), Some((aid, aexec)))
                            if bid == aid && bexec != aexec =>
                        {
                            "executable"
                        }
                        _ => "modified",
                    },
                },
            };
            let executable = after_file.or(before_file).map(|(_, executable)| executable);
            Ok(PyDiffEntry {
                path: entry.path.target.as_internal_file_string().to_string(),
                status: status.to_string(),
                source_path: source_path.map(|p| p.as_internal_file_string().to_string()),
                executable,
                before_type: type_char(&values.before),
                after_type: type_char(&values.after),
            })
        })
        .collect()
}

/// Lines and bytes changed at one path, from `Commit.diff_stats()`.
///
/// `added`/`removed` are line counts, and `None` for a binary file --
/// jj counts neither, and prints the byte delta instead. A conflicted
/// file is materialized with markers first, so its markers count as
/// lines the same way they do in `jj diff --stat`.
#[pyclass(name = "DiffStat", frozen, get_all, skip_from_py_object)]
#[derive(Clone)]
pub struct PyDiffStat {
    pub path: String,
    /// Same vocabulary as `DiffEntry.status`, minus `"executable"`: a
    /// mode-only change moves no lines, so it reads as `"modified"`.
    pub status: String,
    pub added: Option<usize>,
    pub removed: Option<usize>,
    /// Size change in bytes, negative when the file shrank.
    pub bytes_delta: isize,
    pub binary: bool,
}

#[pymethods]
impl PyDiffStat {
    fn __repr__(&self) -> String {
        match (self.added, self.removed) {
            (Some(added), Some(removed)) => {
                format!("DiffStat({}, +{added} -{removed})", self.path)
            }
            _ => format!("DiffStat({}, binary {:+})", self.path, self.bytes_delta),
        }
    }
}

/// `jj diff --stat`'s numbers: lines added and removed per path.
///
/// This mirrors `DiffStats::calculate` in `cli/src/diff_util.rs`. Each
/// side is materialized -- so a conflict becomes its marker text -- and
/// the two are compared line by line; every differing hunk contributes
/// its left lines to `removed` and its right lines to `added`.
///
/// Binary is decided the way jj (and git) decide it: a NUL byte in the
/// first 8000 bytes. Such a file reports `None` for both counts.
pub fn diff_stats(
    from: &DiffSide,
    to: &DiffSide,
    settings: &crate::settings::PyUserSettings,
    paths: Option<crate::rewrite::PathSpec>,
    compare: &str,
) -> PyResult<Vec<PyDiffStat>> {
    diff_stats_trees(&from.tree(), &to.tree(), settings, paths, compare)
}

/// `diff_stats` against `commit`'s parents merged, the base `jj diff
/// --stat -r` uses: a merge that resolves nothing counts no lines.
pub fn diff_stats_from_parents(
    commit: &PyCommit,
    repo: &PyReadonlyRepo,
    settings: &crate::settings::PyUserSettings,
    paths: Option<crate::rewrite::PathSpec>,
    compare: &str,
) -> PyResult<Vec<PyDiffStat>> {
    let parent_tree = pollster::block_on(commit.inner.parent_tree(repo.inner.index()))
        .map_err(map_backend_err)?;
    diff_stats_trees(&parent_tree, &commit.inner.tree(), settings, paths, compare)
}

fn diff_stats_trees(
    from_tree: &MergedTree,
    to_tree: &MergedTree,
    settings: &crate::settings::PyUserSettings,
    paths: Option<crate::rewrite::PathSpec>,
    compare: &str,
) -> PyResult<Vec<PyDiffStat>> {
    use jj_lib::conflict_labels::ConflictLabels;
    use jj_lib::conflicts::{
        ConflictMarkerStyle, ConflictMaterializeOptions, materialized_diff_stream,
    };
    use jj_lib::diff::DiffHunkKind;
    use jj_lib::diff_presentation::diff_by_line;
    use jj_lib::merge::Diff;

    let compare_mode = crate::hunks::compare_mode(compare)?;

    let store = from_tree.store();
    let marker_style: ConflictMarkerStyle = settings
        .0
        .get("ui.conflict-marker-style")
        .map_err(crate::errors::map_py_err)?;
    let materialize_options = ConflictMaterializeOptions {
        marker_style,
        marker_len: None,
        merge: store.merge_options().clone(),
    };

    let matcher = crate::rewrite::paths_matcher(paths)?;
    // No copy detection: `jj diff --stat` only runs it when asked, and a
    // rename then reads as a removal plus an addition, which is what the
    // plain `diff()` binding reports too.
    let copy_records = CopyRecords::default();
    let tree_diff = from_tree.diff_with_copies(to_tree, matcher.as_ref(), &copy_records);
    let labels = ConflictLabels::unlabeled();

    pollster::block_on(async {
        let mut stream = Box::pin(materialized_diff_stream(
            store,
            Box::pin(tree_diff),
            Diff::new(&labels, &labels),
        ));
        let mut out = Vec::new();
        while let Some(entry) = stream.next().await {
            let values = entry.values.map_err(map_backend_err)?;
            let status = match (values.before.is_present(), values.after.is_present()) {
                (false, true) => "added",
                (true, false) => "removed",
                _ => "modified",
            };
            let before =
                read_side(entry.path.source(), values.before, &materialize_options).await?;
            let after = read_side(entry.path.target(), values.after, &materialize_options).await?;

            let (added, removed) = if before.is_binary || after.is_binary {
                (None, None)
            } else {
                let diff = diff_by_line([&before.contents, &after.contents], &compare_mode);
                let mut added = 0usize;
                let mut removed = 0usize;
                for hunk in diff.hunks() {
                    if hunk.kind == DiffHunkKind::Different {
                        let [left, right] = hunk.contents[..].try_into().unwrap();
                        removed += left.split_inclusive(|b| *b == b'\n').count();
                        added += right.split_inclusive(|b| *b == b'\n').count();
                    }
                }
                (Some(added), Some(removed))
            };

            out.push(PyDiffStat {
                path: entry.path.target().as_internal_file_string().to_string(),
                status: status.to_string(),
                added,
                removed,
                bytes_delta: after.contents.len() as isize - before.contents.len() as isize,
                binary: before.is_binary || after.is_binary,
            });
        }
        Ok(out)
    })
}

/// One side of a stat entry as bytes, with jj's binary verdict.
///
/// Anything that is not a plain file reads as empty and non-binary,
/// which is how `DiffStats` treats it: a symlink or a submodule moves
/// no lines.
async fn read_side(
    path: &jj_lib::repo_path::RepoPath,
    value: jj_lib::conflicts::MaterializedTreeValue,
    options: &jj_lib::conflicts::ConflictMaterializeOptions,
) -> PyResult<jj_lib::diff_presentation::FileContent<bstr::BString>> {
    use bstr::BString;
    use jj_lib::conflicts::{MaterializedTreeValue, materialize_merge_result_to_bytes};
    use jj_lib::diff_presentation::{FileContent, file_content_for_diff};

    Ok(match value {
        MaterializedTreeValue::File(mut file) => {
            file_content_for_diff(path, &mut file, |content| content)
                .await
                .map_err(map_backend_err)?
        }
        MaterializedTreeValue::FileConflict(conflict) => FileContent {
            is_binary: false,
            contents: BString::from(materialize_merge_result_to_bytes(
                &conflict.contents,
                &conflict.labels,
                options,
            )),
        },
        _ => FileContent {
            is_binary: false,
            contents: BString::default(),
        },
    })
}

/// One changed path with both sides materialized the way `jj diff --git`
/// needs them: the octal mode, the abbreviated blob hash and the content.
///
/// `before_mode` is `None` for an added path and `after_mode` is `None`
/// for a removed one; jj prints `new file mode` / `deleted file mode`
/// from exactly that. The hashes are jj's, truncated to ten characters
/// as jj truncates them, and are `"0000000000"` where there is no file.
#[pyclass(name = "GitDiffFile", frozen)]
pub struct PyGitDiffFile {
    /// The path after the change.
    #[pyo3(get)]
    pub path: String,
    /// The path before the change. Differs from `path` only for a copy
    /// or a rename.
    #[pyo3(get)]
    pub source_path: String,
    /// `"copy"`, `"rename"`, or `None` when the path did not move.
    #[pyo3(get)]
    pub copy_operation: Option<String>,
    #[pyo3(get)]
    pub before_mode: Option<String>,
    #[pyo3(get)]
    pub after_mode: Option<String>,
    #[pyo3(get)]
    pub before_hash: String,
    #[pyo3(get)]
    pub after_hash: String,
    #[pyo3(get)]
    pub before_content: Vec<u8>,
    #[pyo3(get)]
    pub after_content: Vec<u8>,
    /// True when either side looks binary, by jj's rule: a NUL byte in
    /// the first 8000 bytes. jj prints "Binary files ... differ" instead
    /// of hunks for these.
    #[pyo3(get)]
    pub is_binary: bool,
    /// Whether the path held an unresolved conflict before the change,
    /// and whether it holds one after.
    ///
    /// The content is already materialized, so a conflict reads as a
    /// plain file with markers in it and the mode says nothing. jj
    /// names the file by what it was on each side -- `Created conflict
    /// in`, `Resolved conflict in`, `Modified conflict in` -- so the
    /// two sides have to be recorded before the materialization loses
    /// them.
    #[pyo3(get)]
    pub before_conflict: bool,
    #[pyo3(get)]
    pub after_conflict: bool,
    /// Both sides term by term, when either is a file conflict.
    terms: Option<jj_lib::merge::Diff<ConflictTerms>>,
}

/// jj's `DiffContentAsMerge`: a side's content, unmaterialized.
struct ConflictTerms {
    contents: Merge<BString>,
    labels: ConflictLabels,
}

impl ConflictTerms {
    /// The terms of a file conflict; `None` for any other value.
    fn of(value: &jj_lib::conflicts::MaterializedTreeValue) -> Option<Self> {
        match value {
            jj_lib::conflicts::MaterializedTreeValue::FileConflict(file) => Some(Self {
                contents: file.contents.clone(),
                labels: file.labels.clone(),
            }),
            _ => None,
        }
    }

    fn resolved(contents: &[u8]) -> Self {
        Self {
            contents: Merge::resolved(contents.into()),
            labels: ConflictLabels::unlabeled(),
        }
    }

    /// `describe_conflict_term` in jj's `diff_util.rs`, for the term at
    /// `index` of one hunk of this side.
    fn describe(&self, hunk: &Merge<&bstr::BStr>, index: usize) -> String {
        if hunk.is_resolved() {
            return String::new();
        }
        let (name, label) = if index.is_multiple_of(2) {
            ("side", self.labels.get_add(index / 2))
        } else {
            ("base", self.labels.get_remove(index / 2))
        };
        let number = index / 2 + 1;
        match label {
            Some(label) => format!(" {name} #{number} ({label})"),
            None => format!(" {name} #{number}"),
        }
    }
}

/// One region of `GitDiffFile.conflict_hunks()`.
#[pyclass(name = "ConflictDiffHunk", frozen)]
pub struct PyConflictDiffHunk {
    /// `None` for a region with one text on each side: `pairs` then holds
    /// just those. Otherwise jj's name for what happened to the conflict,
    /// such as `Created conflict`.
    #[pyo3(get)]
    pub title: Option<String>,
    /// Whether nothing changed here.
    #[pyo3(get)]
    pub is_matching: bool,
    /// The texts to compare, as `(heading, before, after)`: the conflict's
    /// sides and bases in turn, sides first. A base counts against the
    /// conflict, so what it gains the file loses.
    #[pyo3(get)]
    pub pairs: Vec<(String, Vec<u8>, Vec<u8>)>,
}

/// Whether a materialized tree value was an unresolved conflict, by the
/// same match `jj`'s `basic_diff_file_type` uses.
fn is_conflict(value: &jj_lib::conflicts::MaterializedTreeValue) -> bool {
    use jj_lib::conflicts::MaterializedTreeValue;
    matches!(
        value,
        MaterializedTreeValue::FileConflict(_) | MaterializedTreeValue::OtherConflict { .. }
    )
}

#[pymethods]
impl PyGitDiffFile {
    fn __repr__(&self) -> String {
        format!("GitDiffFile({})", self.path)
    }

    /// `diff.color-words.conflict = "pair"`: the change compared one
    /// conflict term at a time, not as materialized markers. `compare` is
    /// `content_hunks()`'s. `None` when neither side is a file conflict.
    #[pyo3(signature = (compare: "typing.Literal['exact', 'ignore-all-space', 'ignore-space-change']" = "exact"))]
    fn conflict_hunks(&self, compare: &str) -> PyResult<Option<Vec<PyConflictDiffHunk>>> {
        let Some(terms) = &self.terms else {
            return Ok(None);
        };
        let compare = crate::hunks::compare_mode(compare)?;
        let (before, after) = (&terms.before, &terms.after);
        let diff = jj_lib::diff_presentation::diff_by_line(
            before.contents.iter().chain(after.contents.iter()),
            &compare,
        );
        let hunks =
            jj_lib::files::conflict_diff_hunks(diff.hunks(), before.contents.as_slice().len());
        Ok(Some(
            hunks
                .map(|hunk| {
                    let bytes = |text: &bstr::BStr| -> Vec<u8> { text.to_vec() };
                    let is_matching = hunk.kind == jj_lib::diff::DiffHunkKind::Matching;
                    let resolved = hunk.lefts.is_resolved() && hunk.rights.is_resolved();
                    if is_matching || resolved {
                        return PyConflictDiffHunk {
                            title: None,
                            is_matching,
                            pairs: vec![(
                                String::new(),
                                bytes(hunk.lefts.first()),
                                bytes(hunk.rights.first()),
                            )],
                        };
                    }
                    let title = if hunk.lefts.is_resolved() {
                        "Created conflict"
                    } else if hunk.rights.is_resolved() {
                        "Resolved conflict"
                    } else {
                        "Modified conflict"
                    };
                    // The side with fewer terms pads with its first one.
                    let (lefts, rights) = (hunk.lefts.as_slice(), hunk.rights.as_slice());
                    let at = |terms: &[&bstr::BStr], index: usize| {
                        if index < terms.len() { index } else { 0 }
                    };
                    let pairs = (0..lefts.len().max(rights.len()))
                        .map(|index| {
                            let (left, right) = (at(lefts, index), at(rights, index));
                            let heading = format!(
                                "left{} to right{}",
                                before.describe(&hunk.lefts, left),
                                after.describe(&hunk.rights, right),
                            );
                            (heading, bytes(lefts[left]), bytes(rights[right]))
                        })
                        .collect();
                    PyConflictDiffHunk { title: Some(title.to_owned()), is_matching, pairs }
                })
                .collect(),
        ))
    }
}

/// The per-file halves of `jj diff --git`, straight from `jj_lib`'s
/// `git_diff_part`.
///
/// Formatting is left to the caller; what this settles is the part that
/// has to agree with jj -- which mode string, which hash, and what the
/// content is once conflicts are materialized. Pair it with
/// `unified_hunks()` for the hunks.
///
/// `copies` turns on the backend's copy and rename detection, as `jj
/// diff --git` does by default.
pub fn git_diff_files(
    from: &DiffSide,
    to: &DiffSide,
    settings: &crate::settings::PyUserSettings,
    paths: Option<crate::rewrite::PathSpec>,
    copies: bool,
) -> PyResult<Vec<PyGitDiffFile>> {
    let records = if copies { copy_records(from, to)? } else { CopyRecords::default() };
    git_diff_trees(&from.tree(), &to.tree(), from.store(), settings, paths, &records)
}

/// `jj interdiff` between two revision sets, each given as its roots and
/// heads: `get_from_to_trees` in jj's `cli/src/commands/interdiff.rs`.
/// The combined change from `from_roots`' parents to `from_heads` is
/// rebased onto `to_roots`' parents as one diff, not commit by commit.
/// Returns the two trees to compare.
pub fn interdiff_trees(
    repo: &PyReadonlyRepo,
    (from_roots, from_heads): (&[Commit], &[Commit]),
    (to_roots, to_heads): (&[Commit], &[Commit]),
) -> PyResult<(PyMergedTree, PyMergedTree)> {
    use jj_lib::commit::conflict_label_for_commits;
    use jj_lib::merge::{Diff, Merge};
    use jj_lib::rewrite::merge_commit_trees;

    let index = repo.inner.as_ref();
    pollster::block_on(async {
        let from_parents = unique_parents(from_roots).await?;
        let to_parents = unique_parents(to_roots).await?;
        let from_parent_tree = merge_commit_trees(index, &from_parents).await?;
        let to_parent_tree = merge_commit_trees(index, &to_parents).await?;
        let from_tree = merge_commit_trees(index, from_heads).await?;
        let to_tree = merge_commit_trees(index, to_heads).await?;
        let from_tree = MergedTree::merge(Merge::from_diffs(
            (
                to_parent_tree,
                format!("{} (new parents)", conflict_label_for_commits(&to_parents)),
            ),
            [Diff::new(
                (
                    from_parent_tree,
                    format!(
                        "{} (original parents)",
                        conflict_label_for_commits(&from_parents)
                    ),
                ),
                (
                    from_tree,
                    format!(
                        "{} (original revision)",
                        conflict_label_for_commits(from_heads)
                    ),
                ),
            )],
        ))
        .await?;
        // No copy detection: the rebased tree has no commit to ask the
        // backend about, and `jj interdiff` does not detect copies either.
        Ok::<_, jj_lib::backend::BackendError>((
            PyMergedTree::bare(from_tree),
            PyMergedTree::bare(to_tree),
        ))
    })
    .map_err(map_backend_err)
}

/// Parents of `commits`, first occurrence first, so conflict sides keep
/// jj's order.
async fn unique_parents(commits: &[Commit]) -> jj_lib::backend::BackendResult<Vec<Commit>> {
    let mut seen = std::collections::HashSet::new();
    let mut out = vec![];
    for commit in commits {
        for parent in commit.parents().await? {
            if seen.insert(parent.id().clone()) {
                out.push(parent);
            }
        }
    }
    Ok(out)
}

/// The shared half: two trees in, per-file git-diff parts out.
fn git_diff_trees(
    from_tree: &MergedTree,
    to_tree: &MergedTree,
    store: &std::sync::Arc<jj_lib::store::Store>,
    settings: &crate::settings::PyUserSettings,
    paths: Option<crate::rewrite::PathSpec>,
    copy_records: &CopyRecords,
) -> PyResult<Vec<PyGitDiffFile>> {
    use jj_lib::conflicts::{
        ConflictMarkerStyle, ConflictMaterializeOptions, materialized_diff_stream,
    };
    use jj_lib::diff_presentation::unified::git_diff_part;
    use jj_lib::merge::Diff;

    let marker_style: ConflictMarkerStyle = settings
        .0
        .get("ui.conflict-marker-style")
        .map_err(crate::errors::map_py_err)?;
    let materialize_options = ConflictMaterializeOptions {
        marker_style,
        marker_len: None,
        merge: store.merge_options().clone(),
    };

    let matcher = crate::rewrite::paths_matcher(paths)?;
    let tree_diff = from_tree.diff_with_copies(to_tree, matcher.as_ref(), copy_records);
    pollster::block_on(async {
        // A conflicted tree carries the labels its conflict was created
        // with, and jj names the sides of a materialized conflict from
        // them: `%%%%%%% diff from: <commit> "base"`. Unlabeled markers
        // would print `side #1` instead.
        let mut stream = Box::pin(materialized_diff_stream(
            store,
            Box::pin(tree_diff),
            Diff::new(from_tree.labels(), to_tree.labels()),
        ));
        let mut out = Vec::new();
        while let Some(entry) = stream.next().await {
            let values = entry.values.map_err(map_backend_err)?;
            let before_conflict = is_conflict(&values.before);
            let after_conflict = is_conflict(&values.after);
            let before_terms = ConflictTerms::of(&values.before);
            let after_terms = ConflictTerms::of(&values.after);
            let before = git_diff_part(entry.path.source(), values.before, &materialize_options)
                .await
                .map_err(crate::errors::map_py_err)?;
            let after = git_diff_part(entry.path.target(), values.after, &materialize_options)
                .await
                .map_err(crate::errors::map_py_err)?;
            let copy_operation = entry.path.copy_operation().map(|op| {
                match op {
                    CopyOperation::Copy => "copy",
                    CopyOperation::Rename => "rename",
                }
                .to_owned()
            });
            let terms = (before_terms.is_some() || after_terms.is_some()).then(|| {
                let merged = |terms: Option<ConflictTerms>, content: &[u8]| {
                    let mut terms = terms.unwrap_or_else(|| ConflictTerms::resolved(content));
                    terms.contents =
                        jj_lib::files::merge(&terms.contents, &materialize_options.merge);
                    terms
                };
                Diff::new(
                    merged(before_terms, &before.content.contents),
                    merged(after_terms, &after.content.contents),
                )
            });
            out.push(PyGitDiffFile {
                path: entry.path.target().as_internal_file_string().to_string(),
                source_path: entry.path.source().as_internal_file_string().to_string(),
                copy_operation,
                before_mode: before.mode.map(|m| m.to_owned()),
                after_mode: after.mode.map(|m| m.to_owned()),
                before_hash: before.hash,
                after_hash: after.hash,
                is_binary: before.content.is_binary || after.content.is_binary,
                before_content: before.content.contents.into(),
                after_content: after.content.contents.into(),
                before_conflict,
                after_conflict,
                terms,
            });
        }
        Ok(out)
    })
}
