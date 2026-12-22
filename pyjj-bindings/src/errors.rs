use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::pyclass_init::PyClassInitializer;

/// Creates a Python exception class inheriting from `$base`.
///
/// Exception pyclasses need an explicit `#[new]` even when only ever raised
/// from Rust via `new_err`: CPython's error-normalization machinery can call
/// the type itself (e.g. when re-raising or copying an in-flight exception),
/// and without `#[new]` that call fails with "cannot create instances",
/// masking the real error.
macro_rules! py_error {
    ($name:ident, $base:ident) => {
        // `message` lives on the base; a second copy here would shadow
        // its getter, and the stub would show an override.
        #[pyclass(extends = $base, module = "pyjj_bindings")]
        pub struct $name {}

        #[pymethods]
        impl $name {
            #[new]
            #[pyo3(signature = (message, hints=None))]
            fn new(message: String, hints: Option<Vec<String>>) -> PyClassInitializer<Self> {
                PyClassInitializer::from($base::new(message, hints)).add_subclass(Self {})
            }
        }

        impl $name {
            #[allow(dead_code)]
            pub fn new_err(msg: impl Into<String>) -> PyErr {
                PyErr::new::<$name, _>((msg.into(),))
            }

            #[allow(dead_code)]
            pub fn new_err_hinted(msg: impl Into<String>, hints: Vec<String>) -> PyErr {
                PyErr::new::<$name, _>((msg.into(), Some(hints)))
            }
        }
    };
}

// Base exception for all jj errors — must allow subclassing
#[pyclass(subclass, extends = PyException, module = "pyjj_bindings")]
pub struct JjError {
    #[pyo3(get)]
    pub message: String,
    /// What jj prints as `Hint:` lines under the error, in order. A hint
    /// that names a command names `jj`; a CLI prints its own name there.
    #[pyo3(get, set)]
    pub hints: Vec<String>,
}

#[pymethods]
impl JjError {
    #[new]
    #[pyo3(signature = (message, hints=None))]
    fn new(message: String, hints: Option<Vec<String>>) -> Self {
        Self { message, hints: hints.unwrap_or_default() }
    }

    // The arguments carry the hints too, so the default `str()` would
    // print the tuple.
    fn __str__(&self) -> String {
        self.message.clone()
    }
}

/// A rewrite refused because `immutable()` holds one of its commits.
/// `commit_id` is the first such commit, as full hex.
#[pyclass(extends = JjError, module = "pyjj_bindings")]
pub struct ImmutableCommitError {
    #[pyo3(get)]
    pub commit_id: String,
}

#[pymethods]
impl ImmutableCommitError {
    #[new]
    #[pyo3(signature = (message, commit_id, hints=None))]
    fn new(
        message: String,
        commit_id: String,
        hints: Option<Vec<String>>,
    ) -> PyClassInitializer<Self> {
        PyClassInitializer::from(JjError::new(message, hints)).add_subclass(Self { commit_id })
    }
}

impl ImmutableCommitError {
    pub fn new_err(message: String, commit_id: String, hints: Vec<String>) -> PyErr {
        PyErr::new::<ImmutableCommitError, _>((message, commit_id, Some(hints)))
    }
}

impl JjError {
    pub fn new_err(msg: impl Into<String>) -> PyErr {
        PyErr::new::<JjError, _>((msg.into(),))
    }

    pub fn new_err_hinted(msg: impl Into<String>, hints: Vec<String>) -> PyErr {
        PyErr::new::<JjError, _>((msg.into(), Some(hints)))
    }
}

// Repo / store errors
py_error!(RepoInitError, JjError);
py_error!(RepoLoadError, JjError);
py_error!(BackendError, JjError);
py_error!(RepoIndexError, JjError);
py_error!(ConfigError, JjError);

// Transaction errors
py_error!(TransactionError, JjError);
// An undo or redo of an operation another workspace made.
py_error!(CrossWorkspaceError, JjError);

// Workspace errors
py_error!(WorkspaceInitError, JjError);
py_error!(WorkspaceLoadError, JjError);

// Working copy errors
py_error!(WorkingCopyError, JjError);
py_error!(CheckoutError, JjError);

