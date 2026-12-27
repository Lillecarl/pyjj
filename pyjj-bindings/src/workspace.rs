use std::path::PathBuf;
use std::sync::Arc;
use std::sync::{Mutex, MutexGuard, PoisonError};

use pyo3::prelude::*;

use jj_lib::commit::Commit;
use jj_lib::default_backend_factories::{
    default_backend_factories, default_working_copy_factories, default_working_copy_factory,
};
use jj_lib::file_util;
use jj_lib::object_id::ObjectId as _;
use jj_lib::ref_name::{RemoteName, WorkspaceName, WorkspaceNameBuf};
use jj_lib::repo::{ReadonlyRepo, Repo as _};
use jj_lib::repo_path::RepoPathBuf;
use jj_lib::rewrite::merge_commit_trees;
use jj_lib::simple_workspace_store::SimpleWorkspaceStore;
use jj_lib::workspace::{
    DefaultWorkspaceLoaderFactory, LockedWorkspace, WorkingCopyFactories, WorkingCopyFreshness,
    Workspace, WorkspaceLoaderFactory as _,
};
// The store *trait* moved to `jj-core` in 0.46 and is re-exported as
// `jj_lib::workspace_store` -- this split import is correct as-is,
// not half-migrated.
use jj_lib::workspace_store::WorkspaceStore as _;

use crate::commit::{PyCommit, PyReadonlyRepo};
use crate::errors::{
    JjError, map_backend_err, map_checkout_err, map_repo_load_err, map_transaction_err,
    map_working_copy_err, map_workspace_init_err, map_workspace_load_err,
};
use crate::ids::PyCommitId;
use crate::repo::open_tx;
use crate::settings::PyUserSettings;

/// The top-level entry point: a jj workspace (repo + working copy).
///
/// Wrapped in a `Mutex` (rather than a bare `Workspace`) so this class can
/// be a normal `Send + Sync` pyclass instead of `unsendable` -- jj_lib's
/// `Workspace` is `Send` but not `Sync` (it holds a `Box<dyn WorkingCopy>`,
/// and that trait doesn't declare `Sync`), and PyO3 requires ordinary
/// pyclasses to be both, since a Python object can legitimately be handed
/// to another thread across separate calls (e.g. by `asyncio.to_thread`).
/// The `Mutex` supplies the missing `Sync` -- and reflects reality anyway,
/// since a jj workspace's on-disk state is exclusive-access by nature (its
/// own lock files enforce the same thing). Methods that do real I/O also
/// use `Python::detach` (PyO3's GIL-release, formerly `allow_threads`)
/// around the locked section, so an `asyncio.to_thread()`-wrapped caller
/// genuinely frees the event loop for the duration -- see `AGENTS.md`'s
/// async section.
///
/// Lock order: the mutex is only taken with the GIL released (`with_ws`),
/// and nothing attaches to Python while holding it. A thread that held
/// the mutex and waited for the GIL would deadlock against one that held
/// the GIL and waited for the mutex.
#[pyclass(name = "Workspace")]
pub struct PyWorkspace {
    inner: Mutex<Workspace>,
}

impl PyWorkspace {
    pub(crate) fn new(workspace: Workspace) -> Self {
        Self {
            inner: Mutex::new(workspace),
        }
    }

    /// The on-disk lock is the real guard, so a panic that poisoned the
    /// mutex leaves nothing inconsistent behind it.
    ///
    /// Taking it with the GIL held is safe, because no holder waits for
    /// the GIL, but it stalls every Python thread until the holder is
    /// done. Long work goes through `with_ws`.
    pub(crate) fn lock(&self) -> MutexGuard<'_, Workspace> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(crate) fn with_ws<R, F>(&self, py: Python<'_>, f: F) -> PyResult<R>
    where
        R: Send,
        F: FnOnce(&mut Workspace) -> PyResult<R> + Send,
    {
        py.detach(|| f(&mut self.lock()))
    }
}

/// What `Workspace.clone_git` made.
#[pyclass(name = "GitClone", module = "pyjj_bindings", frozen, get_all)]
pub struct PyGitClone {
    pub workspace: Py<PyWorkspace>,
    pub repo: Py<PyReadonlyRepo>,
    /// The branch `@` starts on, when it is the remote's default.
    pub trunk: Option<String>,
    /// What the fetch brought in.
    pub imported: Py<crate::git::PyGitImportStats>,
    /// Whether that made an operation of its own.
    pub import_recorded: bool,
    /// Branches named exactly that the remote does not have.
    pub missing_branches: Vec<String>,
    /// The files written, or `None` when no branch was checked out.
    pub checkout: Option<Py<crate::checkout::PyCheckoutStats>>,
}

pub(crate) fn wrap_repo(ws: &Workspace, repo: Arc<ReadonlyRepo>) -> PyReadonlyRepo {
    PyReadonlyRepo {
        inner: repo,
        workspace_root: ws.workspace_root().to_path_buf(),
        workspace_name: ws.workspace_name().to_owned(),
    }
}

impl PyWorkspace {
    /// What the `init_*` constructors return, made with the GIL released.
    fn initialized(
        py: Python<'_>,
        init: impl FnOnce() -> Result<
            (Workspace, Arc<ReadonlyRepo>),
            jj_lib::workspace::WorkspaceInitError,
        > + Send,
    ) -> PyResult<(Self, PyReadonlyRepo)> {
        py.detach(|| {
            let (ws, repo) = init().map_err(map_workspace_init_err)?;
            let py_repo = wrap_repo(&ws, repo);
            Ok((Self::new(ws), py_repo))
        })
    }

