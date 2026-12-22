//! External merge and diff tools: a port of `cli/src/merge_tools/` in jj
//! (`mod.rs`, `external.rs`, `diff_working_copies.rs`), which no library
//! crate offers. jj's built-in TUI is left out; asking for it is an error
//! that says so.
//!
//! A tool works on trees. Both sides of a diff are checked out by jj's
//! own `TreeState`, so executable bits, symlinks and conflicts reach the
//! tool and come back.

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};
use std::sync::{Arc, LazyLock};

use futures::StreamExt as _;
use jj_lib::backend::{CopyId, FileId, MergedTreeValue, MergedTreeValueExt as _, TreeValue};
use jj_lib::config::{ConfigGetError, ConfigGetResultExt as _, ConfigNamePathBuf};
use jj_lib::conflicts::{
    ConflictMarkerStyle, ConflictMaterializeOptions, MIN_CONFLICT_MARKER_LEN,
    MaterializedFileConflictValue, choose_materialized_conflict_marker_len,
    materialize_merge_result_to_bytes, try_materialize_file_conflict_value, update_from_content,
};
use jj_lib::fsmonitor::FsmonitorSettings;
use jj_lib::gitignore::GitIgnoreFile;
use jj_lib::local_working_copy::{
    EolConversionMode, ExecChangeSetting, TreeState, TreeStateError, TreeStateSettings,
};
use jj_lib::matchers::{EverythingMatcher, Matcher, NothingMatcher};
use jj_lib::merge::{Diff, Merge};
use jj_lib::merged_tree::{MergedTree, TreeDiffEntry};
use jj_lib::merged_tree_builder::MergedTreeBuilder;
use jj_lib::repo_path::{InvalidRepoPathError, RepoPath, RepoPathBuf};
use jj_lib::settings::UserSettings;
use jj_lib::store::Store;
use jj_lib::working_copy::{CheckoutError, SnapshotError, SnapshotOptions};
use pyo3::prelude::*;
use regex::Regex;
use tempfile::TempDir;
use thiserror::Error;

use crate::errors::{JjError, error_causes};
use crate::rewrite::{PathSpec, paths_matcher};
use crate::settings::PyUserSettings;
use crate::tree::{DiffSide, PyMergedTree};

const BUILTIN: &str = ":builtin";

// ---- configuration ---------------------------------------------------------

/// `CommandNameAndArgs` in jj's `cli/src/config.rs`.
#[derive(Clone, Debug, serde::Deserialize)]
#[serde(untagged)]
enum CommandNameAndArgs {
    String(String),
    Vec(Vec<String>),
    Structured {
        env: HashMap<String, String>,
        command: Vec<String>,
    },
}

impl CommandNameAndArgs {
    fn split(&self) -> (String, Vec<String>) {
        let words: Vec<String> = match self {
            Self::String(text) => {
                let quoted = (text.contains('"') || text.contains('\''))
                    .then(|| shlex::split(text))
                    .flatten();
                quoted.unwrap_or_else(|| text.split(' ').map(ToOwned::to_owned).collect())
            }
            Self::Vec(words) | Self::Structured { command: words, .. } => words.clone(),
        };
        let mut words = words.into_iter();
        (words.next().unwrap_or_default(), words.collect())
    }

    /// The text itself, where a plain string was given: it may name a
    /// configured tool.
    fn as_str(&self) -> Option<&str> {
        match self {
            Self::String(text) => Some(text),
            _ => None,
        }
    }

    fn display(&self) -> String {
        match self {
            Self::String(text) => text.clone(),
            Self::Vec(words) | Self::Structured { command: words, .. } => words.join(" "),
        }
    }
}

/// `ExternalMergeTool`: a `[merge-tools.<name>]` table.
#[derive(Clone, Debug, serde::Deserialize)]
#[serde(default, rename_all = "kebab-case")]
struct ExternalMergeTool {
    program: String,
    diff_args: Vec<String>,
    diff_expected_exit_codes: Vec<i32>,
    diff_invocation_mode: DiffToolMode,
    diff_do_chdir: bool,
    edit_args: Vec<String>,
    edit_invocation_mode: DiffToolMode,
    merge_args: Vec<String>,
    merge_conflict_exit_codes: Vec<i32>,
    merge_tool_edits_conflict_markers: bool,
    conflict_marker_style: Option<ConflictMarkerStyle>,
}

#[derive(serde::Deserialize, Copy, Clone, Debug, Eq, PartialEq)]
#[serde(rename_all = "kebab-case")]
enum DiffToolMode {
    Dir,
    FileByFile,
}

impl Default for ExternalMergeTool {
    fn default() -> Self {
        let sides = || ["$left", "$right"].map(ToOwned::to_owned).to_vec();
        Self {
            program: String::new(),
            diff_args: sides(),
            diff_expected_exit_codes: vec![0],
            diff_invocation_mode: DiffToolMode::Dir,
            diff_do_chdir: true,
            edit_args: sides(),
            edit_invocation_mode: DiffToolMode::Dir,
            merge_args: vec![],
            merge_conflict_exit_codes: vec![],
            merge_tool_edits_conflict_markers: false,
            conflict_marker_style: None,
        }
    }
}

