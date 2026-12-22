use pyo3::prelude::*;

mod absorb;
mod annotate;
mod bisect;
mod checkout;
mod commit;
mod config;
mod conflicts;
mod converge;
mod debug;
mod errors;
mod evolution;
mod file;
mod fix;
mod gc;
mod git;
mod graph;
mod hunks;
mod ids;
mod name_pattern;
mod opdiff;
mod parse_errors;
mod operation;
mod oplog;
mod refs;
mod repo;
mod revert;
mod revset;
mod rewrite;
mod run;
mod secure_config;
mod settings;
mod source_symbol;
mod merge_tools;
mod text;
mod tree;
mod workspace;

/// The extension behind `pyjj_bindings`; `python/pyjj_bindings` re-exports
/// it and adds the `*_async` siblings.
#[pymodule]
mod _native {
    #[allow(non_upper_case_globals)]
    #[pymodule_export]
    const __version__: &str = env!("CARGO_PKG_VERSION");
    #[pymodule_export]
    const VERSION: &str = env!("CARGO_PKG_VERSION");
    #[pymodule_export]
    use crate::absorb::PyAbsorbStats;
    #[pymodule_export]
    use crate::annotate::PyAnnotationLine;
    #[pymodule_export]
    use crate::bisect::PyBisectStep;
    #[pymodule_export]
    use crate::bisect::PyBisector;
    #[pymodule_export]
    use crate::refs::PyBookmark;
    #[pymodule_export]
    use crate::refs::PyRemoteBookmark;
    #[pymodule_export]
    use crate::checkout::PyCheckoutStats;
    #[pymodule_export]
    use crate::checkout::SnapshotOutcome;
    #[pymodule_export]
    use crate::commit::PyCommit;
    #[pymodule_export]
    use crate::commit::PyReadonlyRepo;
    #[pymodule_export]
    use crate::commit::PyVerification;
    #[pymodule_export]
    use crate::converge::PyConvergeResult;
    #[pymodule_export]
    use crate::converge::PyConvergeTree;
    #[pymodule_export]
    use crate::converge::PyConvergedAuthor;
    #[pymodule_export]
    use crate::converge::PyConvergedDescription;
    #[pymodule_export]
    use crate::converge::PyConvergedParents;
    #[pymodule_export]
    use crate::converge::PyDivergentChange;
    #[pymodule_export]
    use crate::converge::PyTruncatedEvolutionGraph;
    #[pymodule_export]
    use crate::debug::debug_copy_detection;
    #[pymodule_export]
    use crate::debug::debug_fileset;
    #[pymodule_export]
    use crate::debug::debug_index;
    #[pymodule_export]
    use crate::debug::debug_index_changed_paths;
    #[pymodule_export]
    use crate::debug::debug_init_simple;
    #[pymodule_export]
    use crate::debug::debug_local_working_copy;
    #[pymodule_export]
    use crate::debug::debug_object_commit;
    #[pymodule_export]
    use crate::debug::debug_object_file;
    #[pymodule_export]
    use crate::debug::debug_object_operation;
    #[pymodule_export]
    use crate::debug::debug_object_symlink;
    #[pymodule_export]
    use crate::debug::debug_object_tree;
    #[pymodule_export]
    use crate::debug::debug_object_view;
    #[pymodule_export]
    use crate::debug::debug_reindex;
    #[pymodule_export]
    use crate::debug::debug_revset;
    #[pymodule_export]
    use crate::debug::debug_stacked_table;
    #[pymodule_export]
    use crate::debug::debug_tree;
    #[pymodule_export]
    use crate::debug::debug_watchman;
    #[pymodule_export]
    use crate::debug::debug_working_copy;
    #[pymodule_export]
    use crate::errors::BackendError;
    #[pymodule_export]
    use crate::errors::CheckoutError;
    #[pymodule_export]
    use crate::errors::ConfigError;
    #[pymodule_export]
    use crate::errors::CrossWorkspaceError;
    #[pymodule_export]
    use crate::errors::GitExportError;
    #[pymodule_export]
    use crate::errors::GitFetchError;
    #[pymodule_export]
    use crate::errors::GitImportError;
    #[pymodule_export]
    use crate::errors::GitObjectFormatMismatchError;
    #[pymodule_export]
    use crate::errors::GitPushError;
    #[pymodule_export]
    use crate::errors::ImmutableCommitError;
    #[pymodule_export]
    use crate::errors::JjError;
    #[pymodule_export]
    use crate::errors::RepoIndexError;
    #[pymodule_export]
    use crate::errors::RepoInitError;
    #[pymodule_export]
    use crate::errors::RepoLoadError;
    #[pymodule_export]
    use crate::errors::RevsetEvalError;
    #[pymodule_export]
    use crate::errors::RevsetParseError;
    #[pymodule_export]
    use crate::errors::TransactionError;
    #[pymodule_export]
    use crate::errors::WorkingCopyError;
    #[pymodule_export]
    use crate::errors::WorkspaceInitError;
    #[pymodule_export]
    use crate::errors::WorkspaceLoadError;
    #[pymodule_export]
    use crate::evolution::PyEvolutionEntry;
    #[pymodule_export]
    use crate::file::PyFileset;
    #[pymodule_export]
    use crate::tree::PyMergedTree;
    #[pymodule_export]
    use crate::file::parse_file_paths;
    #[pymodule_export]
    use crate::fix::PyFileToFix;
    #[pymodule_export]
    use crate::fix::PyFixSummary;
    #[pymodule_export]
    use crate::git::PyGitExportStats;
    #[pymodule_export]
    use crate::git::absolute_git_url;
    #[pymodule_export]
    use crate::git::PyGitImportStats;
    #[pymodule_export]
    use crate::git::PyImportedRef;
    #[pymodule_export]
    use crate::git::PyGitPushStats;
    #[pymodule_export]
    use crate::graph::PyGraphEdge;
    #[pymodule_export]
    use crate::graph::PyGraphNode;
    #[pymodule_export]
    use crate::graph::PyGraphRenderer;
    #[pymodule_export]
    use crate::hunks::PyHunk;
    #[pymodule_export]
    use crate::hunks::PyUnifiedHunk;
    #[pymodule_export]
    use crate::hunks::changed_line_ranges;
    #[pymodule_export]
    use crate::hunks::content_hunks;
    #[pymodule_export]
    use crate::hunks::diff_hunks;
    #[pymodule_export]
    use crate::hunks::source_symbol_from_line;
    #[pymodule_export]
    use crate::hunks::unified_hunks;
    #[pymodule_export]
    use crate::text::wrapped_lines;
    #[pymodule_export]
    use crate::ids::PyChangeId;
    #[pymodule_export]
    use crate::ids::PyCommitId;
    #[pymodule_export]
    use crate::ids::PyFileId;
    #[pymodule_export]
    use crate::ids::PySignature;
    #[pymodule_export]
    use crate::ids::PyTimestamp;
    #[pymodule_export]
    use crate::ids::PyTreeId;
    #[pymodule_export]
    use crate::merge_tools::PyDiffEditor;
    #[pymodule_export]
    use crate::merge_tools::PyDiffTool;
    #[pymodule_export]
    use crate::merge_tools::PyMergeEditor;
    #[pymodule_export]
    use crate::merge_tools::editor_command;
    #[pymodule_export]
    use crate::name_pattern::PyNamePatterns;
    #[pymodule_export]
    use crate::name_pattern::format_ref_symbol;
    #[pymodule_export]
    use crate::name_pattern::parse_names_or_remote_symbols;
    #[pymodule_export]
    use crate::name_pattern::parse_ref_symbol;
    #[pymodule_export]
    use crate::opdiff::PyModifiedChange;
    #[pymodule_export]
    use crate::opdiff::PyOperationDiff;
    #[pymodule_export]
    use crate::opdiff::PyRefChange;
    #[pymodule_export]
    use crate::opdiff::PyRefTargetSummary;
    #[pymodule_export]
    use crate::operation::PyOperation;
    #[pymodule_export]
    use crate::oplog::PyOpAbandonStats;
    #[pymodule_export]
    use crate::repo::PyCommitBuilder;
    #[pymodule_export]
    use crate::repo::PyTransaction;
    #[pymodule_export]
    use crate::rewrite::PyMoveCommitsStats;
    #[pymodule_export]
    use crate::rewrite::PyRewrittenSignatures;
    #[pymodule_export]
    use crate::run::PyRunPool;
    #[pymodule_export]
    use crate::run::PyRunSlot;
    #[pymodule_export]
    use crate::secure_config::remove_config_dir;
    #[pymodule_export]
    use crate::secure_config::config_dir_owner;
    #[pymodule_export]
    use crate::secure_config::configs_root_dir;
    #[pymodule_export]
    use crate::secure_config::secure_config_file;
    #[pymodule_export]
    use crate::settings::PyConfigLayer;
    #[pymodule_export]
    use crate::settings::PyUserSettings;
    #[pymodule_export]
    use crate::refs::PyRemoteTag;
    #[pymodule_export]
    use crate::refs::PyTag;
    #[pymodule_export]
    use crate::tree::PyDiffEntry;
    #[pymodule_export]
    use crate::tree::PyDiffStat;
    #[pymodule_export]
    use crate::tree::PyConflictDiffHunk;
    #[pymodule_export]
    use crate::tree::PyGitDiffFile;
    #[pymodule_export]
    use crate::workspace::PyGitClone;
    #[pymodule_export]
    use crate::workspace::PyGitImportExportLock;
    #[pymodule_export]
    use crate::workspace::PyWorkspace;
}