    fn add_workspace_inner(
        inner: &Workspace,
        settings: &PyUserSettings,
        destination_path: PathBuf,
        name: Option<String>,
        revision_ids: Option<Vec<PyCommitId>>,
        description: Option<String>,
        sparse_patterns: Option<Vec<String>>,
        colocate: bool,
    ) -> PyResult<(Self, PyReadonlyRepo, crate::checkout::PyCheckoutStats)> {
        let dest_path = std::path::Path::new(&destination_path);
        let workspace_name = match name {
            Some(n) => WorkspaceNameBuf::from(n.as_str()),
            None => {
                let file_name = dest_path.file_name().ok_or_else(|| {
                    JjError::new_err(
                        "destination path has no file name to derive a workspace name from",
                    )
                })?;
                let name_str = file_name
                    .to_str()
                    .ok_or_else(|| JjError::new_err("destination path is not valid UTF-8"))?;
                WorkspaceNameBuf::from(name_str)
            }
        };
        if workspace_name.as_str().is_empty() {
            return Err(JjError::new_err("New workspace name cannot be empty"));
        }

        let repo = pollster::block_on(inner.load_at_head()).map_err(map_repo_load_err)?;
        if repo.view().get_wc_commit_id(&workspace_name).is_some() {
            return Err(JjError::new_err(format!(
                "Workspace named '{}' already exists",
                workspace_name.as_str()
            )));
        }

        if !dest_path.exists() {
            std::fs::create_dir(dest_path).map_err(|err| {
                JjError::new_err(format!("{}: {err}", destination_path.display()))
            })?;
        } else if !file_util::is_empty_dir(dest_path).map_err(map_backend_err)? {
            return Err(JjError::new_err(
                "Destination path exists and is not an empty directory",
            ));
        }

        // Before the workspace exists, as `cli/src/commands/workspace/add.rs`
        // does: an empty destination gives the worktree the workspace's
        // own name, and the transaction below can then export HEAD.
        if colocate {
            let options = jj_lib::git::GitSubprocessOptions::from_settings(&settings.0)
                .map_err(crate::errors::map_py_err)?;
            jj_lib::git::create_worktree(repo.store(), options, dest_path)
                .map_err(|err| JjError::new_err(err.to_string()))?;
        }

        let working_copy_factory = default_working_copy_factory();
        let repo_path = inner.repo_path().to_path_buf();
        let (new_ws, repo) = pollster::block_on(Workspace::init_workspace_with_existing_repo(
            dest_path,
            &repo_path,
            &repo,
            working_copy_factory.as_ref(),
            workspace_name.clone(),
            Some(inner.workspace_name()),
        ))
        .map_err(map_workspace_init_err)?;

        let mut tx = open_tx(&repo, &workspace_name, None);
        let mut_repo = tx.repo_mut();

        let parents: Vec<Commit> = match revision_ids {
            Some(ids) if !ids.is_empty() => ids
                .into_iter()
                .map(|id| {
                    pollster::block_on(mut_repo.store().get_commit_async(&id.0))
                        .map_err(map_backend_err)
                })
                .collect::<PyResult<_>>()?,
            _ => match repo.view().get_wc_commit_id(inner.workspace_name()) {
                Some(old_wc_id) => {
                    let old_wc = pollster::block_on(mut_repo.store().get_commit_async(old_wc_id))
                        .map_err(map_backend_err)?;
                    pollster::block_on(old_wc.parents()).map_err(map_backend_err)?
                }
                None => vec![pollster::block_on(mut_repo.store().root_commit())],
            },
        };
        let tree =
            pollster::block_on(merge_commit_trees(mut_repo, &parents)).map_err(map_backend_err)?;
        let parent_ids = parents.iter().map(|c| c.id().clone()).collect();
        let mut builder = mut_repo.new_commit(parent_ids, tree);
        if let Some(text) = &description {
            builder = builder.set_description(text);
        }
        let new_wc_commit = pollster::block_on(builder.write()).map_err(map_backend_err)?;
        pollster::block_on(mut_repo.edit(workspace_name.clone(), &new_wc_commit))
            .map_err(|err| JjError::new_err(err.to_string()))?;
        // `edit()` may abandon the placeholder (root-pointing) wc commit
        // `init_workspace_with_existing_repo` created for this workspace
        // name, which is a rewrite -- must be rebased away (a no-op here,
        // since nothing has children yet) before `Transaction::commit`,
        // which asserts no pending rewrites remain (same requirement
        // `checkout::snapshot` has).
        pollster::block_on(mut_repo.rebase_descendants()).map_err(map_transaction_err)?;
        if colocate {
            crate::git::reset_head(mut_repo, workspace_name.as_str(), new_ws.workspace_root())?;
            crate::git::export_refs_only(mut_repo)?;
        }

        let new_repo = pollster::block_on(tx.commit(format!(
            "create initial working-copy commit in workspace {}",
            workspace_name.as_str()
        )))
        .map_err(map_transaction_err)?;

        let py_repo = wrap_repo(&new_ws, new_repo);
        let mut new_ws = new_ws;
        // `jj workspace add` defaults to `--sparse-patterns=copy`.
        let patterns: Vec<RepoPathBuf> = match sparse_patterns {
            Some(patterns) => patterns
                .iter()
                .map(|p| crate::tree::repo_path(p))
                .collect::<PyResult<_>>()?,
            None => inner
                .working_copy()
                .sparse_patterns()
                .map_err(map_working_copy_err)?
                .to_vec(),
        };
        if patterns != [RepoPathBuf::root()] {
            crate::checkout::set_sparse_patterns(&mut new_ws, patterns)?;
        }
        // Materialize the new working-copy commit's tree, the way `jj
        // workspace add` does -- in both cases. The unrestricted case
        // has nothing to narrow first, but it still has nothing on
        // disk: without an explicit checkout the directory stays empty
        // and the first snapshot there deletes everything from the new
        // `@`. The restricted case needs it too: `set_sparse_patterns`
        // materializes the *recorded* commit (whatever the workspace
        // was created pointing at), not the merged-parents tree the
        // new `@` actually holds, and it leaves the recorded operation
        // stale by one. `check_out` respects the just-set patterns and
        // records the new operation, mirroring jj exactly.
        let fresh_commit = crate::commit::PyCommit {
            inner: new_wc_commit,
            _repo: Some(py_repo.inner.clone()),
        };
        let stats = crate::checkout::check_out(&mut new_ws, &py_repo, &fresh_commit)?;
        Ok((Self::new(new_ws), py_repo, stats.into()))
    }
}

fn desired_wc_commit(ws: &Workspace, repo: &PyReadonlyRepo) -> PyResult<Commit> {
    let id = repo
        .inner
        .view()
        .get_wc_commit_id(ws.workspace_name())
        .ok_or_else(|| JjError::new_err("workspace has no working-copy commit in this repo"))?;
    pollster::block_on(repo.inner.store().get_commit_async(id)).map_err(map_backend_err)
}

fn check_stale(
    locked_ws: &mut LockedWorkspace<'_>,
    desired: &Commit,
    repo: &PyReadonlyRepo,
) -> PyResult<WorkingCopyFreshness> {
    pollster::block_on(WorkingCopyFreshness::check_stale(
        locked_ws.locked_wc(),
        desired,
        &repo.inner,
    ))
    .map_err(crate::errors::map_py_err)
}

/// What `jj git clone` removes when the clone fails, so a retry finds the
/// destination as it was: the directory if the clone created it, else
/// `.jj` and `.git` inside it.
fn remove_failed_clone(path: &std::path::Path, created: bool) {
    if created {
        let _ = std::fs::remove_dir_all(path);
    } else {
        let _ = std::fs::remove_dir_all(path.join(".jj"));
        let _ = std::fs::remove_dir_all(path.join(".git"));
    }
}

/// `cli/src/git_util.rs::is_colocated_git_workspace`: the store is
/// git-backed and `ws`'s root opens as that same Git repository.
pub(crate) fn is_colocated(ws: &Workspace, store: &jj_lib::store::Store) -> PyResult<bool> {
    let Ok(backend) = jj_lib::git::get_git_backend(store) else {
        return Ok(false);
    };
    match backend.open_git_repo_at_workdir(ws.workspace_root()) {
        Ok(_) => Ok(true),
        Err(
            jj_lib::git_backend::GitRepoAtWorkdirError::NotFound { .. }
            | jj_lib::git_backend::GitRepoAtWorkdirError::Unrelated { .. },
        ) => Ok(false),
        Err(jj_lib::git_backend::GitRepoAtWorkdirError::Other(source)) => {
            Err(JjError::new_err(source.to_string()))
        }
    }
}