/// What a setting such as `ui.diff-editor` or a `--tool` names.
enum Named {
    /// A name with a leading `:`, which jj itself implements.
    Builtin(String),
    /// The tool, and the text an error names it by.
    External(Box<ExternalMergeTool>, String),
}

impl Named {
    /// `with_name` in jj: `name` is a builtin, a configured tool, or a
    /// program.
    fn with_name(settings: &UserSettings, name: &str) -> Result<Self, ConfigGetError> {
        if name.starts_with(':') {
            return Ok(Self::Builtin(name.to_owned()));
        }
        let tool = configured_tool(settings, name)?.unwrap_or_else(|| ExternalMergeTool {
            program: name.to_owned(),
            ..Default::default()
        });
        Ok(Self::External(Box::new(tool), name.to_owned()))
    }

    /// `from_settings` in jj: `key` holds a name, or a command whose
    /// arguments go into `args_of`. `None` when it is unset.
    fn from_settings(
        settings: &UserSettings,
        key: &'static str,
        args_of: fn(&mut ExternalMergeTool) -> &mut Vec<String>,
    ) -> Result<Option<Self>, ConfigGetError> {
        let Some(command) = settings.get::<CommandNameAndArgs>(key).optional()? else {
            return Ok(None);
        };
        if let Some(text) = command.as_str() {
            if text.starts_with(':') {
                return Ok(Some(Self::Builtin(text.to_owned())));
            }
            if let Some(tool) = configured_tool(settings, text)? {
                return Ok(Some(Self::External(Box::new(tool), text.to_owned())));
            }
        }
        let (program, args) = command.split();
        let mut tool = ExternalMergeTool { program, ..Default::default() };
        if !args.is_empty() {
            *args_of(&mut tool) = args;
        }
        Ok(Some(Self::External(Box::new(tool), command.display())))
    }
}

fn configured_tool(
    settings: &UserSettings,
    name: &str,
) -> Result<Option<ExternalMergeTool>, ConfigGetError> {
    let key = ConfigNamePathBuf::from_iter(["merge-tools", name]);
    let Some(mut tool) = settings.get::<ExternalMergeTool>(&key).optional()? else {
        return Ok(None);
    };
    if tool.program.is_empty() {
        tool.program = name.to_owned();
    }
    Ok(Some(tool))
}

fn config_failed(err: ConfigGetError) -> PyErr {
    JjError::new_err(format!(
        "Failed to load tool configuration{}",
        error_causes(Some(&err))
    ))
}

fn marker_style(settings: &UserSettings) -> PyResult<ConflictMarkerStyle> {
    settings.get("ui.conflict-marker-style").map_err(config_failed)
}

// Not interested in $UPPER_CASE_VARIABLES
static VARIABLE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\$[a-z0-9_]+\b").unwrap());

type Variables = HashMap<&'static str, OsString>;

fn interpolate(args: &[String], variables: &Variables) -> Vec<OsString> {
    args.iter()
        .map(|arg| {
            let mut out = OsString::new();
            let mut end = 0;
            for found in VARIABLE.find_iter(arg) {
                if let Some(value) = variables.get(&found.as_str()[1..]) {
                    out.push(&arg[end..found.start()]);
                    out.push::<&OsStr>(value);
                    end = found.end();
                }
            }
            out.push(&arg[end..]);
            out
        })
        .collect()
}

fn uses_variable(args: &[String], name: &str) -> bool {
    args.iter()
        .flat_map(|arg| VARIABLE.find_iter(arg))
        .any(|found| &found.as_str()[1..] == name)
}

/// `ui.editor` as a program to run on `path`, for one that asks for it at
/// `line`: `TextEditor::edit_file` in jj's `description_util.rs`. Returns
/// the setting as jj names it in an error, the arguments with the program
/// first, and what to add to the environment.
#[pyfunction]
pub fn editor_command(
    settings: &PyUserSettings,
    path: &str,
    line: usize,
) -> PyResult<(String, Vec<OsString>, HashMap<String, String>)> {
    let command: CommandNameAndArgs = settings
        .0
        .get("ui.editor")
        .map_err(crate::errors::map_config_err)?;
    let (program, args) = command.split();
    let variables = HashMap::from([("path", path.into()), ("line", line.to_string().into())]);
    let mut argv = interpolate(&[program], &variables);
    argv.extend(interpolate(&args, &variables));
    if !uses_variable(&args, "path") {
        argv.push(path.into());
    }
    let env = match &command {
        CommandNameAndArgs::Structured { env, .. } => env.clone(),
        _ => HashMap::new(),
    };
    Ok((command.display(), argv, env))
}

// ---- running a tool --------------------------------------------------------

