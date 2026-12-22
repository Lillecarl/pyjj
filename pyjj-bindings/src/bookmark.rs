use pyo3::prelude::*;

use jj_lib::op_store::RefTarget;
use jj_lib::ref_name::RefName;

use crate::ids::PyCommitId;

/// A local bookmark: a name pointing at one or more commits.
///
/// More than one target id means the bookmark is conflicted (e.g. moved
/// differently by concurrent operations) — check `has_conflict`.
#[pyclass(
    name = "Bookmark",
    module = "pyjj_bindings",
    frozen,
    eq,
    hash,
    from_py_object
)]
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct PyBookmark {
    #[pyo3(get)]
    pub name: String,
    /// The commits the bookmark points at. More than one means it is
    /// conflicted.
    #[pyo3(get)]
    pub target_ids: Vec<PyCommitId>,
    /// The commits a conflicted bookmark moved *away* from. Empty
    /// unless `has_conflict`. jj prints these as the `-` side when it
    /// lists a conflicted bookmark, against `target_ids` as the `+`
    /// side.
    #[pyo3(get)]
    pub removed_ids: Vec<PyCommitId>,
    /// Every side of a conflicted target, as jj's `removed_targets()`
    /// and `added_targets()` list them: `None` where a side is absent
    /// (the bookmark did not exist there). Empty unless `has_conflict`.
    #[pyo3(get)]
    pub removed_targets: Vec<Option<PyCommitId>>,
    #[pyo3(get)]
    pub added_targets: Vec<Option<PyCommitId>>,
    #[pyo3(get)]
    pub has_conflict: bool,
}

impl PyBookmark {
    pub(crate) fn from_target(name: &RefName, target: &RefTarget) -> Self {
        let (removed_targets, added_targets) = conflict_sides(target);
        Self {
            name: name.as_str().to_string(),
            target_ids: target.present_adds().map(PyCommitId::from).collect(),
            removed_ids: target.present_removes().map(PyCommitId::from).collect(),
            removed_targets,
            added_targets,
            has_conflict: !target.is_resolved(),
        }
    }
}

/// `(removes, adds)` of a conflicted target, `None` for an absent side;
/// both empty for a resolved one.
pub(crate) fn conflict_sides(
    target: &RefTarget,
) -> (Vec<Option<PyCommitId>>, Vec<Option<PyCommitId>>) {
    if target.is_resolved() {
        return (Vec::new(), Vec::new());
    }
    let side = |id: &Option<jj_lib::backend::CommitId>| id.clone().map(PyCommitId::from);
    (
        target.removes().map(side).collect(),
        target.adds().map(side).collect(),
    )
}

#[pymethods]
impl PyBookmark {
    fn __repr__(&self) -> String {
        let conflict = if self.has_conflict { "True" } else { "False" };
        format!("Bookmark({}, conflict={conflict})", self.name)
    }
}

/// A remote-tracking bookmark: a name on a remote, pointing at commits.
///
/// jj spells these `name@remote`, and prints them beside local
/// bookmarks wherever a commit's refs are listed. A colocated
/// repository has a `git` remote, so every exported bookmark has one of
/// these alongside it.
#[pyclass(name = "RemoteBookmark", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyRemoteBookmark {
    #[pyo3(get)]
    pub name: String,
    #[pyo3(get)]
    pub remote: String,
    #[pyo3(get)]
    pub target_ids: Vec<PyCommitId>,
    /// The commits a conflicted remote bookmark moved *away* from,
    /// against `target_ids` as the side it moved to. Empty unless
    /// `has_conflict`.
    #[pyo3(get)]
    pub removed_ids: Vec<PyCommitId>,
    /// Every side of a conflicted target, as jj's `removed_targets()`
    /// and `added_targets()` list them: `None` where a side is absent
    /// (the bookmark did not exist there). Empty unless `has_conflict`.
    #[pyo3(get)]
    pub removed_targets: Vec<Option<PyCommitId>>,
    #[pyo3(get)]
    pub added_targets: Vec<Option<PyCommitId>>,
    #[pyo3(get)]
    pub has_conflict: bool,
    /// Whether the local bookmark of the same name follows this one.
    #[pyo3(get)]
    pub tracked: bool,
}

#[pymethods]
impl PyRemoteBookmark {
    /// `name@remote`, the way jj writes it.
    #[getter]
    fn symbol(&self) -> String {
        crate::name_pattern::format_ref_symbol(&self.name, Some(&self.remote))
    }

    fn __repr__(&self) -> String {
        format!("RemoteBookmark({})", self.symbol())
    }
}