/// The object hash a new Git repository uses: `--object-hash` when
/// given, else the `git.object-hash` config (jj's own default is
/// `"sha1"`).
fn resolve_object_hash(
    settings: &PyUserSettings,
    object_hash: Option<String>,
) -> PyResult<gix::hash::Kind> {
    let name = match object_hash {
        Some(name) => name,
        None => {
            let path: jj_lib::config::ConfigNamePathBuf = "git.object-hash"
                .parse()
                .map_err(crate::errors::map_py_err)?;
            match settings.0.config().get::<String>(path) {
                Ok(value) => value,
                Err(jj_lib::config::ConfigGetError::NotFound { .. }) => "sha1".to_string(),
                Err(err) => return Err(crate::errors::map_py_err(err)),
            }
        }
    };
    match name.as_str() {
        "sha1" => Ok(gix::hash::Kind::Sha1),
        "sha256" => Ok(gix::hash::Kind::Sha256),
        _ => Err(JjError::new_err(format!(
            "invalid value for --object-hash: {name:?} (expected \"sha1\" or \"sha256\")"
        ))),
    }
}

#[pymethods]
impl PyWorkspace {
    /// Initialize a new jj workspace with an internal git backend at `path`.
    #[staticmethod]
    #[pyo3(signature = (settings, workspace_path, object_hash=None))]
    fn init_internal_git(
        py: Python<'_>,
        settings: &PyUserSettings,
        workspace_path: PathBuf,
        object_hash: Option<String>,
    ) -> PyResult<(Self, PyReadonlyRepo)> {
        let path = std::path::Path::new(&workspace_path);
        let kind = resolve_object_hash(settings, object_hash)?;
        Self::initialized(py, || {
            pollster::block_on(Workspace::init_internal_git(
                &settings.0,
                path,
                WorkspaceName::DEFAULT,
                kind,
            ))
        })
    }

    /// Initialize a new jj workspace with a colocated git repo at `path`.
    #[staticmethod]
    #[pyo3(signature = (settings, workspace_path, object_hash=None))]
    fn init_colocated_git(
        py: Python<'_>,
        settings: &PyUserSettings,
        workspace_path: PathBuf,
        object_hash: Option<String>,
    ) -> PyResult<(Self, PyReadonlyRepo)> {
        let path = std::path::Path::new(&workspace_path);
        let kind = resolve_object_hash(settings, object_hash)?;
        Self::initialized(py, || {
            pollster::block_on(Workspace::init_colocated_git(
                &settings.0,
                path,
                WorkspaceName::DEFAULT,
                kind,
            ))
        })
    }

    /// Initialize a new jj workspace backed by an EXISTING git repository
    /// at `git_repo_path` (`jj git init --git-repo`): the git store lives
    /// outside the workspace instead of at its root (colocated) or
    /// inside `.jj` (internal). Imports nothing -- follow with
    /// `Transaction.git_import_refs()` to pick up its branches and tags,
    /// the way the CLI's own init does.
    #[staticmethod]
    fn init_external_git(
        py: Python<'_>,
        settings: &PyUserSettings,
        workspace_path: PathBuf,
        git_repo_path: PathBuf,
    ) -> PyResult<(Self, PyReadonlyRepo)> {
        let path = std::path::Path::new(&workspace_path);
        let git_path = std::path::Path::new(&git_repo_path);
        Self::initialized(py, || {
            pollster::block_on(Workspace::init_external_git(
                &settings.0,
                path,
                WorkspaceName::DEFAULT,
                git_path,
            ))
        })
    }