#[derive(Debug, Error)]
enum ToolError {
    #[error("Error setting up temporary directory")]
    SetUpDir(#[source] io::Error),
    #[error("Error executing '{program}' (run with --debug to see the exact invocation)")]
    FailedToExecute {
        program: String,
        #[source]
        source: io::Error,
    },
    #[error("Tool exited with {0} (run with --debug to see the exact invocation)")]
    Aborted(ExitStatus),
    #[error(
        "Tool exited with {0}, but did not produce valid conflict markers (run with --debug to \
         see the exact invocation)"
    )]
    InvalidConflictMarkers(ExitStatus),
    #[error("I/O error")]
    Io(#[source] io::Error),
    #[error("Failed to write directories to diff")]
    Checkout(#[from] CheckoutError),
    #[error(transparent)]
    TreeState(#[from] TreeStateError),
    #[error("Failed to snapshot changes")]
    Snapshot(#[from] SnapshotError),
    #[error(transparent)]
    Backend(#[from] jj_lib::backend::BackendError),
    #[error(transparent)]
    InvalidRepoPath(#[from] InvalidRepoPathError),
    #[error("Couldn't find the path {0:?} in this revision")]
    PathNotFound(RepoPathBuf),
    #[error("Couldn't find any conflicts at {0:?} in this revision")]
    NotAConflict(RepoPathBuf),
    #[error(
        "Only conflicts that involve normal files (not symlinks, etc.) are supported. Conflict \
         summary for {path:?}:\n{summary}",
        summary = summary.trim_end()
    )]
    NotNormalFiles { path: RepoPathBuf, summary: String },
    #[error("The conflict at {path:?} has {sides} sides. At most 2 sides are supported.")]
    TooComplicated { path: RepoPathBuf, sides: usize },
    #[error("{path:?} has conflicts in executable bit\n{summary}", summary = summary.trim_end())]
    ExecutableConflict { path: RepoPathBuf, summary: String },
    #[error(
        "The output file is either unchanged or empty after the editor quit (run with --debug to \
         see the exact invocation)."
    )]
    EmptyOrUnchanged,
    /// What a Python callback raised, handed back as it was.
    #[error("{0}")]
    Python(PyErr),
}

impl ToolError {
    /// The error as jj's `command_error.rs` words it under `message`.
    fn under(self, message: &str) -> PyErr {
        let hints = match &self {
            Self::Python(_) => {
                let Self::Python(err) = self else { unreachable!() };
                return err;
            }
            Self::Backend(_) => return crate::errors::map_backend_err(self),
            Self::TooComplicated { .. } => vec![
                "Edit the conflict markers to resolve this, e.g. with `jj resolve --tool :editor`."
                    .to_owned(),
            ],
            Self::ExecutableConflict { .. } => {
                vec!["Use `jj file chmod` to update the executable bit.".to_owned()]
            }
            _ => vec![],
        };
        JjError::new_err_hinted(format!("{message}{}", error_causes(Some(&self))), hints)
    }
}

fn run(program: &str, args: Vec<OsString>) -> Result<ExitStatus, ToolError> {
    Command::new(program)
        .args(args)
        .status()
        .map_err(|source| ToolError::FailedToExecute { program: program.to_owned(), source })
}

// ---- directories to compare ------------------------------------------------

struct DiffDirs {
    // Deletes the directories when dropped.
    temp_dir: TempDir,
    left: TreeState,
    right: TreeState,
    output: Option<TreeState>,
}

impl DiffDirs {
    /// `check_out_trees`: both trees, holding only the files that differ.
    /// `three_way` adds a third directory for the result.
    async fn check_out(
        trees: Diff<&MergedTree>,
        matcher: &dyn Matcher,
        three_way: bool,
        conflict_marker_style: ConflictMarkerStyle,
    ) -> Result<Self, ToolError> {
        let store = trees.before.store();
        let changed: Vec<_> = trees
            .before
            .diff(trees.after, matcher)
            .map(|TreeDiffEntry { path, .. }| path)
            .collect()
            .await;
        let temp_dir = tempfile::Builder::new()
            .prefix("jj-diff-")
            .tempdir()
            .map_err(ToolError::SetUpDir)?;
        let root = temp_dir.path();
        let check_out = async |name: &str, tree: &MergedTree| -> Result<TreeState, ToolError> {
            let files = root.join(name);
            let state = root.join(format!("{name}_state"));
            std::fs::create_dir(&files).map_err(ToolError::SetUpDir)?;
            std::fs::create_dir(&state).map_err(ToolError::SetUpDir)?;
            let settings = TreeStateSettings {
                conflict_marker_style,
                eol_conversion_mode: EolConversionMode::None,
                exec_change_setting: ExecChangeSetting::Auto,
                fsmonitor_settings: FsmonitorSettings::None,
            };
            let mut state = TreeState::init(store.clone(), files, state, &settings)?;
            state.set_sparse_patterns(changed.clone()).await?;
            state.check_out(tree).await?;
            Ok(state)
        };
        let left = check_out("left", trees.before).await?;
        let right = check_out("right", trees.after).await?;
        let output = match three_way {
            true => Some(check_out("output", trees.after).await?),
            false => None,
        };
        Ok(Self { temp_dir, left, right, output })
    }

    fn files(&self) -> &[RepoPathBuf] {
        self.left.sparse_patterns()
    }

    /// `$left`, `$right` and `$output` for `path`, the root for the whole
    /// directories.
    fn variables(&self, path: &RepoPath, relative: bool) -> Result<Variables, ToolError> {
        let locate = |state: &TreeState| -> Result<OsString, ToolError> {
            let base = state.working_copy_path();
            let base = match relative {
                true => base.strip_prefix(self.temp_dir.path()).expect("under the temp dir"),
                false => base,
            };
            Ok(path
                .to_fs_path(base)
                .map_err(ToolError::InvalidRepoPath)?
                .into_os_string())
        };
        let mut found =
            HashMap::from([("left", locate(&self.left)?), ("right", locate(&self.right)?)]);
        if let Some(output) = &self.output {
            found.insert("output", locate(output)?);
        }
        Ok(found)
    }

    /// `write_edit_instructions`. Returns the file to delete afterwards;
    /// where the diff has a file of that name, there are no instructions.
    fn write_instructions(&self, instructions: &str) -> Result<Option<PathBuf>, ToolError> {
        const NAME: &str = "JJ-INSTRUCTIONS";
        const THREE_PANES: &str = "\
You are using the experimental 3-pane diff editor config. Some of
the following instructions may have been written with a 2-pane
diff editing in mind and be a little inaccurate.

";
        let edited = self.output.as_ref().unwrap_or(&self.right);
        let path = edited.working_copy_path().join(NAME);
        if path.exists() {
            return Ok(None);
        }
        let write = |path: &Path, parts: &[&str]| -> io::Result<()> {
            let mut file = File::create(path)?;
            parts.iter().try_for_each(|part| file.write_all(part.as_bytes()))
        };
        if self.output.is_some() {
            write(
                &self.right.working_copy_path().join(NAME),
                &[
                    "The content of this pane should NOT be edited. Any edits will be\nlost.\n\n",
                    THREE_PANES,
                    instructions,
                ],
            )
            .map_err(ToolError::SetUpDir)?;
            write(
                &path,
                &["Please make your edits in this pane.\n\n", THREE_PANES, instructions],
            )
            .map_err(ToolError::SetUpDir)?;
        } else {
            write(&path, &[instructions]).map_err(ToolError::SetUpDir)?;
        }
        Ok(Some(path))
    }
}

/// Makes the files under `path` read-only. Directories stay as they are:
/// a file under a read-only one cannot be deleted.
fn set_readonly(path: &Path) -> io::Result<()> {
    let metadata = path.symlink_metadata()?;
    if metadata.is_dir() {
        for entry in path.read_dir()? {
            set_readonly(&entry?.path())?;
        }
    } else if metadata.is_file() {
        let mut permissions = metadata.permissions();
        permissions.set_readonly(true);
        std::fs::set_permissions(path, permissions)?;
    }
    Ok(())
}

/// `edit_diff_external`.
async fn edit_diff(
    tool: &ExternalMergeTool,
    trees: Diff<&MergedTree>,
    matcher: &dyn Matcher,
    instructions: Option<&str>,
    base_ignores: Arc<GitIgnoreFile>,
    default_style: ConflictMarkerStyle,
) -> Result<MergedTree, ToolError> {
    let three_way = uses_variable(&tool.edit_args, "output");
    let style = tool.conflict_marker_style.unwrap_or(default_style);
    let dirs = DiffDirs::check_out(trees, matcher, three_way, style).await?;
    set_readonly(dirs.left.working_copy_path()).map_err(ToolError::SetUpDir)?;
    if three_way {
        set_readonly(dirs.right.working_copy_path()).map_err(ToolError::SetUpDir)?;
    }
    let written = match instructions {
        Some(text) => dirs.write_instructions(text)?,
        None => None,
    };
    let invoke = |path: &RepoPath| -> Result<(), ToolError> {
        let status =
            run(&tool.program, interpolate(&tool.edit_args, &dirs.variables(path, false)?))?;
        if status.success() { Ok(()) } else { Err(ToolError::Aborted(status)) }
    };
    match tool.edit_invocation_mode {
        DiffToolMode::Dir => invoke(RepoPath::root())?,
        DiffToolMode::FileByFile => dirs.files().iter().try_for_each(|path| invoke(path))?,
    }
    if let Some(path) = written {
        // The tool may have deleted it already.
        std::fs::remove_file(path).ok();
    }
    let mut edited = dirs.output.unwrap_or(dirs.right);
    edited
        .snapshot(&SnapshotOptions {
            base_ignores,
            progress: None,
            start_tracking_matcher: &EverythingMatcher,
            force_tracking_matcher: &NothingMatcher,
            max_new_file_size: u64::MAX,
        })
        .await?;
    Ok(edited.current_tree().clone())
}

/// `invoke_external_diff`: what the tool prints, and a warning when its
/// exit code is not an expected one.
fn print_diff(
    tool: &ExternalMergeTool,
    dir: &Path,
    mut variables: Variables,
) -> Result<(Vec<u8>, Option<String>), ToolError> {
    let mut command = Command::new(&tool.program);
    if tool.diff_do_chdir {
        command.current_dir(dir);
    } else {
        for side in ["left", "right"] {
            let path = dir.join(&variables[side]);
            variables.insert(side, path.into());
        }
    }
    let done = command
        .args(interpolate(&tool.diff_args, &variables))
        .stdin(Stdio::null())
        .stderr(Stdio::inherit())
        .output()
        .map_err(|source| ToolError::FailedToExecute { program: tool.program.clone(), source })?;
    let expected = done
        .status
        .code()
        .is_some_and(|code| tool.diff_expected_exit_codes.contains(&code));
    let warning = (!expected).then(|| {
        format!(
            "Tool exited with {} (run with --debug to see the exact invocation).",
            done.status
        )
    });
    Ok((done.stdout, warning))
}

// ---- resolving conflicts ---------------------------------------------------

/// `MergeToolFile`: one conflicted file a tool can take.
struct ConflictedFile {
    path: RepoPathBuf,
    conflict: MergedTreeValue,
    file: MaterializedFileConflictValue,
}

impl ConflictedFile {
    async fn load(tree: &MergedTree, path: &RepoPath) -> Result<Self, ToolError> {
        let conflict = match tree.path_value(path).await?.into_resolved() {
            Err(conflict) => conflict,
            Ok(Some(_)) => return Err(ToolError::NotAConflict(path.to_owned())),
            Ok(None) => return Err(ToolError::PathNotFound(path.to_owned())),
        };
        let summary = || conflict.describe(tree.labels());
        let file =
            try_materialize_file_conflict_value(tree.store(), path, &conflict, tree.labels())
                .await?
                .ok_or_else(|| ToolError::NotNormalFiles {
                    path: path.to_owned(),
                    summary: summary(),
                })?;
        if file.executable.is_none() {
            return Err(ToolError::ExecutableConflict {
                path: path.to_owned(),
                summary: summary(),
            });
        }
        Ok(Self { path: path.to_owned(), conflict, file })
    }

    fn check_two_sided(&self) -> Result<(), ToolError> {
        match self.file.ids.num_sides() {
            0..=2 => Ok(()),
            sides => Err(ToolError::TooComplicated { path: self.path.clone(), sides }),
        }
    }

    /// The tree value for the file ids a tool left. A file that is still
    /// conflicted keeps the executable bits it had.
    fn value(&self, ids: Merge<Option<FileId>>) -> MergedTreeValue {
        match ids.into_resolved() {
            Ok(id) => Merge::resolved(id.map(|id| TreeValue::File {
                id,
                executable: self.file.executable.unwrap_or(false),
                copy_id: CopyId::placeholder(),
            })),
            Err(ids) => self.conflict.with_new_file_ids(&ids),
        }
    }

    fn markers(&self, store: &Store, style: ConflictMarkerStyle, len: usize) -> Vec<u8> {
        let options = ConflictMaterializeOptions {
            marker_style: style,
            marker_len: Some(len),
            merge: store.merge_options().clone(),
        };
        materialize_merge_result_to_bytes(&self.file.contents, &self.file.labels, &options).into()
    }

    /// The file's name on disk, for an editor to pick its syntax by.
    fn name(&self) -> Result<String, ToolError> {
        match self.path.components().next_back() {
            Some(name) => Ok(name
                .to_fs_name()
                .map_err(|err| err.with_path(&self.path))?
                .to_owned()),
            None => Ok("output".to_owned()),
        }
    }

    /// `run_mergetool_external_single_file`.
    async fn run_tool(
        &self,
        tool: &ExternalMergeTool,
        store: &Store,
        default_style: ConflictMarkerStyle,
    ) -> Result<MergedTreeValue, ToolError> {
        // A tool that neither edits jj's markers nor is told their length
        // can only write markers of the usual one.
        let edits_markers = tool.merge_tool_edits_conflict_markers;
        let marker_len = if edits_markers || uses_variable(&tool.merge_args, "marker_length") {
            choose_materialized_conflict_marker_len(&self.file.contents)
        } else {
            MIN_CONFLICT_MARKER_LEN
        };
        let initial = match edits_markers {
            true => {
                self.markers(store, tool.conflict_marker_style.unwrap_or(default_style), marker_len)
            }
            false => vec![],
        };
        let contents = &self.file.contents;
        let dir = resolve_dir()?;
        let name = self.name()?;
        let mut variables: Variables = HashMap::from([
            ("marker_length", marker_len.to_string().into()),
            ("path", self.path.as_internal_file_string().into()),
        ]);
        let absent = Default::default();
        for (role, content) in [
            ("base", contents.get_remove(0).unwrap_or(&absent).as_slice()),
            ("left", contents.get_add(0).unwrap_or(&absent).as_slice()),
            ("right", contents.get_add(1).unwrap_or(&absent).as_slice()),
            ("output", initial.as_slice()),
        ] {
            let path = dir.path().join(format!("{role}_{name}"));
            std::fs::write(&path, content).map_err(ToolError::SetUpDir)?;
            if role != "output" {
                set_readonly(&path).map_err(ToolError::SetUpDir)?;
            }
            variables.insert(role, path.into());
        }
        let status = run(&tool.program, interpolate(&tool.merge_args, &variables))?;
        let left_conflict = status
            .code()
            .is_some_and(|code| tool.merge_conflict_exit_codes.contains(&code));
        if !status.success() && !left_conflict {
            return Err(ToolError::Aborted(status));
        }
        let output = std::fs::read(&variables["output"]).map_err(ToolError::Io)?;
        if output.is_empty() || output == initial {
            return Err(ToolError::EmptyOrUnchanged);
        }
        let ids = if edits_markers || left_conflict {
            self.parse(store, &output, marker_len).await?
        } else {
            Merge::normal(store.write_file(&self.path, &mut output.as_slice()).await?)
        };
        // The exit code promised markers, so output without any holds
        // markers jj cannot read.
        if left_conflict && ids.is_resolved() {
            return Err(ToolError::InvalidConflictMarkers(status));
        }
        Ok(self.value(ids))
    }

    async fn parse(
        &self,
        store: &Store,
        content: &[u8],
        marker_len: usize,
    ) -> Result<Merge<Option<FileId>>, ToolError> {
        Ok(update_from_content(
            &self.file.unsimplified_ids,
            store,
            &self.path,
            content,
            marker_len,
        )
        .await?)
    }

    /// `edit_conflict_markers_in_text_editor`: `edit` opens the user's
    /// editor on a file, at the line of the first conflict.
    async fn run_editor(
        &self,
        store: &Store,
        style: ConflictMarkerStyle,
        edit: impl Fn(&Path, usize) -> PyResult<()>,
    ) -> Result<MergedTreeValue, ToolError> {
        let marker_len = choose_materialized_conflict_marker_len(&self.file.contents);
        let initial = self.markers(store, style, marker_len);
        let dir = resolve_dir()?;
        let path = dir.path().join(self.name()?);
        std::fs::write(&path, &initial).map_err(ToolError::SetUpDir)?;
        let start = b"<".repeat(marker_len);
        let line = initial
            .split(|&byte| byte == b'\n')
            .position(|line| {
                line.starts_with(&start)
                    && line.get(marker_len).is_none_or(|byte| byte.is_ascii_whitespace())
            })
            .map_or(1, |index| index + 1);
        edit(&path, line).map_err(ToolError::Python)?;
        let content = std::fs::read(&path).map_err(ToolError::Io)?;
        if content.is_empty() || content == initial {
            return Err(ToolError::EmptyOrUnchanged);
        }
        Ok(self.value(self.parse(store, &content, marker_len).await?))
    }
}

fn resolve_dir() -> Result<TempDir, ToolError> {
    tempfile::Builder::new()
        .prefix("jj-resolve-")
        .tempdir()
        .map_err(ToolError::SetUpDir)
}

// ---- the Python surface ----------------------------------------------------

fn refuse_builtin_tui(kind: &str, key: &str) -> PyErr {
    JjError::new_err_hinted(
        format!("The built-in {kind} is a terminal UI that pyjj does not have"),
        vec![format!(
            "Name an external one with `--tool`, or set `{key}` in the config."
        )],
    )
}

/// The user's diff editor: `ui.diff-editor`, or the one `name` names, as
/// `jj split --tool NAME` does. Raises where that is jj's built-in one.
#[pyclass(name = "DiffEditor", module = "pyjj_bindings", frozen)]
pub struct PyDiffEditor {
    tool: ExternalMergeTool,
    use_instructions: bool,
    style: ConflictMarkerStyle,
}

#[pymethods]
impl PyDiffEditor {
    #[new]
    #[pyo3(signature = (settings, name=None))]
    fn new(settings: &PyUserSettings, name: Option<&str>) -> PyResult<Self> {
        const KEY: &str = "ui.diff-editor";
        let settings = &settings.0;
        let named = match name {
            Some(name) => Some(Named::with_name(settings, name)),
            None => Named::from_settings(settings, KEY, |tool| &mut tool.edit_args).transpose(),
        }
        .transpose()
        .map_err(config_failed)?;
        let (tool, name) = match named {
            Some(Named::External(tool, name)) => (*tool, name),
            // jj runs `:ours` and the like as a program, which fails.
            Some(Named::Builtin(name)) if name != BUILTIN => (
                ExternalMergeTool { program: name.clone(), ..Default::default() },
                name,
            ),
            None | Some(Named::Builtin(_)) => {
                return Err(refuse_builtin_tui("diff editor", KEY));
            }
        };
        if tool.edit_args.is_empty() {
            return Err(JjError::new_err(format!(
                "Failed to load tool configuration\nCaused by: The tool `{name}` cannot be used \
                 as a diff editor"
            )));
        }
        Ok(Self {
            tool,
            use_instructions: settings
                .get_bool("ui.diff-instructions")
                .map_err(config_failed)?,
            style: marker_style(settings)?,
        })
    }

    /// Whether `edit` shows `instructions`: `ui.diff-instructions`.
    #[getter]
    fn use_instructions(&self) -> bool {
        self.use_instructions
    }

    /// Run the editor on what differs between `before` and `after`, in
    /// `paths`. The right side starts as `after`; what it holds when the
    /// tool exits is the tree returned. `workspace_root` gives the ignore
    /// rules for a file the tool leaves behind.
    #[pyo3(signature = (before, after, workspace_root, paths=None, instructions=None))]
    fn edit(
        &self,
        py: Python<'_>,
        before: DiffSide,
        after: DiffSide,
        workspace_root: &str,
        paths: Option<PathSpec>,
        instructions: Option<&str>,
    ) -> PyResult<PyMergedTree> {
        py.detach(|| {
            let (left, right) = (before.tree(), after.tree());
            let ignores = crate::checkout::base_ignores(Path::new(workspace_root), left.store())?;
            let edited = pollster::block_on(edit_diff(
                &self.tool,
                Diff::new(&left, &right),
                paths_matcher(paths)?.as_ref(),
                instructions.filter(|_| self.use_instructions),
                ignores,
                self.style,
            ))
            .map_err(|err| err.under("Failed to edit diff"))?;
            Ok(PyMergedTree::bare(edited))
        })
    }
}

/// The program that prints a diff: `ui.diff-formatter`, or the one `name`
/// names, as `jj diff --tool NAME` does.
#[pyclass(name = "DiffTool", module = "pyjj_bindings", frozen)]
pub struct PyDiffTool {
    named: Named,
    settings: PyUserSettings,
    style: ConflictMarkerStyle,
}

#[pymethods]
impl PyDiffTool {
    #[new]
    #[pyo3(signature = (settings, name=None))]
    fn new(settings: &PyUserSettings, name: Option<&str>) -> PyResult<Self> {
        const KEY: &str = "ui.diff-formatter";
        let named = match name {
            Some(name) => Named::with_name(&settings.0, name),
            None => Named::from_settings(&settings.0, KEY, |tool| &mut tool.diff_args)
                .map(|named| named.unwrap_or_else(|| Named::Builtin(":color-words".to_owned()))),
        }
        .map_err(crate::errors::map_config_err)?;
        if let Named::External(tool, name) = &named
            && tool.diff_args.is_empty()
        {
            return Err(JjError::new_err(format!(
                "The tool `{name}` cannot be used for diff formatting"
            )));
        }
        Ok(Self { named, settings: settings.clone(), style: marker_style(&settings.0)? })
    }

    /// The builtin format it names, `":git"` for one; `None` for a
    /// program.
    #[getter]
    fn builtin(&self) -> Option<&str> {
        match &self.named {
            Named::Builtin(name) => Some(name),
            Named::External(..) => None,
        }
    }

    /// What the program prints for `before` and `after`, in `paths`, and a
    /// warning when its exit code is not an expected one. `width` is the
    /// terminal's, for a tool whose arguments ask for it.
    #[pyo3(signature = (before, after, width, paths=None))]
    fn run<'py>(
        &self,
        py: Python<'py>,
        before: DiffSide,
        after: DiffSide,
        width: usize,
        paths: Option<PathSpec>,
    ) -> PyResult<(Bound<'py, pyo3::types::PyBytes>, Option<String>)> {
        let Named::External(tool, _) = &self.named else {
            return Err(JjError::new_err("a builtin diff format is not a program"));
        };
        let (out, warning) = py
            .detach(|| match tool.diff_invocation_mode {
                DiffToolMode::Dir => self.run_on_dirs(tool, &before, &after, width, paths),
                DiffToolMode::FileByFile => {
                    self.run_by_file(tool, &before, &after, width, paths)
                }
            })?;
        Ok((pyo3::types::PyBytes::new(py, &out), warning))
    }
}

