//! Bookmarks and tags. jj keeps both as a `RefTarget` under a name, so
//! one macro writes the two pairs of types; they stay distinct because jj
//! treats them as different concepts.

use pyo3::prelude::*;

use jj_lib::op_store::RefTarget;
use jj_lib::ref_name::RefName;

use crate::ids::PyCommitId;

/// `(removes, adds)` of a conflicted target, `None` for an absent side;
/// both empty for a resolved one.
fn conflict_sides(target: &RefTarget) -> (Vec<Option<PyCommitId>>, Vec<Option<PyCommitId>>) {
    if target.is_resolved() {
        return (Vec::new(), Vec::new());
    }
    let side = |id: &Option<jj_lib::backend::CommitId>| id.clone().map(PyCommitId::from);
    (
        target.removes().map(side).collect(),
        target.adds().map(side).collect(),
    )
}

macro_rules! py_ref {
    (
        $(#[$local_doc:meta])* $local:ident = $local_name:literal,
        $(#[$remote_doc:meta])* $remote:ident = $remote_name:literal
    ) => {
        $(#[$local_doc])*
        #[pyclass(
            name = $local_name,
            module = "pyjj_bindings",
            frozen,
            eq,
            hash,
            from_py_object
        )]
        #[derive(Clone, PartialEq, Eq, Hash)]
        pub struct $local {
            #[pyo3(get)]
            pub name: String,
            /// The commits it points at. More than one means it is
            /// conflicted.
            #[pyo3(get)]
            pub target_ids: Vec<PyCommitId>,
            /// The commits a conflicted one moved *away* from. Empty
            /// unless `has_conflict`. jj lists these as the `-` side,
            /// against `target_ids` as the `+` side.
            #[pyo3(get)]
            pub removed_ids: Vec<PyCommitId>,
            /// Every side of a conflicted target, as jj's
            /// `removed_targets()` and `added_targets()` list them: `None`
            /// where a side is absent (the name did not exist there).
            /// Empty unless `has_conflict`.
            #[pyo3(get)]
            pub removed_targets: Vec<Option<PyCommitId>>,
            #[pyo3(get)]
            pub added_targets: Vec<Option<PyCommitId>>,
            #[pyo3(get)]
            pub has_conflict: bool,
        }

        impl $local {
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

        #[pymethods]
        impl $local {
            fn __repr__(&self) -> String {
                let conflict = if self.has_conflict { "True" } else { "False" };
                format!(concat!($local_name, "({}, conflict={})"), self.name, conflict)
            }
        }

        $(#[$remote_doc])*
        #[pyclass(name = $remote_name, frozen, from_py_object)]
        #[derive(Clone)]
        pub struct $remote {
            #[pyo3(get)]
            pub name: String,
            #[pyo3(get)]
            pub remote: String,
            #[pyo3(get)]
            pub target_ids: Vec<PyCommitId>,
            /// The commits a conflicted one moved *away* from, against
            /// `target_ids` as the side it moved to. Empty unless
            /// `has_conflict`.
            #[pyo3(get)]
            pub removed_ids: Vec<PyCommitId>,
            /// Every side of a conflicted target, as jj's
            /// `removed_targets()` and `added_targets()` list them: `None`
            /// where a side is absent (the name did not exist there).
            /// Empty unless `has_conflict`.
            #[pyo3(get)]
            pub removed_targets: Vec<Option<PyCommitId>>,
            #[pyo3(get)]
            pub added_targets: Vec<Option<PyCommitId>>,
            #[pyo3(get)]
            pub has_conflict: bool,
            /// Whether the local one of the same name follows this one.
            /// Not whether the remote has it: an entry here says that,
            /// tracked or not.
            #[pyo3(get)]
            pub tracked: bool,
        }

        impl $remote {
            pub(crate) fn from_ref(
                symbol: jj_lib::ref_name::RemoteRefSymbol<'_>,
                remote_ref: &jj_lib::op_store::RemoteRef,
            ) -> Self {
                let target = &remote_ref.target;
                let (removed_targets, added_targets) = conflict_sides(target);
                Self {
                    name: symbol.name.as_str().to_string(),
                    remote: symbol.remote.as_str().to_string(),
                    target_ids: target.present_adds().map(PyCommitId::from).collect(),
                    removed_ids: target.present_removes().map(PyCommitId::from).collect(),
                    removed_targets,
                    added_targets,
                    has_conflict: !target.is_resolved(),
                    tracked: remote_ref.is_tracked(),
                }
            }
        }

        #[pymethods]
        impl $remote {
            /// `name@remote`, the way jj writes it.
            #[getter]
            fn symbol(&self) -> String {
                crate::name_pattern::format_ref_symbol(&self.name, Some(&self.remote))
            }

            fn __repr__(&self) -> String {
                format!(concat!($remote_name, "({})"), self.symbol())
            }
        }
    };
}

py_ref! {
    /// A local bookmark: a name pointing at one or more commits.
    ///
    /// More than one target id means the bookmark is conflicted (e.g. moved
    /// differently by concurrent operations) — check `has_conflict`.
    PyBookmark = "Bookmark",
    /// A remote-tracking bookmark: a name on a remote, pointing at commits.
    ///
    /// jj spells these `name@remote`, and prints them beside local
    /// bookmarks wherever a commit's refs are listed. A colocated
    /// repository has a `git` remote, so every exported bookmark has one of
    /// these alongside it.
    PyRemoteBookmark = "RemoteBookmark"
}

py_ref! {
    /// A local tag: a name pointing at one or more commits.
    ///
    /// The same shape as `Bookmark`. Tags are typically populated by `jj git
    /// import` from real Git tags rather than moved by hand, though nothing
    /// here prevents setting them directly. More than one target id means
    /// the tag is conflicted — check `has_conflict`.
    PyTag = "Tag",
    /// A remote tag: a name on a remote, pointing at commits.
    ///
    /// jj spells these `name@remote`, the same as a remote bookmark. A
    /// colocated repository has a `git` remote, so every tag the repository
    /// exported has one of these beside it -- which is what `jj tag list
    /// --all-remotes` prints and a plain listing leaves out.
    PyRemoteTag = "RemoteTag"
}