    /// `jj git clone <url> <destination>` equivalent: initializes a new
    /// workspace at `destination_path`, adds `remote_name` (`"origin"` by
    /// default) pointing at `url`, fetches every branch and tag, and --
    /// if the remote reports a default branch -- tracks it as a local
    /// bookmark and checks it out as the initial working-copy commit
    /// (like `git clone`'s own default checkout behavior). If the remote
    /// has no discoverable default branch, the workspace is left with an
    /// empty working-copy commit on the root, same as a normal `init_*`.
    ///
    /// `colocate=True` (the default, matching real `jj git clone`) creates
    /// a `.git` dir alongside `.jj`, so regular Git tools also work
    /// directly in the resulting directory. `destination_path` must
    /// already exist as an empty directory, or not exist yet (it will be
    /// created) -- unlike the CLI, there's no URL-based destination
    /// auto-detection here.
    ///
    /// `branches` restricts what is fetched and picks the working-copy
    /// parent: the first pattern that names one branch exactly and
    /// exists on the remote wins, and the remote's default branch is
    /// the fallback. `tags` narrows the fetched tags the same way
    /// (`jj git clone --tag`); naming either narrows the whole clone,
    /// tags included. Without either, `remotes.<name>.fetch-bookmarks`
    /// and `fetch-tags` decide. `depth` makes a shallow clone. `args` is
    /// the command line to record on the operations. `on_message` is
    /// `Transaction.git_fetch`'s.
    #[staticmethod]
    #[pyo3(signature = (settings, url, destination_path, *, remote_name=None, colocate=true,
                        branches=None, tags=None, depth=None, object_hash=None,
                        args=None, on_message: "collections.abc.Callable[[str, str], object] | None"=None))]
    #[allow(clippy::too_many_arguments)]
    fn clone_git(
        py: Python<'_>,
        settings: &PyUserSettings,
        url: String,
        destination_path: PathBuf,
        remote_name: Option<String>,
        colocate: bool,
        branches: Option<Vec<String>>,
        tags: Option<Vec<String>>,
        depth: Option<u32>,
        object_hash: Option<String>,
        args: Option<String>,
        on_message: Option<Py<PyAny>>,
    ) -> PyResult<PyGitClone> {
        let (workspace, repo, trunk, imported, import_recorded, missing_branches, checkout) = py.detach(move || {
            let remote_name = remote_name.unwrap_or_else(|| "origin".to_string());
            let path = std::path::Path::new(&destination_path);
            let created = !path.exists();
            if created {
                std::fs::create_dir_all(path).map_err(|err| {
                    JjError::new_err(format!("{}: {err}", destination_path.display()))
                })?;
            } else if !file_util::is_empty_dir(path).map_err(map_backend_err)? {
                return Err(JjError::new_err(
                    "destination path exists and is not an empty directory",
                ));
            }
            let result = (|| {
                let kind = resolve_object_hash(settings, object_hash)?;
                let (initial_ws, repo) = if colocate {
                    pollster::block_on(Workspace::init_colocated_git(
                        &settings.0,
                        path,
                        WorkspaceName::DEFAULT,
                        kind,
                    ))
                } else {
                    pollster::block_on(Workspace::init_internal_git(
                        &settings.0,
                        path,
                        WorkspaceName::DEFAULT,
                        kind,
                    ))
                }
                .map_err(map_workspace_init_err)?;

                // Add the remote.
                let mut tx = open_tx(&repo, initial_ws.workspace_name(), args.clone());
                crate::git::add_remote(tx.repo_mut(), &remote_name, &url, None)?;
                let repo = pollster::block_on(tx.commit(format!("add git remote {remote_name}")))
                    .map_err(map_transaction_err)?;

                // The Git backend's remote config is cached for the lifetime of a
                // `Workspace`/`Store` object (see AGENTS.md's Git section) -- a
                // freshly-opened one is needed before the newly-added remote is
                // actually usable for fetching, same as `cli`'s own `git clone`
                // does (`configure_remote`'s "Reload workspace..." comment).
                let op_id = repo.operation().id().clone();
                let store_factories = default_backend_factories();
                let working_copy_factories = default_working_copy_factories();
                let mut new_ws =
                    load_workspace(&settings.0, path, &store_factories, &working_copy_factories)
                        .map_err(map_workspace_load_err)?;
                let op = pollster::block_on(new_ws.repo_loader().load_operation(&op_id))
                    .map_err(map_repo_load_err)?;
                let repo = pollster::block_on(new_ws.repo_loader().load_at(&op))
                    .map_err(map_repo_load_err)?;

                let mut tx = open_tx(&repo, new_ws.workspace_name(), args.clone());
                let mut_repo = tx.repo_mut();
                let (bookmark, tag) =
                    crate::git::clone_expressions(settings, &remote_name, branches, tags)?;
                let bookmark_matcher = bookmark.to_matcher();
                let exact_branches: Vec<String> = bookmark
                    .exact_strings()
                    .filter(|name| bookmark_matcher.is_match(name))
                    .map(ToOwned::to_owned)
                    .collect();
                let fetch_result = crate::git::fetch_all_inner(
                    mut_repo,
                    settings,
                    &remote_name,
                    bookmark,
                    tag,
                    depth,
                    crate::git::Sideband(on_message),
                )?;

                // Which branch the working copy starts on: the first one named
                // exactly that the remote has, else the remote's default.
                let present = |name: &str| {
                    let symbol = jj_lib::ref_name::RefName::new(name)
                        .to_remote_symbol(RemoteName::new(&remote_name));
                    mut_repo
                        .get_remote_bookmark(symbol)
                        .target
                        .as_normal()
                        .cloned()
                };
                let (found, missing): (Vec<String>, Vec<String>) = exact_branches
                    .into_iter()
                    .partition(|name| present(name).is_some());
                let mut working = found.into_iter().next();
                let default_name = fetch_result
                    .default_branch
                    .as_ref()
                    .map(|name| name.as_str().to_string())
                    .filter(|name| present(name).is_some());
                if working.is_none() {
                    working = default_name.clone();
                }
                let trunk = working
                    .clone()
                    .filter(|name| Some(name) == default_name.as_ref());
                let track_default = match settings
                    .0
                    .get_bool("git.track-default-bookmark-on-clone")
                {
                    Err(jj_lib::config::ConfigGetError::NotFound { .. }) => true,
                    other => other.map_err(crate::errors::map_py_err)?,
                };
                // jj creates the local bookmark only when the working branch
                // is the remote's own default, the way git clone does.
                let checkout: Option<(String, Commit)> = match working {
                    Some(name) => match present(&name) {
                        Some(commit_id) => {
                            if track_default && Some(&name) == default_name.as_ref() {
                                let symbol = jj_lib::ref_name::RefName::new(name.as_str())
                                    .to_remote_symbol(RemoteName::new(&remote_name));
                                pollster::block_on(mut_repo.track_remote_bookmark(symbol))
                                    .map_err(|err| JjError::new_err(err.to_string()))?;
                            }
                            let commit =
                                pollster::block_on(mut_repo.store().get_commit_async(&commit_id))
                                    .map_err(map_backend_err)?;
                            Some((name, commit))
                        }
                        None => None,
                    },
                    None => None,
                };
                // A colocated clone has to leave the git side consistent, the
                // way jj's own transaction finish does: the tracked bookmarks
                // it just created must exist as git refs too.
                if colocate {
                    crate::git::export_refs_only(mut_repo)?;
                }
                let imported = fetch_result.into_stats(mut_repo);
                let import_recorded = mut_repo.has_changes();
                let repo = if import_recorded {
                    pollster::block_on(tx.commit("fetch from git remote into empty repo"))
                        .map_err(map_transaction_err)?
                } else {
                    repo
                };

                let Some((branch, commit)) = checkout else {
                    let py_repo = wrap_repo(&new_ws, repo);
                    return Ok((
                        Self::new(new_ws),
                        py_repo,
                        trunk,
                        imported,
                        import_recorded,
                        missing,
                        None,
                    ));
                };

                let mut tx = open_tx(&repo, new_ws.workspace_name(), args.clone());
                let mut_repo = tx.repo_mut();
                // `check_out` (not `edit`) -- creates a fresh, empty child commit
                // on top of the branch and moves the working copy there, same as
                // `jj new <branch>` / real `jj git clone`'s own `tx.check_out()`.
                // Editing straight onto the branch's own commit would let working-
                // copy edits silently move the bookmark itself.
                let wc_commit = pollster::block_on(
                    mut_repo.check_out(new_ws.workspace_name().to_owned(), &commit),
                )
                .map_err(|err| JjError::new_err(err.to_string()))?;
                pollster::block_on(mut_repo.rebase_descendants()).map_err(map_transaction_err)?;
                if colocate {
                    let name = new_ws.workspace_name().to_owned();
                    crate::git::reset_head(mut_repo, name.as_str(), path)?;
                    crate::git::export_refs_only(mut_repo)?;
                }
                let repo = pollster::block_on(
                    tx.commit(format!("check out git remote's branch: {branch}")),
                )
                .map_err(map_transaction_err)?;

                let operation_id = repo.operation().id().clone();
                let stats = pollster::block_on(new_ws.check_out(operation_id, None, &wc_commit))
                    .map_err(map_checkout_err)?;

                let py_repo = wrap_repo(&new_ws, repo);
                Ok((
                    Self::new(new_ws),
                    py_repo,
                    trunk,
                    imported,
                    import_recorded,
                    missing,
                    Some(crate::checkout::PyCheckoutStats::from(stats)),
                ))
            })();
            if result.is_err() {
                remove_failed_clone(path, created);
            }
            result
        })?;
        Ok(PyGitClone {
            workspace: Py::new(py, workspace)?,
            repo: Py::new(py, repo)?,
            trunk,
            imported: Py::new(py, imported)?,
            import_recorded,
            missing_branches,
            checkout: checkout.map(|stats| Py::new(py, stats)).transpose()?,
        })
    }

    /// Load an existing jj workspace from `workspace_path`.
    #[staticmethod]
    fn load(py: Python<'_>, settings: &PyUserSettings, workspace_path: PathBuf) -> PyResult<Self> {
        py.detach(|| {
            let store_factories = default_backend_factories();
            let working_copy_factories = default_working_copy_factories();
            let ws = load_workspace(
                &settings.0,
                &workspace_path,
                &store_factories,
                &working_copy_factories,
            )
            .map_err(map_workspace_load_err)?;
            Ok(Self::new(ws))
        })
    }

    /// The filesystem path to the workspace root.
    #[getter]
    fn workspace_root(&self, py: Python<'_>) -> PyResult<String> {
        self.with_ws(py, |ws| Ok(ws.workspace_root().display().to_string()))
    }

    /// The name of this workspace, as seen in `view()`'s keys.
    #[getter]
    fn workspace_name(&self, py: Python<'_>) -> PyResult<String> {
        self.with_ws(py, |ws| Ok(ws.workspace_name().as_str().to_string()))
    }

    /// The recorded filesystem location of the *named* workspace (any
    /// workspace sharing this repo, not just `self`) -- `None` if the
    /// workspace store has no record of it (already forgotten, or
    /// created before `workspace_store` existed). An absolute,
    /// normalized path: the store records it relative to `repo_path`
    /// (`.jj/repo`) and resolving joins the two.
    fn workspace_path(&self, py: Python<'_>, name: &str) -> PyResult<Option<String>> {
        self.with_ws(py, |inner| {
            // Since jj 0.46 `SimpleWorkspaceStore::load` takes the store
            // directory itself (`.jj/repo/workspace_store`, holding the
            // store's own `index` file) rather than the repo directory --
            // passing `.jj/repo` now opens the *commit* index as a workspace
            // store instead. (In 0.45 `load(repo_path)` joined the
            // subdirectory internally.)
            let workspace_store =
                SimpleWorkspaceStore::load(&inner.repo_path().join("workspace_store"))
                    .map_err(|err| JjError::new_err(err.to_string()))?;
            let workspace_name = WorkspaceNameBuf::from(name);
            let path = workspace_store
                .get_workspace_path(workspace_name.as_ref())
                .map_err(|err| JjError::new_err(err.to_string()))?;
            Ok(path.map(|p| p.display().to_string()))
        })
    }

    /// The filesystem path to the repo (.jj/repo).
    #[getter]
    fn repo_path(&self, py: Python<'_>) -> PyResult<String> {
        self.with_ws(py, |ws| Ok(ws.repo_path().display().to_string()))
    }

    /// Whether this workspace shares its working copy with Git (a
    /// colocated checkout): the store is git-backed and the workspace
    /// root opens as that same git repo. Mirrors
    /// `cli/src/git_util.rs::is_colocated_git_workspace` -- the
    /// `--colocate` default for `workspace add` reads this, not the
    /// mere presence of a `.git` entry (an unrelated repo's file
    /// there would lie).
    fn is_colocated(&self, py: Python<'_>) -> PyResult<bool> {
        // The store alone answers it; loading at head can write an
        // operation that reconciles divergent heads.
        self.with_ws(py, |inner| is_colocated(inner, inner.repo_loader().store()))
    }

    /// Create the Git worktree backing an existing secondary workspace at
    /// `destination_path` (`jj_lib::git::create_worktree`: `git worktree
    /// add --orphan`, so nothing is checked out and jj stays responsible
    /// for the working-copy contents). `git colocation enable` uses it on
    /// a populated workspace; a new one takes `add_workspace(colocate=True)`.
    fn create_git_worktree(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        destination_path: PathBuf,
    ) -> PyResult<()> {
        self.with_ws(py, move |inner| {
            let options = jj_lib::git::GitSubprocessOptions::from_settings(&settings.0)
                .map_err(crate::errors::map_py_err)?;
            jj_lib::git::create_worktree(
                inner.repo_loader().store(),
                options,
                std::path::Path::new(&destination_path),
            )
            .map_err(|err| JjError::new_err(err.to_string()))?;
            Ok(())
        })
    }

    /// Disconnect the Git worktree backing the sibling workspace at
    /// `workspace_path`, if there is one (`jj_lib::git::unlink_worktree`,
    /// behind `cli/src/git_util.rs::unlink_git_worktree`'s reporting).
    /// Returns whether one was removed; a leftover gitlink or stale
    /// metadata is not worth failing over, so callers report errors as
    /// warnings instead. `workspace forget`/`remove` call this for every
    /// forgotten workspace after the record is gone.
    fn unlink_git_worktree(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        workspace_path: PathBuf,
    ) -> PyResult<bool> {
        self.with_ws(py, move |inner| {
            let options = jj_lib::git::GitSubprocessOptions::from_settings(&settings.0)
                .map_err(crate::errors::map_py_err)?;
            jj_lib::git::unlink_worktree(
                inner.repo_loader().store(),
                options,
                std::path::Path::new(&workspace_path),
            )
            .map_err(|err| JjError::new_err(err.to_string()))
        })
    }

    /// Load the repo at the current operation (head).
    fn load_at_head(&self, py: Python<'_>) -> PyResult<PyReadonlyRepo> {
        self.with_ws(py, |inner| {
            let repo: Arc<ReadonlyRepo> =
                pollster::block_on(inner.load_at_head()).map_err(map_repo_load_err)?;
            Ok(wrap_repo(&inner, repo))
        })
    }

    /// Every configured Git remote as `(name, fetch_url, push_url)`,
    /// read from the store without loading a repo, so concurrent
    /// operation heads stay unmerged.
    fn git_remote_urls(&self, py: Python<'_>) -> PyResult<Vec<(String, String, String)>> {
        self.with_ws(py, |inner| crate::git::remote_urls(inner.repo_loader().store()))
    }

    /// `jj --at-op OP`: load the repo at the operation `op` names
    /// (`resolve_op_for_load`). Unlike `load_at_head()` it never merges
    /// concurrent heads, so it writes nothing; `@` with several heads
    /// raises jj's error and hint instead.
    fn load_at_operation(&self, py: Python<'_>, op: String) -> PyResult<PyReadonlyRepo> {
        self.with_ws(py, move |inner| {
            let loader = inner.repo_loader();
            let operation = pollster::block_on(jj_lib::op_walk::resolve_op_for_load(loader, &op))
                .map_err(crate::errors::map_op_name_err)?;
            let repo = pollster::block_on(loader.load_at(&operation)).map_err(map_repo_load_err)?;
            Ok(wrap_repo(&inner, repo))
        })
    }

    /// Hold jj's lock on Git's HEAD and refs, as a context manager. jj
    /// takes it from loading the repo to the end of the snapshot, and
    /// around the export of a finished transaction, so two processes do
    /// not import and export across each other. No lock when the
    /// workspace has no Git repo of its own.
    fn git_import_export_lock(&self, py: Python<'_>) -> PyResult<PyGitImportExportLock> {
        self.with_ws(py, move |inner| {
            let path = is_colocated(inner, inner.repo_loader().store())?
                .then(|| inner.repo_path().join("git_import_export.lock"));
            Ok(PyGitImportExportLock {
                path,
                held: std::sync::Mutex::new(None),
            })
        })
    }

    /// Merge concurrent operation heads into one, as jj does before a
    /// command loads the repo, recording `args` as the command line.
    /// `None` when there is one head; else how many commits the merge
    /// rebased onto commits the other operation rewrote.
    ///
    /// `load_at_head()` merges the same way but says nothing, so a caller
    /// that reports what jj reports calls this first.
    #[pyo3(signature = (args=None))]
    fn reconcile_operations(&self, py: Python<'_>, args: Option<String>) -> PyResult<Option<usize>> {
        self.with_ws(py, move |inner| crate::checkout::reconcile_operations(inner, args))
    }

    /// Snapshot the on-disk working copy into the working-copy commit's
    /// tree, committing that as a new operation. Returns
    /// `(new_repo, stats_dict)`. See `pyjj_bindings.checkout` module docs.
    #[pyo3(signature = (settings, args=None, *, integrate=true))]
    fn snapshot(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        args: Option<String>,
        integrate: bool,
    ) -> PyResult<(PyReadonlyRepo, crate::checkout::SnapshotOutcome)> {
        self.with_ws(py, move |inner| {
            crate::checkout::snapshot(inner, settings, args, integrate)
        })
    }

    /// `jj workspace update-stale`: snapshot the stale working copy at its
    /// own operation, then check out the fresh working-copy commit.
    /// Returns `(repo, checked_out_id)`, the id `None` when nothing was
    /// stale. See `pyjj_bindings.checkout::recover_stale`.
    #[pyo3(signature = (settings, args=None))]
    fn recover_stale(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        args: Option<String>,
    ) -> PyResult<(PyReadonlyRepo, Option<crate::ids::PyCommitId>)> {
        self.with_ws(py, move |inner| {
            crate::checkout::recover_stale(inner, settings, args)
        })
    }

    /// `jj workspace remove`'s snapshot of a workspace about to be
    /// deleted: a hidden child of its working-copy commit, recorded
    /// nowhere. Pass the id to `forget_workspaces(add_heads=...)`.
    /// `None` when nothing changed on disk.
    fn snapshot_for_removal(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
    ) -> PyResult<Option<crate::ids::PyCommitId>> {
        self.with_ws(py, move |inner| {
            crate::checkout::snapshot_for_removal(inner, settings)
        })
    }

    /// Whether the working copy is behind `repo`'s view of it, by the
    /// check `update_stale` makes, without writing anything: `"fresh"`,
    /// `"stale"`, or `"sibling-operation"` when the operation it recorded
    /// is not in `repo`'s operation log. A working copy whose files match
    /// the target commit is fresh at any operation.
    #[pyo3(signature = (repo) -> "typing.Literal['fresh', 'stale', 'sibling-operation']")]
    fn freshness(&self, py: Python<'_>, repo: &PyReadonlyRepo) -> PyResult<&'static str> {
        self.with_ws(py, move |inner| {
            let desired_commit = desired_wc_commit(inner, repo)?;
            let mut locked_ws = pollster::block_on(inner.start_working_copy_mutation())
                .map_err(map_working_copy_err)?;
            let freshness = check_stale(&mut locked_ws, &desired_commit, repo)?;
            Ok(match freshness {
                WorkingCopyFreshness::Fresh | WorkingCopyFreshness::Updated(_) => "fresh",
                WorkingCopyFreshness::WorkingCopyStale => "stale",
                WorkingCopyFreshness::SiblingOperation => "sibling-operation",
            })
        })
    }

    /// Whether the files on disk differ from what the working copy last
    /// recorded, without writing an operation. Answers for a stale working
    /// copy too. See `pyjj_bindings.checkout::has_unrecorded_changes`.
    fn has_unrecorded_changes(&self, py: Python<'_>, settings: &PyUserSettings) -> PyResult<bool> {
        self.with_ws(py, move |inner| {
            crate::checkout::has_unrecorded_changes(inner, settings)
        })
    }

    /// The paths this working copy last recorded, inside its sparse
    /// patterns. Any other file under the workspace root is one jj does
    /// not have: ignored, too large, or not auto-tracked. Answers for a
    /// stale working copy too. See `pyjj_bindings.checkout::tracked_files`.
    fn tracked_files(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        self.with_ws(py, |inner| crate::checkout::tracked_files(inner))
    }

    /// `jj file untrack <paths>`: drop `paths` from the working-copy
    /// commit's tree, leaving the files on disk. Returns
    /// `(new_repo, added_back, num_rebased)`. When `added_back` is
    /// non-empty the paths were not ignored and NOTHING was written -- see
    /// `pyjj_bindings.checkout::untrack_paths`'s docs for why the check
    /// cannot happen before the write. `args` is the command line to
    /// record on the operation.
    #[pyo3(signature = (settings, paths, args=None))]
    fn untrack_paths(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        paths: Vec<String>,
        args: Option<String>,
    ) -> PyResult<(PyReadonlyRepo, Vec<String>, usize)> {
        self.with_ws(py, move |inner| {
            crate::checkout::untrack_paths(inner, settings, paths, args)
        })
    }

    /// `jj file track <filesets>`: start tracking what `patterns` match,
    /// and with `include_ignored` what `.gitignore` excludes too. Bare
    /// paths are relative to `cwd`, the workspace root when omitted.
    /// Returns the repository at the `track paths` operation. See
    /// `pyjj_bindings.checkout::track_paths`.
    #[pyo3(signature = (settings, patterns, include_ignored=false, cwd=None, args=None))]
    fn track_paths(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        patterns: Vec<String>,
        include_ignored: bool,
        cwd: Option<String>,
        args: Option<String>,
    ) -> PyResult<PyReadonlyRepo> {
        self.with_ws(py, move |inner| {
            crate::checkout::track_paths(inner, settings, patterns, include_ignored, cwd, args)
        })
    }

    /// Write `commit`'s tree out to the working-copy files and record
    /// `repo`'s operation as current. Returns a stats dict.
    fn check_out(
        &self,
        py: Python<'_>,
        repo: &PyReadonlyRepo,
        commit: &PyCommit,
    ) -> PyResult<crate::checkout::PyCheckoutStats> {
        let stats = self.with_ws(py, move |inner| {
            crate::checkout::check_out(inner, repo, commit)
        })?;
        Ok(stats.into())
    }

    /// Re-syncs the working copy's tracked-file-state bookkeeping to
    /// `commit`'s tree *without writing any files* -- see
    /// `pyjj_bindings.checkout::reset`'s docs. Use `check_out()` instead
    /// unless you specifically know the on-disk files already match
    /// `commit` (e.g. after an external tool updated them directly).
    fn reset(&self, py: Python<'_>, repo: &PyReadonlyRepo, commit: &PyCommit) -> PyResult<()> {
        self.with_ws(py, move |inner| crate::checkout::reset(inner, repo, commit))
    }

    /// `jj op abandon <operation>` equivalent -- see
    /// `pyjj_bindings.oplog::op_abandon`'s docs for the full semantics
    /// (including the `"root..head"` range syntax). Edits the operation
    /// log directly rather than creating a new operation, so there's no
    /// `Transaction`/`commit()` step -- reload (`load_at_head()`) to see
    /// the effect.
    ///
    /// The working copy's record of its own operation follows, unless
    /// `ignore_working_copy`.
    #[pyo3(signature = (operation, ignore_working_copy=false))]
    fn op_abandon(
        &self,
        py: Python<'_>,
        operation: &str,
        ignore_working_copy: bool,
    ) -> PyResult<crate::oplog::PyOpAbandonStats> {
        self.with_ws(py, move |inner| {
            crate::oplog::op_abandon(inner, operation, ignore_working_copy)
        })
    }

    /// `jj op integrate`: make `operation` a head of the operation log,
    /// and merge it with the other heads, recording `args` as the command
    /// line. The result is as `reconcile_operations()`'s, so `None` when
    /// the log already led to `operation` or only grew by it.
    #[pyo3(signature = (operation, args=None))]
    fn op_integrate(
        &self,
        py: Python<'_>,
        operation: &crate::operation::PyOperation,
        args: Option<String>,
    ) -> PyResult<Option<usize>> {
        self.with_ws(py, move |inner| {
            pollster::block_on(
                inner
                    .repo_loader()
                    .op_heads_store()
                    .update_op_heads(operation.0.parent_ids(), operation.0.id()),
            )
            .map_err(crate::errors::map_py_err)?;
            crate::checkout::reconcile_operations(inner, args)
        })
    }

    /// `jj workspace update-stale` equivalent: if this workspace's on-disk
    /// state refers to an operation that's no longer current (e.g. another
    /// process advanced the repo, or `repo` is `self.load_at_head()`'s
    /// fresh result), resets the working copy to `repo`'s current
    /// working-copy commit. Pass a freshly-loaded `repo` (not one that
    /// might itself be stale).
    ///
    /// Returns `None` if the working copy wasn't actually stale (nothing
    /// done); otherwise a stats dict shaped like `check_out()`'s.
    ///
    /// Unlike the CLI's `workspace update-stale`, this does **not**
    /// attempt to snapshot and preserve any uncommitted local edits still
    /// sitting in the stale working copy before resetting -- if that
    /// matters, snapshot against the *old* operation yourself first (e.g.
    /// via a `Workspace` loaded at the stale op) before calling this,
    /// since it will otherwise simply overwrite them with `repo`'s tree.
    fn update_stale(
        &self,
        py: Python<'_>,
        repo: &PyReadonlyRepo,
    ) -> PyResult<Option<crate::checkout::PyCheckoutStats>> {
        let stats = self.with_ws(py, move |inner| {
            let desired_commit = desired_wc_commit(inner, repo)?;
            let mut locked_ws = pollster::block_on(inner.start_working_copy_mutation())
                .map_err(map_working_copy_err)?;
            match check_stale(&mut locked_ws, &desired_commit, repo)? {
                WorkingCopyFreshness::Fresh | WorkingCopyFreshness::Updated(_) => {
                    drop(locked_ws);
                    Ok(None)
                }
                // jj refuses here too: checking out would discard the state
                // of an operation the log does not hold.
                WorkingCopyFreshness::SiblingOperation => {
                    Err(crate::errors::WorkingCopyError::new_err(format!(
                        "The repo was loaded at operation {}, which seems to be a sibling \
                         of the working copy's operation {}. Run `pyjj op integrate {}` to \
                         add the working copy's operation to the operation log.",
                        &repo.inner.op_id().hex()[..12],
                        &locked_ws.locked_wc().old_operation_id().hex()[..12],
                        &locked_ws.locked_wc().old_operation_id().hex()[..12],
                    )))
                }
                WorkingCopyFreshness::WorkingCopyStale => {
                    let stats =
                        pollster::block_on(locked_ws.locked_wc().check_out(&desired_commit))
                            .map_err(map_checkout_err)?;
                    let operation_id = repo.inner.operation().id().clone();
                    pollster::block_on(locked_ws.finish(operation_id))
                        .map_err(map_working_copy_err)?;
                    Ok(Some(stats))
                }
            }
        })?;
        Ok(stats.map(Into::into))
    }

    /// The current sparse patterns: repo-relative path strings, each
    /// naming a directory prefix whose files are present in the working
    /// copy. A single empty string (`[""]`) means "the whole repo" -- the
    /// default, unrestricted state. `jj sparse list` equivalent.
    fn sparse_patterns(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        self.with_ws(py, |inner| {
            let patterns = inner
                .working_copy()
                .sparse_patterns()
                .map_err(map_working_copy_err)?;
            Ok(patterns
                .iter()
                .map(|p| p.as_internal_file_string().to_string())
                .collect())
        })
    }

    /// Replaces the sparse patterns wholesale and updates the on-disk
    /// working copy to match (adding files that newly match, removing
    /// files that no longer do) -- `jj sparse set --clear --add ...`
    /// equivalent (pass `[""]` for "everything", matching `jj sparse
    /// reset`). Doesn't touch the repo's view or create a new jj
    /// operation, since sparse patterns are purely workspace-local state.
    /// Returns a stats dict shaped like `check_out()`'s.
    fn set_sparse_patterns(
        &self,
        py: Python<'_>,
        patterns: Vec<String>,
    ) -> PyResult<crate::checkout::PyCheckoutStats> {
        let repo_paths: Vec<RepoPathBuf> = patterns
            .iter()
            .map(|p| crate::tree::repo_path(p))
            .collect::<PyResult<_>>()?;

        let stats = self.with_ws(py, move |inner| {
            crate::checkout::set_sparse_patterns(inner, repo_paths)
        })?;
        Ok(stats.into())
    }

    /// `jj workspace add <destination>` equivalent: creates a brand-new
    /// workspace (its own working-copy directory, independently checked
    /// out) backed by the *same* repo storage as `self`. `name` defaults to
    /// `destination`'s basename. `revision_ids`, if given, become the new
    /// workspace's initial working-copy commit's parents (like `jj new
    /// r1 r2 ...`); otherwise it defaults to the parent(s) of `self`'s own
    /// current working-copy commit (or the root commit, if `self` has none)
    /// -- same default `jj workspace add` uses.
    ///
    /// Returns the new `(Workspace, ReadonlyRepo)` pair -- `self`'s own repo
    /// object is unaffected by this call (call `load_at_head()` again on it
    /// to see the new workspace show up in `view()`).
    /// `description` becomes the new working-copy commit's message, and
    /// `sparse_patterns` its sparse patterns. `None` copies this
    /// workspace's patterns, as `jj workspace add` does; `[""]` is the
    /// whole repo and `[]` is nothing.
    /// `colocate` backs the new workspace with a Git worktree and points
    /// its HEAD at the new `@`'s first parent.
    ///
    /// Returns the new workspace, the repo at the new operation, and what
    /// the checkout wrote.
    #[pyo3(signature = (settings, destination_path, *, name=None, revision_ids=None,
                        description=None, sparse_patterns=None, colocate=false))]
    fn add_workspace(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        destination_path: PathBuf,
        name: Option<String>,
        revision_ids: Option<Vec<PyCommitId>>,
        description: Option<String>,
        sparse_patterns: Option<Vec<String>>,
        colocate: bool,
    ) -> PyResult<(Self, PyReadonlyRepo, crate::checkout::PyCheckoutStats)> {
        self.with_ws(py, move |inner| {
            Self::add_workspace_inner(
                &inner,
                settings,
                destination_path,
                name,
                revision_ids,
                description,
                sparse_patterns,
                colocate,
            )
        })
    }

    /// `jj workspace forget [names...]` equivalent: stops tracking the
    /// named workspaces' working-copy commits in the repo (bundled into a
    /// single operation, so undoing it restores all of them at once). Does
    /// **not** touch anything on disk in the forgotten workspaces'
    /// directories -- they can be deleted before or after this call.
    ///
    /// `description` overrides the operation description (which defaults
    /// to `forget workspace ...`): `jj workspace remove` forgets through
    /// this same path after snapshotting, but records `remove workspace
    /// ...` instead.
    ///
    /// `forget_store` drops the workspace's recorded path from the
    /// store as well. `jj forget` intentionally keeps it (undoing the
    /// forget restores the workspace, which is only possible while the
    /// path outlives it); `jj remove` drops it along with the deleted
    /// directory. Defaults to dropping, preserving the historical
    /// behavior for existing callers.
    ///
    /// `bookmarks` are local bookmarks to set in the same operation, as
    /// `(name, commit id)`.
    // `settings` stays for API stability: since jj 0.48 a transaction takes
    // its operation metadata from the repo's own settings.
    #[allow(unused_variables)]
    #[pyo3(signature = (settings, names, description=None, *, forget_store=true, add_heads=Vec::new(), bookmarks=Vec::new()))]
    fn forget_workspaces(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        names: Vec<String>,
        description: Option<String>,
        forget_store: bool,
        add_heads: Vec<crate::ids::PyCommitId>,
        bookmarks: Vec<(String, crate::ids::PyCommitId)>,
    ) -> PyResult<PyReadonlyRepo> {
        self.with_ws(py, move |inner| {
            if names.is_empty() {
                return Err(JjError::new_err(
                    "forget_workspaces requires at least one name",
                ));
            }
            let names: Vec<WorkspaceNameBuf> = names
                .iter()
                .map(|n| WorkspaceNameBuf::from(n.as_str()))
                .collect();

            let repo = pollster::block_on(inner.load_at_head()).map_err(map_repo_load_err)?;
            for name in &names {
                if repo.view().get_wc_commit_id(name).is_none() {
                    return Err(JjError::new_err(format!(
                        "no such workspace: `{}`",
                        name.as_str()
                    )));
                }
            }

            // The repo loader already holds the correctly-located
            // workspace store (see `workspace_path` for why it is not
            // `SimpleWorkspaceStore::load(repo_path)` anymore).
            let workspace_store = repo.loader().workspace_store();

            let mut tx = open_tx(&repo, inner.workspace_name(), None);
            let mut_repo = tx.repo_mut();
            for id in &add_heads {
                let commit = pollster::block_on(mut_repo.store().get_commit_async(&id.0))
                    .map_err(map_backend_err)?;
                pollster::block_on(mut_repo.add_head(&commit)).map_err(map_backend_err)?;
            }
            for (name, id) in &bookmarks {
                mut_repo.set_local_bookmark_target(
                    jj_lib::ref_name::RefName::new(name),
                    jj_lib::op_store::RefTarget::normal(id.0.clone()),
                );
            }
            for name in &names {
                pollster::block_on(mut_repo.remove_workspace(name.as_ref()))
                    .map_err(|err| JjError::new_err(err.to_string()))?;
            }
            let name_refs: Vec<&jj_lib::ref_name::WorkspaceName> =
                names.iter().map(|n| n.as_ref()).collect();
            if forget_store {
                workspace_store
                    .forget(&name_refs)
                    .map_err(|err| JjError::new_err(err.to_string()))?;
            }
            // remove_workspace() may abandon a forgotten workspace's discardable
            // wc commit, which is a rewrite that must be rebased away (a no-op
            // if it has no descendants) before Transaction::commit.
            pollster::block_on(mut_repo.rebase_descendants()).map_err(map_transaction_err)?;
            if is_colocated(inner, repo.store())? {
                crate::git::export_refs_only(mut_repo)?;
            }

            let description = description.unwrap_or_else(|| {
                if let [name] = names.as_slice() {
                    format!("forget workspace {}", name.as_str())
                } else {
                    format!(
                        "forget workspaces {}",
                        names
                            .iter()
                            .map(|n| n.as_str())
                            .collect::<Vec<_>>()
                            .join(", ")
                    )
                }
            });
            let new_repo =
                pollster::block_on(tx.commit(description)).map_err(map_transaction_err)?;
            Ok(wrap_repo(&inner, new_repo))
        })
    }

    /// `jj workspace rename <new_name>` equivalent: renames *this*
    /// workspace (the one `self` represents) in both the repo's view and
    /// the on-disk working-copy state -- a no-op returning the current
    /// head repo if `new_name` already matches.
    // `settings` stays for API stability: since jj 0.48 a transaction takes
    // its operation metadata from the repo's own settings.
    #[allow(unused_variables)]
    fn rename_workspace(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        new_name: String,
    ) -> PyResult<PyReadonlyRepo> {
        self.with_ws(py, move |inner| {
            let new_name = WorkspaceNameBuf::from(new_name.as_str());
            if new_name.as_str().is_empty() {
                return Err(JjError::new_err("new workspace name cannot be empty"));
            }
            let old_name = inner.workspace_name().to_owned();

            let repo = pollster::block_on(inner.load_at_head()).map_err(map_repo_load_err)?;
            if new_name == old_name {
                return Ok(wrap_repo(&inner, repo));
            }
            if repo.view().get_wc_commit_id(&old_name).is_none() {
                return Err(JjError::new_err(format!(
                    "the current workspace `{}` is not tracked in the repo",
                    old_name.as_str()
                )));
            }

            // Same correctly-located store as in `forget_workspaces`.
            let workspace_store = repo.loader().workspace_store();

            // The working-copy lock first, as jj takes it: a failure to lock
            // must leave the store and the view alone.
            let mut locked_ws = pollster::block_on(inner.start_working_copy_mutation())
                .map_err(map_working_copy_err)?;
            let mut tx = open_tx(&repo, &old_name, None);
            let mut_repo = tx.repo_mut();
            mut_repo
                .rename_workspace(&old_name, new_name.clone())
                .map_err(|err| JjError::new_err(err.to_string()))?;
            workspace_store
                .rename(&old_name, &new_name)
                .map_err(|err| JjError::new_err(err.to_string()))?;

            locked_ws.locked_wc().rename_workspace(new_name.clone());

            let description = format!(
                "Renamed workspace '{}' to '{}'",
                old_name.as_str(),
                new_name.as_str()
            );
            let new_repo =
                pollster::block_on(tx.commit(description)).map_err(map_transaction_err)?;

            pollster::block_on(locked_ws.finish(new_repo.operation().id().clone()))
                .map_err(map_working_copy_err)?;

            Ok(wrap_repo(&inner, new_repo))
        })
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!("Workspace({})", self.workspace_root(py)?))
    }
}