const NO_DIFF: &str = "Failed to generate diff";

impl PyDiffTool {
    /// `generate_diff`: one run on two directories.
    fn run_on_dirs(
        &self,
        tool: &ExternalMergeTool,
        before: &DiffSide,
        after: &DiffSide,
        width: usize,
        paths: Option<PathSpec>,
    ) -> PyResult<(Vec<u8>, Option<String>)> {
        let (left, right) = (before.tree(), after.tree());
        let style = tool.conflict_marker_style.unwrap_or(self.style);
        let matcher = paths_matcher(paths)?;
        pollster::block_on(async {
            let trees = Diff::new(&left, &right);
            let dirs = DiffDirs::check_out(trees, matcher.as_ref(), false, style).await?;
            set_readonly(dirs.left.working_copy_path()).map_err(ToolError::SetUpDir)?;
            set_readonly(dirs.right.working_copy_path()).map_err(ToolError::SetUpDir)?;
            let mut variables = dirs.variables(RepoPath::root(), true)?;
            variables.insert("width", width.to_string().into());
            print_diff(tool, dirs.temp_dir.path(), variables)
        })
        .map_err(|err: ToolError| err.under(NO_DIFF))
    }

    /// `show_file_by_file_diff`: a run for each file, a renamed one beside
    /// its old name, and an empty file for a side that has none.
    fn run_by_file(
        &self,
        tool: &ExternalMergeTool,
        before: &DiffSide,
        after: &DiffSide,
        width: usize,
        paths: Option<PathSpec>,
    ) -> PyResult<(Vec<u8>, Option<String>)> {
        let files = crate::tree::git_diff_files(before, after, &self.settings, paths, true)?;
        let mut out = vec![];
        let mut warning = None;
        let run = |file: &crate::tree::PyGitDiffFile, root: &Path| -> Result<_, ToolError> {
            let mut variables: Variables =
                HashMap::from([("width", width.to_string().into())]);
            for (side, path, content) in [
                ("left", &file.source_path, &file.before_content),
                ("right", &file.path, &file.after_content),
            ] {
                let relative = Path::new(side).join(path);
                let full = root.join(&relative);
                let parent = full.parent().expect("a side is above it");
                std::fs::create_dir_all(parent).map_err(ToolError::SetUpDir)?;
                std::fs::write(&full, content).map_err(ToolError::SetUpDir)?;
                variables.insert(side, relative.into());
            }
            print_diff(tool, root, variables)
        };
        let root = tempfile::Builder::new()
            .prefix("jj-diff-")
            .tempdir()
            .map_err(|err| ToolError::SetUpDir(err).under(NO_DIFF))?;
        for file in &files {
            let (printed, warned) =
                run(file, root.path()).map_err(|err| err.under(NO_DIFF))?;
            out.extend(printed);
            warning = warning.or(warned);
        }
        Ok((out, warning))
    }
}