// Revset errors
py_error!(RevsetParseError, JjError);
py_error!(RevsetEvalError, JjError);

// Git errors
py_error!(GitImportError, JjError);
py_error!(GitExportError, JjError);
py_error!(GitFetchError, JjError);
// The remote uses the other object format: jj's clone retries with it.
py_error!(GitObjectFormatMismatchError, JjError);
py_error!(GitPushError, JjError);

/// Converts a `std::error::Error` into a [`PyErr`].
///
/// Use this for generic/caller-input errors that don't fit one of the more
/// specific categories below (e.g. malformed ID strings, bad enum-ish string
/// arguments).
pub fn map_py_err(err: impl std::error::Error) -> PyErr {
    JjError::new_err(error_chain_body(&err))
}

/// Why an operation name does not resolve, with jj's hint when it names
/// several (`opset_resolution_error_hint` in jj's `command_error.rs`).
pub fn map_op_name_err(err: jj_lib::op_walk::OpsetEvaluationError) -> PyErr {
    use jj_lib::object_id::ObjectId as _;
    use jj_lib::op_walk::{OpsetEvaluationError, OpsetResolutionError};
    let hints = match &err {
        OpsetEvaluationError::OpsetResolution(OpsetResolutionError::MultipleOperations {
            candidates,
            ..
        }) => {
            let ids: Vec<String> = candidates
                .iter()
                .map(|id| id.hex()[..12].to_owned())
                .collect();
            vec![format!(
                "Try specifying one of the operations by ID: {}",
                ids.join(", ")
            )]
        }
        _ => vec![],
    };
    JjError::new_err_hinted(error_chain_body(&err), hints)
}

/// The message and its source chain, as jj prints an error: inline when
/// the chain has one link, numbered when it has several. jj_lib keeps the
/// reason in `#[source]`, so the top message alone often says only what
/// failed, not why.
pub fn error_chain_body(top: &dyn std::error::Error) -> String {
    format!("{top}{}", error_causes(top.source()))
}

/// jj's `print_error_sources`: `first` and what it stems from, each line
/// after the message it explains.
pub fn error_causes(first: Option<&dyn std::error::Error>) -> String {
    let chain: Vec<String> = std::iter::successors(first, |err| err.source())
        .map(ToString::to_string)
        .collect();
    match &chain[..] {
        [] => String::new(),
        [only] => format!("\nCaused by: {only}"),
        several => several
            .iter()
            .enumerate()
            .fold("\nCaused by:".to_owned(), |body, (index, link)| {
                format!("{body}\n{}: {link}", index + 1)
            }),
    }
}

/// Generates a `map_*_err(err) -> PyErr` helper for a specific error subclass.
macro_rules! map_err_as {
    ($fn_name:ident, $error:ident) => {
        pub fn $fn_name(err: impl std::error::Error) -> PyErr {
            $error::new_err(error_chain_body(&err))
        }
    };
}

map_err_as!(map_backend_err, BackendError);
map_err_as!(map_index_err, RepoIndexError);
map_err_as!(map_config_err, ConfigError);
map_err_as!(map_transaction_err, TransactionError);
map_err_as!(map_workspace_init_err, WorkspaceInitError);
map_err_as!(map_workspace_load_err, WorkspaceLoadError);
map_err_as!(map_repo_load_err, RepoLoadError);
map_err_as!(map_revset_eval_err, RevsetEvalError);
map_err_as!(map_checkout_err, CheckoutError);
map_err_as!(map_working_copy_err, WorkingCopyError);
map_err_as!(map_git_import_err, GitImportError);
map_err_as!(map_git_export_err, GitExportError);
map_err_as!(map_git_fetch_err, GitFetchError);
map_err_as!(map_git_push_err, GitPushError);

/// Extension trait for `Result<T, E>` to convert to `PyResult<T>`.
#[allow(dead_code)]
pub trait IntoPyResult<T> {
    fn map_py_err(self) -> PyResult<T>;
}

impl<T, E: std::error::Error + 'static> IntoPyResult<T> for Result<T, E> {
    fn map_py_err(self) -> PyResult<T> {
        self.map_err(map_py_err)
    }
}