fn load_workspace(
    settings: &jj_lib::settings::UserSettings,
    path: &std::path::Path,
    store_factories: &jj_lib::store_factories::StoreFactories,
    working_copy_factories: &WorkingCopyFactories,
) -> Result<Workspace, jj_lib::workspace::WorkspaceLoadError> {
    DefaultWorkspaceLoaderFactory.create(path)?.load(
        settings,
        store_factories,
        working_copy_factories,
    )
}

/// `Workspace.git_import_export_lock()`: held inside a `with` block.
#[pyclass(name = "GitImportExportLock", module = "pyjj_bindings", frozen)]
pub struct PyGitImportExportLock {
    path: Option<PathBuf>,
    held: std::sync::Mutex<Option<jj_lib::lock::FileLock>>,
}

#[pymethods]
impl PyGitImportExportLock {
    fn __enter__(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            let lock = self
                .path
                .clone()
                .map(jj_lib::lock::FileLock::lock)
                .transpose()
                .map_err(crate::errors::map_py_err)?;
            *self.held.lock().unwrap() = lock;
            Ok(())
        })
    }

    #[pyo3(signature = (*_exc))]
    fn __exit__(&self, _exc: &Bound<'_, pyo3::types::PyTuple>) {
        self.held.lock().unwrap().take();
    }
}