enum Resolver {
    Side(usize),
    TextEditor,
    External(Box<ExternalMergeTool>),
}

/// The user's merge editor: `ui.merge-editor`, or the one `name` names, as
/// `jj resolve --tool NAME` does. `:ours`, `:theirs` and `:editor` are
/// jj's own; its built-in TUI raises.
#[pyclass(name = "MergeEditor", module = "pyjj_bindings", frozen)]
pub struct PyMergeEditor {
    resolver: Resolver,
    style: ConflictMarkerStyle,
}

#[pymethods]
impl PyMergeEditor {
    #[new]
    #[pyo3(signature = (settings, name=None))]
    fn new(settings: &PyUserSettings, name: Option<&str>) -> PyResult<Self> {
        const KEY: &str = "ui.merge-editor";
        let settings = &settings.0;
        let named = match name {
            Some(name) => Some(Named::with_name(settings, name)),
            None => Named::from_settings(settings, KEY, |tool| &mut tool.merge_args).transpose(),
        }
        .transpose()
        .map_err(config_failed)?;
        let resolver = match named {
            None => return Err(refuse_builtin_tui("merge editor", KEY)),
            Some(Named::Builtin(name)) => match name.as_str() {
                BUILTIN => return Err(refuse_builtin_tui("merge editor", KEY)),
                ":ours" => Resolver::Side(0),
                ":theirs" => Resolver::Side(1),
                ":editor" => Resolver::TextEditor,
                _ => return Err(no_merge_args(&name)),
            },
            Some(Named::External(tool, name)) => {
                if tool.merge_args.is_empty() {
                    return Err(no_merge_args(&name));
                }
                Resolver::External(tool)
            }
        };
        Ok(Self { resolver, style: marker_style(settings)? })
    }

    /// `MergeEditor::edit_files`: resolve the conflicts at `paths` in
    /// `tree`, one file at a time.
    ///
    /// `on_file` is called with each path before its tool runs, and
    /// `edit_text` opens the user's text editor on a path and a line, for
    /// `:editor`. A failure on the first file raises. A later one ends the
    /// run, and comes back as the message beside the files resolved so
    /// far, which jj still writes.
    fn edit_files(
        &self,
        py: Python<'_>,
        tree: DiffSide,
        paths: Vec<String>,
        on_file: Py<PyAny>,
        edit_text: Py<PyAny>,
    ) -> PyResult<(PyMergedTree, Option<String>)> {
        const FAILED: &str = "Failed to resolve conflicts";
        py.detach(|| {
            let tree = tree.tree();
            let mut files = vec![];
            for path in &paths {
                let path = crate::tree::repo_file_path(path)?;
                let file = pollster::block_on(ConflictedFile::load(&tree, &path))
                    .map_err(|err| err.under(FAILED))?;
                files.push(file);
            }
            if !matches!(self.resolver, Resolver::TextEditor) {
                for file in &files {
                    file.check_two_sided().map_err(|err| err.under(FAILED))?;
                }
            }
            let store = tree.store().clone();
            let mut builder = MergedTreeBuilder::new(tree.clone());
            let mut stopped = None;
            for (done, file) in files.iter().enumerate() {
                let value = match &self.resolver {
                    Resolver::Side(side) => {
                        let id = file.file.ids.get_add(*side).cloned().flatten();
                        Ok(file.value(Merge::resolved(id)))
                    }
                    resolver => {
                        let path = file.path.as_internal_file_string();
                        Python::attach(|py| on_file.call1(py, (path,)))?;
                        match resolver {
                            Resolver::External(tool) => {
                                pollster::block_on(file.run_tool(tool, &store, self.style))
                            }
                            _ => pollster::block_on(file.run_editor(
                                &store,
                                self.style,
                                |path, line| {
                                    Python::attach(|py| edit_text.call1(py, (path, line)))?;
                                    Ok(())
                                },
                            )),
                        }
                    }
                };
                match value {
                    Ok(value) => builder
                        .set_or_remove_merge(file.path.clone(), value)
                        .map_err(crate::errors::map_py_err)?,
                    Err(err) if done == 0 => return Err(err.under(FAILED)),
                    Err(err) => {
                        stopped = Some(format!(
                            "Stopped due to error after resolving {done} conflicts{}",
                            error_causes(Some(&err))
                        ));
                        break;
                    }
                }
            }
            let resolved = pollster::block_on(builder.write_tree())
                .map_err(crate::errors::map_backend_err)?;
            Ok((PyMergedTree::bare(resolved), stopped))
        })
    }
}

fn no_merge_args(name: &str) -> PyErr {
    JjError::new_err_hinted(
        format!("The tool `{name}` cannot be used as a merge tool with `jj resolve`"),
        vec![format!(
            "To use `{name}` as a merge tool, the config `merge-tools.{name}.merge-args` must be \
             defined (see docs for details)"
        )],
    )
}
