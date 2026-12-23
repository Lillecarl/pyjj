use std::cell::RefCell;
use std::sync::Arc;

use pyo3::prelude::*;

use jj_lib::backend::CommitId;
use jj_lib::commit::Commit;
use jj_lib::commit_builder::DetachedCommitBuilder;
use jj_lib::object_id::ObjectId as _;
use jj_lib::op_store::RefTarget;
use jj_lib::op_store::RemoteRef;
use jj_lib::ref_name::RefName;
use jj_lib::ref_name::RemoteName;
use jj_lib::repo::{MutableRepo, ReadonlyRepo, Repo};
use jj_lib::transaction::Transaction;

use crate::refs::{PyBookmark, PyRemoteBookmark, PyRemoteTag, PyTag};
use crate::commit::{PyCommit, PyReadonlyRepo};
use crate::errors::{
    map_backend_err, map_index_err, map_py_err, map_repo_load_err, map_transaction_err,
};
use crate::ids::{PyChangeId, PyCommitId, PySignature};
use crate::settings::PyUserSettings;

// ── ReadonlyRepo ────────────────────────────────────────────────────────────

/// The local bookmarks and tags of a view, shared by `ReadonlyRepo` and
/// `Transaction`, which differ only in where the view comes from.
fn local_bookmarks(view: &jj_lib::view::View) -> Vec<PyBookmark> {
    view.local_bookmarks()
        .map(|(name, target)| PyBookmark::from_target(name, target))
        .collect()
}

fn local_bookmark(view: &jj_lib::view::View, name: &str) -> Option<PyBookmark> {
    let name = RefName::new(name);
    let target = view.get_local_bookmark(name);
    (!target.is_absent()).then(|| PyBookmark::from_target(name, target))
}

fn local_tags(view: &jj_lib::view::View) -> Vec<PyTag> {
    view.local_tags()
        .map(|(name, target)| PyTag::from_target(name, target))
        .collect()
}

fn local_tag(view: &jj_lib::view::View, name: &str) -> Option<PyTag> {
    let name = RefName::new(name);
    let target = view.get_local_tag(name);
    (!target.is_absent()).then(|| PyTag::from_target(name, target))
}

fn remote_bookmarks(view: &jj_lib::view::View) -> Vec<PyRemoteBookmark> {
    view.all_remote_bookmarks()
        .map(|(symbol, remote_ref)| PyRemoteBookmark::from_ref(symbol, remote_ref))
        .collect()
}

fn remote_tags(view: &jj_lib::view::View) -> Vec<PyRemoteTag> {
    view.all_remote_tags()
        .map(|(symbol, remote_ref)| PyRemoteTag::from_ref(symbol, remote_ref))
        .collect()
}

/// Build the disambiguation context `shortest_*_prefix_len` shortens
/// within, following `jj`'s own rule: `revsets.short-prefixes` if
/// set, otherwise `revsets.log`, and no narrowing at all when the
/// chosen one is empty or no settings were given.
fn id_prefix_context(
    repo: &dyn Repo,
    workspace_root: &std::path::Path,
    workspace_name: &jj_lib::ref_name::WorkspaceNameBuf,
    settings: Option<&PyUserSettings>,
) -> PyResult<jj_lib::id_prefix::IdPrefixContext> {
    use jj_lib::id_prefix::IdPrefixContext;
    use jj_lib::revset::RevsetExtensions;

    let context = IdPrefixContext::new(std::sync::Arc::new(RevsetExtensions::new()));
    let Some(settings) = settings else {
        return Ok(context);
    };
    let revset_string = match settings.0.get_string("revsets.short-prefixes") {
        Ok(value) => value,
        // Fall back to `revsets.log` only when the key is unset; a
        // set-but-not-a-string value is a real type error, surfaced
        // the same way every other `get_string` call-site surfaces
        // it rather than silently ignored.
        Err(jj_lib::config::ConfigGetError::NotFound { .. }) => {
            match settings.0.get_string("revsets.log") {
                Ok(value) => value,
                Err(jj_lib::config::ConfigGetError::NotFound { .. }) => String::new(),
                Err(err) => return Err(crate::errors::map_config_err(err)),
            }
        }
        Err(err) => return Err(crate::errors::map_config_err(err)),
    };
    if revset_string.is_empty() {
        return Ok(context);
    }
    let expression = crate::revset::parse_revset(
        repo.store(),
        workspace_root,
        workspace_name,
        settings,
        &revset_string,
    )?;
    Ok(context.disambiguate_within(expression))
}

fn shortest_commit_prefix_len(
    repo: &dyn Repo,
    workspace_root: &std::path::Path,
    workspace_name: &jj_lib::ref_name::WorkspaceNameBuf,
    id: &jj_lib::backend::CommitId,
    settings: Option<&PyUserSettings>,
) -> PyResult<usize> {
    let context = id_prefix_context(repo, workspace_root, workspace_name, settings)?;
    let index = pollster::block_on(context.populate(repo)).map_err(map_py_err)?;
    pollster::block_on(index.shortest_commit_prefix_len(repo, id)).map_err(map_index_err)
}

fn shortest_change_prefix_len(
    repo: &dyn Repo,
    workspace_root: &std::path::Path,
    workspace_name: &jj_lib::ref_name::WorkspaceNameBuf,
    id: &jj_lib::backend::ChangeId,
    settings: Option<&PyUserSettings>,
) -> PyResult<usize> {
    let context = id_prefix_context(repo, workspace_root, workspace_name, settings)?;
    let index = pollster::block_on(context.populate(repo)).map_err(map_py_err)?;
    pollster::block_on(index.shortest_change_prefix_len(repo, id)).map_err(map_index_err)
}

/// A repository to read from: a loaded one, or a transaction as its
/// writes have left it so far.
#[derive(FromPyObject)]
pub enum ReadableRepo<'py> {
    Loaded(PyReadonlyRepo),
    Open(PyRef<'py, PyTransaction>),
}

impl ReadableRepo<'_> {
    /// Run `f` on it with the GIL released.
    pub(crate) fn read<F, R>(self, py: Python<'_>, f: F) -> PyResult<R>
    where
        F: FnOnce(&dyn Repo) -> PyResult<R> + Send,
        R: Send,
    {
        match self {
            Self::Loaded(repo) => py.detach(|| f(repo.inner.as_ref())),
            Self::Open(tx) => with_mut_repo_detached(py, &tx, |mut_repo| f(mut_repo)),
        }
    }
}

#[pymethods]
impl PyReadonlyRepo {
    /// Start a new transaction to make changes to the repo.
    #[pyo3(signature = (settings, args=None))]
    ///
    /// Operation metadata (user, host) follows `settings`. Commits follow
    /// the settings the repo was loaded with, as in jj_lib.
    fn start_transaction(&self, settings: &PyUserSettings, args: Option<String>) -> PyTransaction {
        PyTransaction {
            inner: RefCell::new(Some(open_tx(&self.inner, &self.workspace_name, args))),
            settings: settings.0.clone(),
            workspace_root: self.workspace_root.clone(),
            workspace_name: self.workspace_name.clone(),
        }
    }

    /// Get the current view summary (workspace→commit mapping).
    fn view(&self) -> std::collections::BTreeMap<String, String> {
        self.inner
            .view()
            .wc_commit_ids()
            .iter()
            .map(|(name, commit_id)| (name.as_str().to_owned(), commit_id.hex()))
            .collect()
    }

    /// The Git HEAD this view last imported or exported for
    /// `workspace_name`: one hex id per side of a conflict, `None` for an
    /// absent side. An absent HEAD is `[None]`.
    fn git_head(&self, workspace_name: &str) -> Vec<Option<String>> {
        let name = jj_lib::ref_name::WorkspaceNameBuf::from(workspace_name);
        self.inner
            .view()
            .git_head(&name)
            .iter()
            .map(|id| id.as_ref().map(|id| id.hex()))
            .collect()
    }

    /// Look up a commit by its [`CommitId`].
    fn get_commit(&self, py: Python<'_>, commit_id: &PyCommitId) -> PyResult<PyCommit> {
        py.detach(|| {
            let commit = pollster::block_on(self.inner.store().get_commit_async(&commit_id.0))
                .map_err(map_backend_err)?;
            Ok(PyCommit {
                inner: commit,
                _repo: Some(self.inner.clone()),
            })
        })
    }

    /// Parse and evaluate a revset expression (e.g. `"@"`, `"main"`,
    /// `"ancestors(@, 5)"`), returning matching commits in topological
    /// (children-before-parents) order. `files` keeps only the commits
    /// that touch a path it matches, as `jj log FILESETS` does. `within`
    /// keeps only those commits, and `variables` are names the expression
    /// may use for a string, as `revsets.git-push` uses `remote`.
    #[pyo3(signature = (settings, revision, files=None, *, within=None, variables=None))]
    fn revset(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        revision: &str,
        files: Option<crate::file::PyFileset>,
        within: Option<Vec<PyCommitId>>,
        variables: Option<std::collections::HashMap<String, String>>,
    ) -> PyResult<Vec<PyCommit>> {
        let within: Option<Vec<_>> = within.map(|ids| ids.into_iter().map(|id| id.0).collect());
        let variables: Vec<_> = variables.unwrap_or_default().into_iter().collect();
        py.detach(|| {
            let scope = crate::revset::Scope {
                files: files.as_ref().map(|f| &f.0),
                within: within.as_deref(),
                variables: &variables,
            };
            crate::revset::evaluate_revset(self, settings, revision, scope)
        })
    }

    /// `jj converge`'s search half: evaluate `revset` and return the
    /// divergent changes it matches -- change ids naming two or more
    /// visible commits -- in change-id order. Empty when there is no
    /// divergence in the search space.
    fn find_divergent_changes(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        revset: &str,
    ) -> PyResult<Vec<crate::converge::PyDivergentChange>> {
        py.detach(|| crate::converge::divergent_changes_for(self, settings, revset))
    }

    /// Like `revset()`, but each commit comes with edges to its relevant
    /// ancestors instead of being a flat list -- see
    /// `pyjj_bindings.graph::log_graph`'s docs for the exact edge/ordering
    /// semantics (same primitives `jj log`'s own graph is built on).
    /// `limit`, if given, stops after that many rows. `files` narrows the
    /// revset the way `revset()`'s does, so elided commits draw as
    /// indirect edges. `prioritize` is a revset whose branches come first
    /// among siblings, as jj's `revsets.log-graph-prioritize` (`present(@)`
    /// by default) puts `@`'s branch first in a drawn graph.
    #[pyo3(signature = (settings, revision, limit=None, files=None, prioritize=None))]
    fn log_graph(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        revision: &str,
        limit: Option<usize>,
        files: Option<crate::file::PyFileset>,
        prioritize: Option<String>,
    ) -> PyResult<Vec<crate::graph::PyGraphNode>> {
        py.detach(|| {
            crate::graph::log_graph(
                self,
                settings,
                revision,
                limit,
                files.as_ref().map(|f| &f.0),
                prioritize.as_deref(),
            )
        })
    }

    /// How the given commits evolved: every earlier version of each
    /// change, newest first, the way `jj evolog` shows it. See
    /// `EvolutionEntry`. `limit` stops after that many entries.
    #[pyo3(signature = (start_commits, limit=None))]
    fn evolution_log(
        &self,
        py: Python<'_>,
        start_commits: Vec<PyCommitId>,
        limit: Option<usize>,
    ) -> PyResult<Vec<crate::evolution::PyEvolutionEntry>> {
        py.detach(|| crate::evolution::evolution_log(self, start_commits, limit))
    }

    /// The same walk, topologically grouped and carrying graph edges --
    /// what `jj evolog` draws. `evolution_log()` keeps the raw order,
    /// which is what `--no-graph` prints.
    #[pyo3(signature = (start_commits, limit=None))]
    fn evolution_graph(
        &self,
        py: Python<'_>,
        start_commits: Vec<PyCommitId>,
        limit: Option<usize>,
    ) -> PyResult<Vec<crate::evolution::PyEvolutionEntry>> {
        py.detach(|| crate::evolution::evolution_graph(self, start_commits, limit))
    }

    /// All local bookmarks, in lexicographical order.
    fn bookmarks(&self) -> Vec<PyBookmark> {
        local_bookmarks(self.inner.view())
    }

    /// The changes `from_` make, as they are on `to`'s parents:
    /// `rebase_to_dest_parent`. `jj evolog --patch` compares a version
    /// with this tree of its predecessors. With none, it is the tree of
    /// `to`'s parents.
    fn rebased_to_parents(
        &self,
        py: Python<'_>,
        from_: Vec<PyCommit>,
        to: PyCommit,
    ) -> PyResult<crate::tree::PyMergedTree> {
        let from: Vec<_> = from_.into_iter().map(|c| c.inner).collect();
        py.detach(|| {
            pollster::block_on(jj_lib::rewrite::rebase_to_dest_parent(
                self.inner.index(),
                &from,
                &to.inner,
            ))
            .map(crate::tree::PyMergedTree::bare)
            .map_err(crate::errors::map_backend_err)
        })
    }

    /// The two trees `jj interdiff --from A --to B` compares, each side a
    /// revision set given as its `roots()` and `heads()`: each side reads
    /// as if its revisions were squashed into one, and `from`'s change is
    /// rebased onto `to`'s parents.
    #[pyo3(signature = (from_roots, from_heads, to_roots, to_heads))]
    fn interdiff_trees(
        &self,
        py: Python<'_>,
        from_roots: Vec<PyCommit>,
        from_heads: Vec<PyCommit>,
        to_roots: Vec<PyCommit>,
        to_heads: Vec<PyCommit>,
    ) -> PyResult<(crate::tree::PyMergedTree, crate::tree::PyMergedTree)> {
        let inner = |cs: Vec<PyCommit>| -> Vec<_> { cs.into_iter().map(|c| c.inner).collect() };
        let (fr, fh) = (inner(from_roots), inner(from_heads));
        let (tr, th) = (inner(to_roots), inner(to_heads));
        py.detach(|| crate::tree::interdiff_trees(self, (&fr, &fh), (&tr, &th)))
    }

    /// jj's `materialize_merge_result_to_bytes`: what a reader sees of
    /// a merge that did not resolve.
    ///
    /// `jj evolog --patch` needs it. A squash gives a version two
    /// predecessors, and jj merges their descriptions the way it
    /// merges their trees -- the two descriptions against an empty
    /// base. That merge rarely resolves, so the description the diff
    /// starts from is the conflict, markers and all.
    #[pyo3(signature = (removes: "typing.Sequence[bytes]", adds: "typing.Sequence[bytes]", settings))]
    fn materialize_merge(
        &self,
        py: Python<'_>,
        removes: Vec<Vec<u8>>,
        adds: Vec<Vec<u8>>,
        settings: &crate::settings::PyUserSettings,
    ) -> PyResult<std::borrow::Cow<'_, [u8]>> {
        py.detach(|| {
            use jj_lib::conflict_labels::ConflictLabels;
            use jj_lib::conflicts::{
                ConflictMarkerStyle, ConflictMaterializeOptions, materialize_merge_result_to_bytes,
            };
            let marker_style: ConflictMarkerStyle = settings
                .0
                .get("ui.conflict-marker-style")
                .map_err(crate::errors::map_py_err)?;
            let options = ConflictMaterializeOptions {
                marker_style,
                marker_len: None,
                merge: self.inner.store().merge_options().clone(),
            };
            let merge = jj_lib::merge::Merge::from_removes_adds(removes, adds);
            let out =
                materialize_merge_result_to_bytes(&merge, &ConflictLabels::unlabeled(), &options);
            Ok(std::borrow::Cow::Owned(out.into()))
        })
    }

    /// The remotes the view holds refs of, `git` included. A remote added
    /// to the Git config and never fetched is not one of them.
    fn remote_views(&self) -> Vec<&str> {
        self.inner
            .view()
            .remote_views()
            .map(|(name, _)| name.as_str())
            .collect()
    }

    /// All remote-tracking bookmarks, in lexicographical order.
    ///
    /// A colocated repository has a `git` remote, so a bookmark that
    /// has been exported appears here as well as in `bookmarks()`. jj
    /// prints both wherever it lists a commit's refs.
    fn remote_bookmarks(&self) -> Vec<PyRemoteBookmark> {
        remote_bookmarks(self.inner.view())
    }

    /// `revset::walk_revs(wanted, unwanted).count_estimate()`: how many
    /// commits `wanted` reaches that `unwanted` does not.
    ///
    /// A bookmark listing calls this twice for every tracked remote
    /// ref, once each way, to say how far the remote sits from the
    /// local bookmark. The result is jj's own size hint: a lower bound,
    /// and an upper bound when the count is exact. jj prints "ahead by
    /// N commits" for an exact count and "ahead by at least N commits"
    /// otherwise.
    fn walk_revs_count(
        &self,
        py: Python<'_>,
        wanted: Vec<PyCommitId>,
        unwanted: Vec<PyCommitId>,
    ) -> PyResult<(usize, Option<usize>)> {
        py.detach(|| {
            let wanted: Vec<CommitId> = wanted.into_iter().map(|id| id.0).collect();
            let unwanted: Vec<CommitId> = unwanted.into_iter().map(|id| id.0).collect();
            let revset = jj_lib::revset::walk_revs(self.inner.as_ref(), &wanted, &unwanted)
                .map_err(crate::errors::map_revset_eval_err)?;
            pollster::block_on(revset.count_estimate()).map_err(crate::errors::map_revset_eval_err)
        })
    }

    /// `jj interdiff --from A --to B`: how the changes `from_` makes
    /// differ from the changes `to` makes. Unlike a plain diff, this
    /// leaves out whatever changed between the two commits' parents.
    #[pyo3(signature = (from_, to, paths=None))]
    fn interdiff(
        &self,
        py: Python<'_>,
        from_: &PyCommit,
        to: &PyCommit,
        paths: Option<crate::rewrite::PathSpec>,
    ) -> PyResult<Vec<crate::tree::PyDiffEntry>> {
        py.detach(|| crate::tree::interdiff_commits(self, from_, to, paths))
    }

    /// Whether `onto` already holds every change `base` -> `tip` makes,
    /// however it got there. See `pyjj_bindings.tree::contains_changes`.
    fn contains_changes(
        &self,
        py: Python<'_>,
        onto: &PyCommit,
        base: &PyCommit,
        tip: &PyCommit,
    ) -> PyResult<bool> {
        py.detach(|| crate::tree::contains_changes(onto, base, tip))
    }

    /// All local tags, in lexicographical order. Tags are typically
    /// populated by `git_import_refs()` from real Git tags, though nothing
    /// prevents setting them by hand via `Transaction.set_tag()`.
    fn tags(&self) -> Vec<PyTag> {
        local_tags(self.inner.view())
    }

    /// Every remote tag, as `name@remote`.
    ///
    /// The mirror of `remote_bookmarks()`: a colocated repository has a
    /// `git` remote, so a tag the repository exported appears here as
    /// well as in `tags()`. `jj tag list --all-remotes` lists both.
    fn remote_tags(&self) -> Vec<PyRemoteTag> {
        remote_tags(self.inner.view())
    }

    /// The named local tag, or `None` if it doesn't exist.
    fn get_tag(&self, name: &str) -> Option<PyTag> {
        local_tag(self.inner.view(), name)
    }

    /// Names of all configured Git remotes.
    fn git_remotes(&self) -> PyResult<Vec<String>> {
        crate::git::list_remotes(self.inner.store())
    }

    /// Every configured Git remote as `(name, fetch_url, push_url)`.
    fn git_remote_urls(&self) -> PyResult<Vec<(String, String, String)>> {
        crate::git::remote_urls(self.inner.store())
    }

    /// The Git remotes that fetch from or push to one of `urls`, as the
    /// Git config spells them.
    fn git_remotes_with_url(&self, urls: Vec<String>) -> PyResult<Vec<String>> {
        crate::git::remotes_with_url(self.inner.store(), &urls)
    }

    /// The named local bookmark, or `None` if it doesn't exist.
    fn get_bookmark(&self, name: &str) -> Option<PyBookmark> {
        local_bookmark(self.inner.view(), name)
    }

    /// Convenience for revsets expected to resolve to exactly one commit.
    /// Raises `RevsetEvalError` if the revset matched zero or more than one
    /// commit.
    fn resolve_single(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        revision: &str,
    ) -> PyResult<PyCommit> {
        py.detach(|| {
            let mut commits = crate::revset::evaluate_revset(
                self,
                settings,
                revision,
                crate::revset::Scope::default(),
            )?;
            match commits.len() {
                1 => Ok(commits.pop().unwrap()),
                0 => Err(crate::errors::RevsetEvalError::new_err(format!(
                    "revset `{revision}` didn't resolve to any revisions"
                ))),
                n => Err(crate::errors::RevsetEvalError::new_err(format!(
                    "revset `{revision}` resolved to {n} revisions, expected exactly one"
                ))),
            }
        })
    }

    /// The operation this repo was loaded at (the current head of `jj op
    /// log`, from this repo's point of view).
    #[getter]
    fn operation(&self) -> crate::operation::PyOperation {
        crate::operation::PyOperation(self.inner.operation().clone())
    }

    /// The shortest prefix length (in hex characters) of `commit_id` that
    /// still resolves to it -- pass this to `CommitId.short()` to get the
    /// same "shortest unique prefix" `jj log` highlights.
    ///
    /// Without `settings`, this disambiguates against every commit in the
    /// repo. Pass `settings` to narrow it the way `jj` does: the
    /// `revsets.short-prefixes` revset, or `revsets.log` when that is
    /// unset, becomes the set ids are shortened within, so a small
    /// working set gets short ids even in a large repo. An empty string
    /// for either turns the narrowing off.
    ///
    /// Either way the result is widened past any prefix that a bookmark
    /// or tag name would shadow, since such a prefix would no longer
    /// resolve to the commit.
    #[pyo3(signature = (commit_id, settings=None))]
    fn shortest_commit_id_prefix_len(
        &self,
        py: Python<'_>,
        commit_id: &PyCommitId,
        settings: Option<&PyUserSettings>,
    ) -> PyResult<usize> {
        py.detach(|| {
            shortest_commit_prefix_len(
                self.inner.as_ref(),
                &self.workspace_root,
                &self.workspace_name,
                &commit_id.0,
                settings,
            )
        })
    }

    /// Change-id equivalent of `shortest_commit_id_prefix_len()` -- pass
    /// the result to `ChangeId.reverse_hex()[:n]` (jj displays change ids
    /// reversed, so the *shortest unique prefix* is the leading `n`
    /// characters of the already-reversed hex string, same as `jj log`).
    #[pyo3(signature = (change_id, settings=None))]
    fn shortest_change_id_prefix_len(
        &self,
        py: Python<'_>,
        change_id: &PyChangeId,
        settings: Option<&PyUserSettings>,
    ) -> PyResult<usize> {
        py.detach(|| {
            shortest_change_prefix_len(
                self.inner.as_ref(),
                &self.workspace_root,
                &self.workspace_name,
                &change_id.0,
                settings,
            )
        })
    }

    /// The full operation log, walked backward from `self.operation`,
    /// newest first -- same order as `jj op log`.
    fn operation_log(&self, py: Python<'_>) -> PyResult<Vec<crate::operation::PyOperation>> {
        py.detach(|| crate::oplog::operation_log(self.inner.as_ref()))
    }

    /// The operations that `self.operation` descends from and `root` does
    /// not, newest first: what restoring `root` would take back.
    fn operations_since(
        &self,
        py: Python<'_>,
        root: &crate::operation::PyOperation,
    ) -> PyResult<Vec<crate::operation::PyOperation>> {
        let root = root.0.clone();
        py.detach(|| crate::oplog::operations_since(self.inner.as_ref(), root))
    }

    /// The operation `name` names, as jj's command line reads it: `@` for
    /// the operation this repo is loaded at, an id or a unique prefix of
    /// one, and `-` or `+` behind either to walk to a parent or a child.
    fn resolve_operation(
        &self,
        py: Python<'_>,
        name: &str,
    ) -> PyResult<crate::operation::PyOperation> {
        py.detach(|| {
            pollster::block_on(jj_lib::op_walk::resolve_op_with_repo(
                self.inner.as_ref(),
                name,
            ))
            .map(crate::operation::PyOperation)
            .map_err(crate::errors::map_op_name_err)
        })
    }

    /// `jj --at-op=<id>` equivalent: loads a full read-only repo view as it
    /// was at `op` (from `operation_log()`/`resolve_operation()`), not just
    /// this repo's current head. Purely read-only historical inspection --
    /// doesn't touch the working copy or move any workspace's current
    /// operation; use `Transaction.restore_operation()` (and commit it) if
    /// you actually want to move the repo backward.
    fn load_at_operation(
        &self,
        py: Python<'_>,
        op: &crate::operation::PyOperation,
    ) -> PyResult<PyReadonlyRepo> {
        py.detach(|| {
            let repo = pollster::block_on(self.inner.loader().load_at(&op.0))
                .map_err(map_repo_load_err)?;
            Ok(PyReadonlyRepo {
                inner: repo,
                workspace_root: self.workspace_root.clone(),
                workspace_name: self.workspace_name.clone(),
            })
        })
    }

    /// The name of the backend this repo's commits are stored in, as
    /// `jj util backend name` prints it.
    ///
    /// It is the string written to `.jj/repo/store/type` when the repo
    /// was created, so it identifies the storage format, not the remote
    /// or the working copy.
    #[getter]
    fn backend_name(&self) -> String {
        self.inner.store().backend().name().to_string()
    }

    /// `jj util gc`: collects garbage in the operation store and the
    /// commit store.
    ///
    /// `max_age_secs` keeps anything written more recently than that,
    /// reachable or not, because a concurrent process may not have
    /// referenced its new objects yet. `jj util gc` defaults to two
    /// weeks; `--expire=now` passes 0.
    ///
    /// Raises `JjError` unless this repo is at the head operation, and
    /// `ValueError` for a cutoff no clock can represent.
    #[pyo3(signature = (max_age_secs=14.0 * 86400.0))]
    fn gc(&self, py: Python<'_>, max_age_secs: f64) -> PyResult<()> {
        py.detach(|| crate::gc::gc(self, max_age_secs))
    }

    /// Folds `operations` into the single operation their merge
    /// represents, ready to hand back to `load_at_operation()`.
    ///
    /// `jj op diff` needs this. The "from" side of a merge operation is
    /// its several parents, and they must become one repo view before
    /// the two sides can be compared.
    fn merge_operations(
        &self,
        py: Python<'_>,
        operations: Vec<crate::operation::PyOperation>,
    ) -> PyResult<crate::operation::PyOperation> {
        py.detach(|| crate::opdiff::merge_operations(self, operations))
    }

    /// `jj op diff`: what changed in the repository between the
    /// operation `other` was loaded at and this one.
    ///
    /// Both repos come from `load_at_operation()`. `changes_in` limits
    /// which revisions are listed one by one; the rest are only counted,
    /// in the result's `elided_*` fields. It defaults to the
    /// `revsets.op-diff-changes-in` setting.
    ///
    /// Read-only. The index merge this needs happens in a transaction
    /// that is dropped, never committed.
    #[pyo3(signature = (other, settings, changes_in=None))]
    fn operation_diff(
        &self,
        py: Python<'_>,
        other: &PyReadonlyRepo,
        settings: &PyUserSettings,
        changes_in: Option<&str>,
    ) -> PyResult<crate::opdiff::PyOperationDiff> {
        py.detach(|| crate::opdiff::operation_diff(other, self, settings, changes_in))
    }

    /// Hex id of the operation this repo view was loaded at.
    ///
    /// `jj` abbreviates this to 12 characters when it prints an
    /// `jj op restore` hint.
    #[getter]
    fn operation_id(&self) -> String {
        self.inner.operation().id().hex()
    }

    fn __repr__(&self) -> String {
        format!("ReadonlyRepo(op={})", self.inner.operation().id().hex())
    }
}

// ── Transaction ─────────────────────────────────────────────────────────────

/// A mutable transaction on a repo.
///
/// Combines `Transaction` and `MutableRepo` — you can create commits,
/// modify refs, rebase, and finally `commit()` to publish.
///
/// Not thread-safe — bound to the thread that created it.
#[pyclass(name = "Transaction", unsendable)]
pub struct PyTransaction {
    /// Using RefCell so we can take ownership for commit() while still
    /// allowing &mut access to the inner MutableRepo for builder methods.
    inner: RefCell<Option<Transaction>>,
    settings: jj_lib::settings::UserSettings,
    workspace_root: std::path::PathBuf,
    workspace_name: jj_lib::ref_name::WorkspaceNameBuf,
}

/// Finish `tx`: publish its operation, or with `integrate` false only
/// write it (`maybe_commit_transaction` in jj's cli_util.rs).
pub fn commit_tx(
    tx: jj_lib::transaction::Transaction,
    description: impl Into<String>,
    integrate: bool,
) -> PyResult<Arc<ReadonlyRepo>> {
    let unpublished = pollster::block_on(tx.write(description)).map_err(map_transaction_err)?;
    if integrate {
        pollster::block_on(unpublished.publish()).map_err(map_transaction_err)
    } else {
        Ok(unpublished.leave_unpublished())
    }
}

/// A transaction stamped the way jj stamps every one it starts: the
/// workspace, and the command line when there is one. Open it before the
/// work, so the operation records when the work started.
pub(crate) fn open_tx(
    repo: &Arc<ReadonlyRepo>,
    workspace_name: &jj_lib::ref_name::WorkspaceName,
    args: Option<String>,
) -> Transaction {
    let mut tx = Transaction::new(repo);
    tx.set_workspace_name(workspace_name);
    if let Some(args) = args {
        tx.set_attribute("args".to_string(), args);
    }
    tx
}

fn transaction_finished() -> PyErr {
    crate::errors::TransactionError::new_err("Transaction already committed")
}

fn with_tx<F, R>(tx: &PyTransaction, f: F) -> PyResult<R>
where
    F: FnOnce(&mut Transaction) -> PyResult<R>,
{
    let mut opt = tx.inner.borrow_mut();
    f(opt.as_mut().ok_or_else(transaction_finished)?)
}

fn with_mut_repo<F, R>(tx: &PyTransaction, f: F) -> PyResult<R>
where
    F: FnOnce(&mut MutableRepo) -> PyResult<R>,
{
    with_tx(tx, |tx| f(tx.repo_mut()))
}

/// A value carried into `py.detach` without leaving its thread.
///
/// `detach` asks for `Send` only to prove the closure holds no Python
/// reference; it runs the closure on the calling thread. `MutableRepo` is
/// not `Send` (its index is a `Box<dyn MutableIndex>`), but it never moves:
/// `PyTransaction` is unsendable, so pyo3 stops every other thread before
/// it reaches `inner`, and this thread runs no Python until `detach`
/// returns.
struct SameThread<T>(T);

// SAFETY: see above -- the value is used only on the thread that owns it.
unsafe impl<T> Send for SameThread<T> {}

impl<T> SameThread<T> {
    // A method, not `.0`: a closure that names the field captures only the
    // field, which is not `Send`.
    fn into_inner(self) -> T {
        self.0
    }
}

/// `with_mut_repo` with the GIL released, for network-bound work: a fetch
/// or push waits on a subprocess, and other Python threads should run.
fn with_mut_repo_detached<F, R>(py: Python<'_>, tx: &PyTransaction, f: F) -> PyResult<R>
where
    F: FnOnce(&mut MutableRepo) -> PyResult<R> + Send,
    R: Send,
{
    with_mut_repo(tx, |mut_repo| {
        let mut_repo = SameThread(mut_repo);
        py.detach(move || f(mut_repo.into_inner()))
    })
}

impl PyTransaction {
    pub(crate) fn workspace_root(&self) -> &std::path::Path {
        &self.workspace_root
    }

    pub(crate) fn workspace_name(&self) -> &jj_lib::ref_name::WorkspaceNameBuf {
        &self.workspace_name
    }
}

#[pymethods]
impl PyTransaction {
    /// Create a new commit with the given parent IDs. With more than one
    /// parent, the initial tree is their actual merge (auto-resolving what
    /// it can, same as `jj new <rev1> <rev2> ...`) -- not just the first
    /// parent's tree -- so paths the parents changed differently come out
    /// conflicted, same as real jj.
    /// Returns a [`CommitBuilder`] for further configuration.
    ///
    /// `settings` is ignored. jj-lib takes the author, committer, signing
    /// and change-id source from the settings the repo was loaded with,
    /// not from these or from `start_transaction`'s.
    fn new_commit(
        slf: &Bound<'_, Self>,
        _settings: &PyUserSettings,
        parent_ids: Vec<PyCommitId>,
    ) -> PyResult<PyCommitBuilder> {
        let parents: Vec<CommitId> = parent_ids.into_iter().map(|p| p.0).collect();
        if parents.is_empty() {
            return Err(crate::errors::TransactionError::new_err(
                "new_commit requires at least one parent",
            ));
        }
        PyCommitBuilder::bind(slf, |mut_repo| {
            let commits: Vec<Commit> = parents
                .iter()
                .map(|id| {
                    pollster::block_on(mut_repo.base_repo().store().get_commit_async(id))
                        .map_err(map_backend_err)
                })
                .collect::<PyResult<_>>()?;
            let tree = pollster::block_on(jj_lib::rewrite::merge_commit_trees(mut_repo, &commits))
                .map_err(map_backend_err)?;
            let builder = mut_repo.new_commit(parents, tree);
            Ok(builder.detach())
        })
    }

    /// Rewrite an existing commit. Returns a [`CommitBuilder`].
    /// `settings` is ignored, as in `new_commit`.
    fn rewrite_commit(
        slf: &Bound<'_, Self>,
        _settings: &PyUserSettings,
        predecessor: &PyCommit,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            let builder = pollster::block_on(mut_repo.rewrite_commit(&predecessor.inner));
            Ok(builder.detach())
        })
    }

    /// `jj workspace forget`'s write: the view no longer has workspace
    /// `name`. Its working-copy commit goes too when it is discardable,
    /// which is a rewrite, so rebase descendants before `commit()`. The
    /// path the workspace store recorded stays, for an undo to find.
    fn remove_workspace(&self, name: String) -> PyResult<()> {
        let name = jj_lib::ref_name::WorkspaceNameBuf::from(name);
        with_mut_repo(self, |mut_repo| {
            pollster::block_on(mut_repo.remove_workspace(&name)).map_err(map_transaction_err)
        })
    }

    /// Set the working-copy commit for a workspace. A lower-level primitive
    /// than `edit()` — it doesn't auto-abandon whatever commit the
    /// workspace was previously pointing at, even if that commit is now an
    /// orphaned, empty, undescribed head. Most callers advancing the
    /// working copy (`jj new`/`jj describe`-workflow) want `edit()` instead.
    fn set_wc_commit(&self, workspace_name: String, commit_id: &PyCommitId) -> PyResult<()> {
        use jj_lib::ref_name::WorkspaceNameBuf;
        let name = WorkspaceNameBuf::from(workspace_name.as_str());
        with_mut_repo(self, |mut_repo| {
            mut_repo
                .set_wc_commit(name, commit_id.0.clone())
                .map_err(map_transaction_err)?;
            Ok(())
        })
    }

    /// `jj new <rev>`/`jj edit <rev>`'s core semantic: point a workspace's
    /// working-copy commit at `commit` (registering it as a repo head if
    /// it isn't already), *and* abandon the commit the workspace was
    /// previously pointing at if it's discardable (empty + no description),
    /// not referenced by a bookmark/tag/another workspace, and *still a
    /// head* at this point — same as `MutableRepo::edit`'s own doc comment
    /// describes. That head-check is why advancing forward with a plain
    /// child of the current wc (the everyday `jj new` case) does *not*
    /// abandon the old commit (writing the child already made it non-head,
    /// since it now has a visible child) — the abandon only fires when
    /// `commit` isn't a descendant of the old wc commit (e.g. `jj new
    /// <unrelated-rev>`/`jj edit <sibling>`), leaving the old one an
    /// orphaned, empty, undescribed head. When the abandon *does* fire, it
    /// registers a rewrite like any other, so `rebase_descendants()` is
    /// still required before `commit()` even though the abandoned commit
    /// had no descendants of its own to rebase — same
    /// assert-non-empty-`parent_mapping` requirement documented on
    /// `checkout::snapshot()`.
    fn edit(&self, workspace_name: String, commit: &PyCommit) -> PyResult<()> {
        use jj_lib::ref_name::WorkspaceNameBuf;
        let name = WorkspaceNameBuf::from(workspace_name.as_str());
        with_mut_repo(self, |mut_repo| {
            pollster::block_on(mut_repo.edit(name, &commit.inner)).map_err(map_transaction_err)
        })
    }

    /// Create a new working-copy commit *on top of* `commit` (carrying its
    /// tree) and edit that, returning the new commit.
    ///
    /// This is `jj_lib`'s `MutableRepo::check_out`, and it differs from
    /// `edit()`: `edit()` moves the working copy onto `commit` itself,
    /// while this leaves `commit` untouched and puts a fresh child in
    /// front of it. `jj bisect run` uses this one, so each candidate is
    /// tested without rewriting the revision being tested.
    fn check_out(&self, workspace_name: String, commit: &PyCommit) -> PyResult<PyCommit> {
        use jj_lib::ref_name::WorkspaceNameBuf;
        let name = WorkspaceNameBuf::from(workspace_name.as_str());
        let new_commit = with_mut_repo(self, |mut_repo| {
            pollster::block_on(mut_repo.check_out(name, &commit.inner)).map_err(map_transaction_err)
        })?;
        Ok(PyCommit {
            inner: new_commit,
            _repo: None,
        })
    }

    /// Point a local bookmark at a commit, creating it if it didn't exist.
    /// Overwrites any existing (possibly conflicted) target.
    fn set_bookmark(&self, name: &str, commit_id: &PyCommitId) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            mut_repo.set_local_bookmark_target(
                RefName::new(name),
                RefTarget::normal(commit_id.0.clone()),
            );
            Ok(())
        })
    }

    /// jj's `experimental-advance-branches`: every bookmark on one of
    /// `from_ids` that `enabled-branches` selects and `disabled-branches`
    /// does not moves to `to_id`. Conflicted bookmarks trade the old
    /// commit for the new one and stay conflicted. Returns the moved names.
    fn advance_bookmarks(
        &self,
        settings: &PyUserSettings,
        from_ids: Vec<PyCommitId>,
        to_id: &PyCommitId,
    ) -> PyResult<Vec<String>> {
        let patterns = |key: &str| -> PyResult<Vec<String>> {
            let patterns = settings.get_opt(&format!("experimental-advance-branches.{key}"))?;
            Ok(patterns.unwrap_or_default())
        };
        let enabled = patterns("enabled-branches")?;
        let disabled = crate::name_pattern::parse_union(&patterns("disabled-branches")?)?;
        let matcher = crate::name_pattern::parse_union(&enabled)?
            .intersection(disabled.negated())
            .to_matcher();
        with_mut_repo(self, |mut_repo| {
            let mut moved = Vec::new();
            for from in &from_ids {
                let names: Vec<_> = mut_repo
                    .view()
                    .local_bookmarks_for_commit(&from.0)
                    .map(|(name, _)| name.to_owned())
                    .filter(|name| matcher.is_match(name.as_str()))
                    .collect();
                for name in names {
                    pollster::block_on(mut_repo.merge_local_bookmark(
                        &name,
                        &RefTarget::normal(from.0.clone()),
                        &RefTarget::normal(to_id.0.clone()),
                    ))
                    .map_err(map_index_err)?;
                    moved.push(name.into_string());
                }
            }
            Ok(moved)
        })
    }

    /// `jj bookmark rename`'s ref move: `new` takes `old`'s target as it
    /// is, a conflict included, and `old` is removed. Remote tracking is
    /// the caller's to carry over.
    fn rename_bookmark(&self, old: &str, new: &str) -> PyResult<()> {
        if old == new {
            return Ok(());
        }
        with_mut_repo(self, |mut_repo| {
            let target = mut_repo.get_local_bookmark(RefName::new(old)).clone();
            mut_repo.set_local_bookmark_target(RefName::new(new), target);
            mut_repo.set_local_bookmark_target(RefName::new(old), RefTarget::absent());
            Ok(())
        })
    }

    /// Delete a local bookmark. No-op if it didn't exist.
    fn delete_bookmark(&self, name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            mut_repo.set_local_bookmark_target(RefName::new(name), RefTarget::absent());
            Ok(())
        })
    }

    /// Delete a remote-tracking bookmark (`name@remote`). No-op if it
    /// didn't exist. This is what `jj bookmark forget --include-remotes`
    /// does to each corresponding remote bookmark (via
    /// `set_remote_bookmark(symbol, absent)`), as opposed to merely
    /// untracking it, which is what a plain forget does instead.
    fn remove_remote_bookmark(&self, remote: &str, name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            let symbol = RefName::new(name).to_remote_symbol(RemoteName::new(remote));
            mut_repo.set_remote_bookmark(symbol, RemoteRef::absent());
            Ok(())
        })
    }

    /// The named local bookmark as currently seen within this transaction,
    /// or `None` if it doesn't exist.
    fn get_bookmark(&self, name: &str) -> PyResult<Option<PyBookmark>> {
        with_mut_repo(self, |mut_repo| Ok(local_bookmark(mut_repo.view(), name)))
    }

    /// All local bookmarks as currently seen within this transaction.
    fn bookmarks(&self) -> PyResult<Vec<PyBookmark>> {
        with_mut_repo(self, |mut_repo| Ok(local_bookmarks(mut_repo.view())))
    }

    /// All remote-tracking bookmarks as currently seen within this
    /// transaction.
    fn remote_bookmarks(&self) -> PyResult<Vec<PyRemoteBookmark>> {
        with_mut_repo(self, |mut_repo| Ok(remote_bookmarks(mut_repo.view())))
    }

    /// All remote tags as currently seen within this transaction.
    fn remote_tags(&self) -> PyResult<Vec<PyRemoteTag>> {
        with_mut_repo(self, |mut_repo| Ok(remote_tags(mut_repo.view())))
    }

    /// `ReadonlyRepo.shortest_commit_id_prefix_len()`, among the commits
    /// this transaction sees.
    #[pyo3(signature = (commit_id, settings=None))]
    fn shortest_commit_id_prefix_len(
        &self,
        commit_id: &PyCommitId,
        settings: Option<&PyUserSettings>,
    ) -> PyResult<usize> {
        with_mut_repo(self, |mut_repo| {
            shortest_commit_prefix_len(
                mut_repo,
                self.workspace_root(),
                self.workspace_name(),
                &commit_id.0,
                settings,
            )
        })
    }

    /// `ReadonlyRepo.shortest_change_id_prefix_len()`, among the commits
    /// this transaction sees.
    #[pyo3(signature = (change_id, settings=None))]
    fn shortest_change_id_prefix_len(
        &self,
        change_id: &PyChangeId,
        settings: Option<&PyUserSettings>,
    ) -> PyResult<usize> {
        with_mut_repo(self, |mut_repo| {
            shortest_change_prefix_len(
                mut_repo,
                self.workspace_root(),
                self.workspace_name(),
                &change_id.0,
                settings,
            )
        })
    }

    /// Point a local tag at a commit, creating it if it didn't exist.
    /// Overwrites any existing (possibly conflicted) target.
    fn set_tag(&self, name: &str, commit_id: &PyCommitId) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            mut_repo
                .set_local_tag_target(RefName::new(name), RefTarget::normal(commit_id.0.clone()));
            Ok(())
        })
    }

    /// Delete a local tag. No-op if it didn't exist.
    fn delete_tag(&self, name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            mut_repo.set_local_tag_target(RefName::new(name), RefTarget::absent());
            Ok(())
        })
    }

    /// The named local tag as currently seen within this transaction, or
    /// `None` if it doesn't exist.
    fn get_tag(&self, name: &str) -> PyResult<Option<PyTag>> {
        with_mut_repo(self, |mut_repo| Ok(local_tag(mut_repo.view(), name)))
    }

    /// All local tags as currently seen within this transaction.
    fn tags(&self) -> PyResult<Vec<PyTag>> {
        with_mut_repo(self, |mut_repo| Ok(local_tags(mut_repo.view())))
    }

    /// Rebase descendants after rewrites. Call this before `commit()`.
    ///
    /// `delete_abandoned_bookmarks` controls what happens to bookmarks
    /// pointing at *abandoned* commits (only recorded via
    /// `abandon_commit()`/`edit()`-style operations): `false` (the
    /// jj_lib default) moves them to the abandoned commit's parents,
    /// `true` deletes them -- matching the real CLI's `jj abandon`
    /// default (`--retain-bookmarks` opts back into moving). Rewritten
    /// (non-abandoned) commits always track their successors regardless.
    ///
    /// Commits in `immutable()` stay as they are, and so do their
    /// descendants, as in jj: a fetch can move an immutable commit, and
    /// its immutable descendants must not follow.
    #[pyo3(signature = (*, delete_abandoned_bookmarks=false))]
    fn rebase_descendants(&self, delete_abandoned_bookmarks: bool) -> PyResult<usize> {
        let settings = PyUserSettings(self.settings.clone(), Vec::new(), None);
        with_tx(self, |tx| {
            let immutable = crate::rewrite::immutable_or_none(
                tx.base_repo().as_ref(),
                &self.workspace_root,
                &self.workspace_name,
                &settings,
            )?;
            let mut_repo = tx.repo_mut();
            let options = jj_lib::rewrite::RebaseOptions {
                rewrite_refs: jj_lib::rewrite::RewriteRefsOptions {
                    delete_abandoned_bookmarks,
                },
                ..Default::default()
            };
            let num_rebased = std::cell::Cell::new(0usize);
            pollster::block_on(mut_repo.rebase_descendants_with_options(
                &immutable,
                &options,
                |_, _| num_rebased.set(num_rebased.get() + 1),
            ))
            .map_err(map_transaction_err)?;
            Ok(num_rebased.into_inner())
        })
    }

    /// Move descendants down after a rewrite without replaying their
    /// diffs. Call this instead of `rebase_descendants()`, before
    /// `commit()`.
    ///
    /// `rebase_descendants()` keeps each descendant's diff against its
    /// parent, so a change to an ancestor's content reaches every
    /// descendant. This keeps each descendant's *content* instead: only
    /// the parent pointer moves, and the trees stay exactly as they
    /// were. `jj restore --restore-descendants` and `jj diffedit
    /// --restore-descendants` are the two commands that ask for it.
    ///
    /// Returns how many descendants moved.
    fn reparent_descendants(&self) -> PyResult<usize> {
        with_mut_repo(self, |mut_repo| {
            pollster::block_on(mut_repo.reparent_descendants()).map_err(map_transaction_err)
        })
    }

    /// `jj abandon --restore-descendants`: abandon `targets` and move
    /// their descendants down with their content untouched. Returns how
    /// many descendants moved. See
    /// `pyjj_bindings.rewrite::abandon_restoring_descendants`.
    #[pyo3(signature = (targets, *, delete_abandoned_bookmarks=false))]
    fn abandon_restoring_descendants(
        &self,
        targets: Vec<PyCommitId>,
        delete_abandoned_bookmarks: bool,
    ) -> PyResult<usize> {
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::abandon_restoring_descendants(
                mut_repo,
                targets,
                delete_abandoned_bookmarks,
            )
        })
    }

    /// `jj git import` equivalent: reflect changes from the underlying
    /// (colocated) Git repo into this transaction's view.
    fn git_import_refs(&self) -> PyResult<crate::git::PyGitImportStats> {
        let settings = PyUserSettings(self.settings.clone(), Vec::new(), None);
        with_mut_repo(self, |mut_repo| {
            crate::git::import_refs(mut_repo, &settings)
        })
    }

    /// Make the commit the backing Git repository has checked out visible,
    /// and return it. `None` when its `HEAD` is unborn.
    fn git_import_head_commit(&self) -> PyResult<Option<crate::commit::PyCommit>> {
        with_mut_repo(self, crate::git::import_head_commit)
    }

    /// `jj git export` equivalent: reflect bookmark/tag changes made in this
    /// transaction into the underlying (colocated) Git repo's refs.
    fn git_export_refs(&self) -> PyResult<crate::git::PyGitExportStats> {
        with_mut_repo(self, crate::git::export_refs)
    }

    /// Point the colocated Git repo's `HEAD` at the first parent of
    /// `workspace_name`'s working-copy commit. jj does this on every
    /// transaction it finishes in a colocated repo, just before it
    /// exports refs, and it keeps `HEAD` one step behind `@` because `@`
    /// is the commit being written rather than a checked-out one. Does
    /// nothing when the workspace has no working-copy commit here.
    /// Returns why HEAD stays where it is when git moved it meanwhile; the
    /// next snapshot imports that HEAD.
    fn git_reset_head(
        &self,
        workspace_name: &str,
        workspace_root: std::path::PathBuf,
    ) -> PyResult<Option<String>> {
        with_mut_repo(self, |mut_repo| {
            crate::git::reset_head(mut_repo, workspace_name, &workspace_root)
        })
    }

    /// Forget the Git HEAD recorded for `workspace_name`, as `jj git
    /// colocation disable` does. Touches no Git repository.
    fn clear_git_head(&self, workspace_name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            mut_repo.set_git_head_target(
                &jj_lib::ref_name::WorkspaceNameBuf::from(workspace_name),
                jj_lib::op_store::RefTarget::absent(),
            );
            Ok(())
        })
    }

    /// Whether this transaction changed the view or wrote a commit.
    fn has_changes(&self) -> PyResult<bool> {
        with_mut_repo(self, |mut_repo| Ok(mut_repo.has_changes()))
    }

    /// Names of all configured Git remotes.
    fn git_remotes(&self) -> PyResult<Vec<String>> {
        with_mut_repo(self, |mut_repo| crate::git::list_remotes(mut_repo.store()))
    }

    /// `jj git remote add` equivalent.
    #[pyo3(signature = (name, url, push_url=None))]
    fn git_add_remote(&self, name: &str, url: &str, push_url: Option<&str>) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::add_remote(mut_repo, name, url, push_url)
        })
    }

    /// `jj git remote remove` equivalent.
    fn git_remove_remote(&self, name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| crate::git::remove_remote(mut_repo, name))
    }

    /// `jj git remote rename` equivalent.
    fn git_rename_remote(&self, old_name: &str, new_name: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::rename_remote(mut_repo, old_name, new_name)
        })
    }

    /// `jj git remote set-url` equivalent.
    #[pyo3(signature = (name, url=None, push_url=None))]
    fn git_set_remote_urls(
        &self,
        name: &str,
        url: Option<&str>,
        push_url: Option<&str>,
    ) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::set_remote_urls(mut_repo.store(), name, url, push_url)
        })
    }

    /// `jj bookmark track` equivalent for a remote bookmark.
    fn git_track_remote_bookmark(&self, remote: &str, bookmark: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::track_remote_bookmark(mut_repo, remote, bookmark)
        })
    }

    /// Track the new bookmark `name` on each remote whose
    /// `auto-track-bookmarks` or `auto-track-created-bookmarks` matches
    /// it. Returns the remotes that already had a bookmark of that name.
    fn auto_track_new_bookmark(
        &self,
        settings: &PyUserSettings,
        name: &str,
    ) -> PyResult<Vec<String>> {
        with_mut_repo(self, |mut_repo| {
            crate::git::auto_track_new_bookmark(mut_repo, settings, name)
        })
    }

    /// `jj bookmark untrack` equivalent for a remote bookmark.
    fn git_untrack_remote_bookmark(&self, remote: &str, bookmark: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::untrack_remote_bookmark(mut_repo, remote, bookmark);
            Ok(())
        })
    }

    /// `jj tag track` equivalent for a remote tag.
    fn git_track_remote_tag(&self, remote: &str, tag: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::track_remote_tag(mut_repo, remote, tag)
        })
    }

    /// `jj tag untrack` equivalent for a remote tag.
    fn git_untrack_remote_tag(&self, remote: &str, tag: &str) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::git::untrack_remote_tag(mut_repo, remote, tag);
            Ok(())
        })
    }

    /// `jj git fetch` equivalent: fetches from each of `remotes` (as a
    /// `git fetch` subprocess) and imports what they brought.
    ///
    /// `branches` and `tags` are name patterns -- `*` globs, every other
    /// character is itself. `tracked` asks for only the bookmarks and
    /// tags this repository already tracks. Naming none of the three
    /// fetches what the remote's Git refspec says, plus every tag the
    /// fetched commits reach.
    ///
    /// `on_message` gets what git and the remote say meanwhile, a line
    /// at a time, with its line end.
    #[pyo3(signature = (settings, remotes, branches=None, tags=None, *, tracked=false, on_message: "collections.abc.Callable[[str, str], object] | None"=None))]
    #[allow(clippy::too_many_arguments)]
    fn git_fetch(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        remotes: Vec<String>,
        branches: Option<Vec<String>>,
        tags: Option<Vec<String>>,
        tracked: bool,
        on_message: Option<Py<PyAny>>,
    ) -> PyResult<crate::git::PyGitImportStats> {
        with_mut_repo_detached(py, self, |mut_repo| {
            let callback = crate::git::Sideband(on_message);
            crate::git::fetch(mut_repo, settings, &remotes, branches, tags, tracked, callback)
        })
    }

    /// Fetches *all* branches and tags from `remote` (unlike `git_fetch()`,
    /// which only fetches the named bookmarks and no tags) -- the fetch
    /// step behind `Workspace.clone_git()`. Returns the same stats shape
    /// as `git_fetch()`, plus `default_branch` (`Optional[str]`, the
    /// remote's default branch name if discoverable).
    fn git_fetch_all(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        remote: &str,
    ) -> PyResult<crate::git::PyGitImportStats> {
        with_mut_repo_detached(py, self, |mut_repo| {
            crate::git::fetch_all(mut_repo, settings, remote)
        })
    }

    /// `jj squash` equivalent: moves `source`'s changes (optionally
    /// restricted to whole `paths`, and/or to specific `hunks` -- a
    /// `{path: [hunk_index, ...]}` map, indices from
    /// `pyjj_bindings.diff_hunks(before, after)`) into `destination`.
    /// Returns `None` if there's nothing to squash. See
    /// `pyjj_bindings.rewrite.squash` docs.
    #[pyo3(signature = (source, destination, paths=None, hunks=None, *, keep_emptied=false))]
    fn squash(
        slf: &Bound<'_, Self>,
        source: &PyCommit,
        destination: &PyCommit,
        paths: Option<crate::rewrite::PathSpec>,
        hunks: Option<std::collections::HashMap<String, Vec<usize>>>,
        keep_emptied: bool,
    ) -> PyResult<Option<PyCommitBuilder>> {
        PyCommitBuilder::bind_squash(slf, |mut_repo| {
            crate::rewrite::squash(mut_repo, source, destination, paths, hunks, keep_emptied)
        })
    }

    /// The merge of `commit`'s parents, which its own changes are counted
    /// against. `commit` may be one this transaction wrote.
    fn parent_tree(&self, commit: &PyCommit) -> PyResult<crate::tree::PyMergedTree> {
        with_mut_repo(self, |mut_repo| {
            pollster::block_on(async {
                Ok(crate::tree::PyMergedTree::labelled(
                    commit.inner.parent_tree(mut_repo.index()).await?,
                    commit.inner.parents_conflict_label().await?,
                ))
            })
            .map_err(|err: jj_lib::backend::BackendError| crate::errors::map_backend_err(err))
        })
    }

    /// `jj squash --from A --from B --into C`: move changes of several
    /// commits at once. Each source comes with the tree that holds the
    /// changes selected from it, against its parents: a
    /// `MergedTree.restored()`, or what a diff editor left.
    #[pyo3(signature = (sources, destination, *, keep_emptied=false))]
    fn squash_selected(
        slf: &Bound<'_, Self>,
        sources: Vec<(PyCommit, crate::tree::PyMergedTree)>,
        destination: &PyCommit,
        keep_emptied: bool,
    ) -> PyResult<Option<PyCommitBuilder>> {
        PyCommitBuilder::bind_squash(slf, |mut_repo| {
            crate::rewrite::squash_selected(mut_repo, sources, destination, keep_emptied)
        })
    }

    /// `jj split` equivalent, first half: a `CommitBuilder` for the changes
    /// matched by whole `paths` and/or specific `hunks` (a
    /// `{path: [hunk_index, ...]}` map, indices from
    /// `pyjj_bindings.diff_hunks(before, after)`). Write this, then pass
    /// the result to `split_remainder()`.
    #[pyo3(signature = (target, paths=None, hunks=None))]
    fn split_selected(
        slf: &Bound<'_, Self>,
        target: &PyCommit,
        paths: Option<crate::rewrite::PathSpec>,
        hunks: Option<std::collections::HashMap<String, Vec<usize>>>,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::split_selected(mut_repo, target, paths, hunks)
        })
    }

    /// Rewrite `commit` with per-path content overrides on top of its own
    /// tree (`diffedit`'s model; `None` removes a path).
    #[pyo3(signature = (commit, selections: "dict[str, bytes | None]"))]
    fn edit_commit_tree(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        selections: std::collections::HashMap<String, Option<Vec<u8>>>,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::edit_commit_tree(mut_repo, commit, selections)
        })
    }

    /// `jj split` equivalent, second half: a `CommitBuilder` for `target`'s
    /// remaining changes, as a child of `first`.
    ///
    /// `new_change_id=False` keeps `target`'s change id on the remainder,
    /// which is what `jj split --onto/-A/-B` does -- there the selected
    /// half moves away and the remainder stays put. See
    /// `pyjj_bindings.rewrite::split_remainder`.
    #[pyo3(signature = (target, first, *, new_change_id=true))]
    fn split_remainder(
        slf: &Bound<'_, Self>,
        target: &PyCommit,
        first: &PyCommit,
        new_change_id: bool,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::split_remainder(mut_repo, target, first, new_change_id)
        })
    }

    /// `jj split --parallel` equivalent, second half: the remaining
    /// changes as a *sibling* of `first` rather than its child.
    fn split_remainder_parallel(
        slf: &Bound<'_, Self>,
        target: &PyCommit,
        first: &PyCommit,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::split_remainder_parallel(mut_repo, target, first)
        })
    }

    /// Applies edited conflict-marker text back onto `commit`'s tree at
    /// `path`, returning a `CommitBuilder` for the rewritten commit. See
    /// `Commit.materialize_conflict()` and
    /// `pyjj_bindings.conflicts.resolve_conflict` docs.
    fn resolve_conflict(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        path: &str,
        content: &[u8],
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::conflicts::resolve_conflict(mut_repo, commit, path, content)
        })
    }

    /// Multi-path variant of `resolve_conflict`: resolves every entry of
    /// `{path: edited marker text}` in ONE tree rewrite (single
    /// committer-timestamp bump), like real `jj resolve` applying all its
    /// merge-tool results to one tree. Raises `JjError` if any path isn't
    /// a resolvable file conflict.
    #[pyo3(signature = (commit, selections: "dict[str, bytes]"))]
    fn resolve_conflicts(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        selections: std::collections::HashMap<String, Vec<u8>>,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::conflicts::resolve_conflicts(mut_repo, commit, selections)
        })
    }

    /// Pick one side of each conflicted file, like `jj resolve --tool
    /// :ours` (side 0) / `:theirs` (side 1). The chosen side's `FileId`
    /// is kept verbatim. Raises `JjError` unless every path is a
    /// resolvable two-sided plain-file conflict.
    #[pyo3(signature = (commit, paths, side: "typing.Literal[0, 1]"))]
    fn pick_conflict_sides(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        paths: Vec<String>,
        side: usize,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::conflicts::pick_conflict_sides(mut_repo, commit, paths, side)
        })
    }

    /// `jj revert -r <commit> -d <new_parent_ids>` equivalent: reverses
    /// `commit`'s own changes and applies that reverse on top of
    /// `new_parent_ids`. Returns a `CommitBuilder` -- caller sets a
    /// description and `write()`s it. See `pyjj_bindings.revert.revert_commit`
    /// docs for chaining multiple reverts and for descendant-rebasing notes.
    fn revert_commit(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        new_parent_ids: Vec<PyCommitId>,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::revert::revert_commit(mut_repo, commit, new_parent_ids)
        })
    }

    /// `jj duplicate` equivalent: creates copies of `commits` (same tree/
    /// description/author, fresh change ids) onto their own original
    /// parents, leaving the originals untouched. See
    /// `pyjj_bindings.rewrite.duplicate` docs for the ordering requirement
    /// when duplicating more than one commit at once. Already written and
    /// committed within this transaction -- no `CommitBuilder` step needed.
    fn duplicate(&self, commits: Vec<PyCommit>) -> PyResult<Vec<PyCommit>> {
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::duplicate(mut_repo, commits)
        })
    }

    /// `jj file chmod (executable|normal) <path>` equivalent: flips the
    /// executable bit of the regular file at `path` in `commit`'s tree.
    /// Returns a `CommitBuilder` -- caller `write()`s it and calls
    /// `rebase_descendants()` if `commit` has descendants.
    fn set_executable(
        slf: &Bound<'_, Self>,
        commit: &PyCommit,
        path: &str,
        executable: bool,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::set_executable(mut_repo, commit, path, executable)
        })
    }

    /// `jj restore [paths] --from <src> --into <dest>` equivalent. Overwrites
    /// `paths` (or everything) in `into_commit`'s tree with content from
    /// `from_commit`, leaving `from_commit` untouched. Returns a
    /// `CommitBuilder` -- caller `write()`s it and calls
    /// `rebase_descendants()` if `into_commit` has descendants.
    #[pyo3(signature = (from_commit, into_commit, paths=None))]
    fn restore(
        slf: &Bound<'_, Self>,
        from_commit: Option<&PyCommit>,
        into_commit: &PyCommit,
        paths: Option<crate::rewrite::PathSpec>,
    ) -> PyResult<PyCommitBuilder> {
        PyCommitBuilder::bind(slf, |mut_repo| {
            crate::rewrite::restore(mut_repo, from_commit, into_commit, paths)
        })
    }

    /// `jj absorb` equivalent: splits `source_commit`'s changes and moves
    /// each hunk into the closest ancestor (among `destinations`, a revset
    /// expression defaulting to `"mutable()"` like the CLI) where those
    /// lines were last modified. `source_commit` is abandoned if
    /// everything was absorbed and it has no description. Returns an
    /// `AbsorbStats` (`.source`, `.destinations`, `.num_rebased`).
    /// `rebase_descendants()` is still required before `commit()`, same as
    /// every other rewrite here -- `MutableRepo::transform_descendants`
    /// (which this wraps) already rebases the specific commits it visits
    /// internally, but still leaves a pending-rewrite record that
    /// `Transaction::commit()` asserts must be cleared first (verified
    /// empirically: omitting it panics with "Descendants have not been
    /// rebased after the last rewrites", same assertion every other
    /// rewrite-registering call here is subject to).
    #[pyo3(signature = (settings, source_commit, destinations=None, paths=None, *,
                        check_immutable=false, selected=None))]
    #[allow(clippy::too_many_arguments)]
    fn absorb(
        &self,
        settings: &PyUserSettings,
        source_commit: &PyCommit,
        destinations: Option<&str>,
        paths: Option<crate::rewrite::PathSpec>,
        check_immutable: bool,
        selected: Option<crate::tree::PyMergedTree>,
    ) -> PyResult<crate::absorb::PyAbsorbStats> {
        with_mut_repo(self, |mut_repo| {
            crate::absorb::absorb(
                self,
                mut_repo,
                settings,
                source_commit,
                destinations.unwrap_or("mutable()"),
                paths,
                check_immutable,
                selected,
            )
        })
    }

    /// `jj converge`'s write half: record `author`/`description`/`parents`/
    /// `tree` (all solved -- see `TruncatedEvolutionGraph.converge()`) as
    /// a new commit carrying `change_id` that supersedes `divergent_ids`,
    /// rebasing descendants onto it. Returns the solution commit and the
    /// number of rebased descendants. `rebase_descendants()` is still
    /// required before `commit()`, same as every other rewrite here.
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (author, description, parents, tree, change_id, divergent_ids))]
    fn apply_converge_solution(
        &self,
        author: PySignature,
        description: String,
        parents: Vec<PyCommitId>,
        tree: &crate::converge::PyConvergeTree,
        change_id: &PyChangeId,
        divergent_ids: Vec<PyCommitId>,
    ) -> PyResult<(PyCommit, usize)> {
        with_mut_repo(self, |mut_repo| {
            crate::converge::apply_converge_solution(
                self,
                mut_repo,
                author,
                description,
                parents,
                tree,
                change_id,
                divergent_ids,
            )
        })
    }

    /// `jj fix`'s enumeration half: resolves `revset` (default
    /// `"reachable(@, mutable())"`, jj's own `revsets.fix` default) and its
    /// descendants, and returns the deduplicated `FileToFix`s (path +
    /// current content) that might need fixing, restricted to `paths` if
    /// given. Doesn't itself change anything -- run each file's `content`
    /// through whatever external tool you want in Python (e.g. via
    /// `subprocess`), then pass the results to `fix_apply()`. This
    /// data-in/data-out split is the same idiom `diff_hunks()` +
    /// `squash(hunks=...)` uses for interactive hunk selection, and
    /// `Commit.materialize_conflict()` + `Transaction.resolve_conflict()`
    /// use for external merge tools -- none of them need a Python callback
    /// into a Rust trait; jj_lib's `FileFixer` trait exists so the *CLI* can
    /// plug in `ParallelFileFixer` (which spawns formatter/linter
    /// subprocesses itself, see `cli/src/commands/fix.rs`), but the trait
    /// itself is satisfied here by a plain Rust closure over
    /// already-computed data, not by calling back into Python.
    #[pyo3(signature = (settings, revset=None, paths=None, *, include_unchanged_files=false, check_immutable=false))]
    fn fix_enumerate(
        &self,
        settings: &PyUserSettings,
        revset: Option<&str>,
        paths: Option<crate::rewrite::PathSpec>,
        include_unchanged_files: bool,
        check_immutable: bool,
    ) -> PyResult<Vec<crate::fix::PyFileToFix>> {
        with_mut_repo(self, |mut_repo| {
            crate::fix::fix_enumerate(
                self,
                mut_repo,
                settings,
                revset,
                paths,
                include_unchanged_files,
                check_immutable,
            )
        })
    }

    /// `jj fix`'s apply half: same `revset`/`paths` selection as
    /// `fix_enumerate()`, but applies a `{FileToFix.key: new_content}`
    /// mapping instead of recomputing anything -- rewriting each affected
    /// commit and propagating the fix to its descendants so it isn't lost,
    /// same rule real `jj fix` follows. A file whose key is missing from
    /// `fixes` is left unchanged. Still needs `rebase_descendants()` before
    /// `commit()`, same as every other rewrite here.
    #[pyo3(signature = (settings, fixes: "dict[str, bytes]", revset=None, paths=None, *, include_unchanged_files=false))]
    fn fix_apply(
        &self,
        settings: &PyUserSettings,
        fixes: std::collections::HashMap<String, Vec<u8>>,
        revset: Option<&str>,
        paths: Option<crate::rewrite::PathSpec>,
        include_unchanged_files: bool,
    ) -> PyResult<crate::fix::PyFixSummary> {
        with_mut_repo(self, |mut_repo| {
            crate::fix::fix_apply(
                self,
                mut_repo,
                settings,
                revset,
                paths,
                fixes,
                include_unchanged_files,
            )
        })
    }

    /// `jj`'s `check_rewritable`: raise if any of `commits` is
    /// immutable, i.e. inside whatever `immutable()` resolves to. In a
    /// repository with no remote that is the root commit alone; with a
    /// pushed trunk or a tag it covers real shared history. Call it
    /// before rewriting, the way `jj` does. See
    /// `pyjj_bindings.rewrite::check_rewritable`.
    fn check_rewritable(
        &self,
        settings: &PyUserSettings,
        commits: Vec<PyCommitId>,
    ) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::check_rewritable(
                mut_repo,
                self.workspace_root(),
                self.workspace_name(),
                settings,
                commits.into_iter().map(|id| id.0).collect(),
            )
        })
    }

    /// Evaluate a revset against the transaction's own repo, so it sees
    /// what the transaction has written so far. `ReadonlyRepo.revset()`
    /// answers from the state the transaction started from, which is a
    /// different question once commits have been rewritten inside it.
    ///
    /// Returns `CommitId`s rather than `Commit`s: a commit written inside
    /// a transaction has no `ReadonlyRepo` to hang off yet.
    fn revset(&self, settings: &PyUserSettings, revision: &str) -> PyResult<Vec<PyCommitId>> {
        with_mut_repo(self, |mut_repo| {
            crate::revset::evaluate_revset_mut(
                mut_repo,
                self.workspace_root(),
                self.workspace_name(),
                settings,
                revision,
            )
        })
    }

    /// `jj abandon <rev>` equivalent: removes `commit` from history. Any
    /// descendants (and a working-copy commit pointing at it) get rebased
    /// onto its parents -- but only once `rebase_descendants()` is called
    /// afterward, same as every other rewrite here.
    fn abandon_commit(&self, commit: &PyCommit) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| crate::rewrite::abandon(mut_repo, commit))
    }

    /// `jj run`'s rewrite half: put each command's resulting tree onto
    /// its commit and carry the change into the descendants.
    ///
    /// `targets` is the revset `jj run` was given. `new_trees` maps a
    /// target's commit id (hex) to the tree its command produced; a
    /// target whose command changed nothing is simply absent.
    ///
    /// `restore_descendants` picks between propagating the diff (the
    /// default: a rewritten commit gets the merge of command result,
    /// original tree and rebased tree, and outside descendants are
    /// rebased) and keeping the content (the command result verbatim,
    /// with outside descendants reparented so their trees do not move).
    ///
    /// Returns `(rewritten, reparented)`. Still needs
    /// `rebase_descendants()` before `commit()`, same as every other
    /// rewrite here.
    #[pyo3(signature = (targets, new_trees, *, restore_descendants=false))]
    fn run_rewrite(
        &self,
        targets: Vec<PyCommitId>,
        new_trees: std::collections::HashMap<String, crate::ids::PyTreeId>,
        restore_descendants: bool,
    ) -> PyResult<(u32, u32)> {
        with_mut_repo(self, |mut_repo| {
            crate::run::run_rewrite(mut_repo, targets, new_trees, restore_descendants)
        })
    }

    /// Rewrite the signature of each of `targets`, and put their
    /// descendants onto the new commits with their trees unchanged. `key`
    /// signs with that key in place of `signing.key`.
    #[pyo3(signature = (targets, behavior: "typing.Literal['drop', 'keep', 'own', 'force']", key=None))]
    fn rewrite_signatures(
        &self,
        targets: Vec<PyCommitId>,
        behavior: &str,
        key: Option<String>,
    ) -> PyResult<crate::rewrite::PyRewrittenSignatures> {
        let behavior = sign_behavior(behavior)?;
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::rewrite_signatures(mut_repo, targets, behavior, key)
        })
    }

    /// `jj rebase -r <rev> -d <dest>` equivalent for a single commit --
    /// `commit`'s own descendants are *not* moved along; call
    /// `rebase_descendants()` afterward for that (matching every other
    /// rewrite in this API). Already written -- no `CommitBuilder` step.
    fn rebase(&self, commit: &PyCommit, new_parents: Vec<PyCommitId>) -> PyResult<PyCommit> {
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::rebase(mut_repo, commit, new_parents)
        })
    }

    /// `jj rebase` equivalent covering every destination mode (`-r`/`-s`,
    /// `-d`/`-A`/`-B`) in one call. See `pyjj_bindings.rewrite.move_commits`
    /// docs for exactly what each argument means and the mutual-exclusion
    /// rule between `target_commit_ids`/`target_root_ids`. Already rebases
    /// the target's descendants -- call `rebase_descendants()` afterward
    /// only for other pending rewrites in this transaction, same as
    /// everywhere else in this API.
    #[pyo3(signature = (*, target_commit_ids, target_root_ids, new_parent_ids, new_child_ids,
                        skip_emptied=false, keep_divergent=true, simplify_parents=false))]
    fn move_commits(
        &self,
        target_commit_ids: Vec<PyCommitId>,
        target_root_ids: Vec<PyCommitId>,
        new_parent_ids: Vec<PyCommitId>,
        new_child_ids: Vec<PyCommitId>,
        skip_emptied: bool,
        keep_divergent: bool,
        simplify_parents: bool,
    ) -> PyResult<crate::rewrite::PyMoveCommitsStats> {
        with_mut_repo(self, |mut_repo| {
            crate::rewrite::move_commits(
                mut_repo,
                target_commit_ids,
                target_root_ids,
                new_parent_ids,
                new_child_ids,
                skip_emptied,
                keep_divergent,
                simplify_parents,
            )
        })
    }

    /// `jj op restore <target_op>` equivalent. `what` defaults to
    /// restoring everything (`["repo", "remote_tracking"]`); pass a subset
    /// to restore only part of the view. Does not commit -- call
    /// `.commit(description)` afterward.
    #[pyo3(signature = (target_op, what: "typing.Sequence[typing.Literal['repo', 'remote_tracking']] | None" = None))]
    fn restore_operation(
        &self,
        target_op: &crate::operation::PyOperation,
        what: Option<Vec<String>>,
    ) -> PyResult<()> {
        with_mut_repo(self, |mut_repo| {
            crate::oplog::restore_operation(mut_repo, target_op, what)
        })
    }

    /// `jj op revert <operation>`: merge one operation's effect back out,
    /// keeping everything that happened after it. Returns the description
    /// for `commit()`. See `pyjj_bindings.oplog::revert_operation`.
    #[pyo3(signature = (target_op, what: "typing.Sequence[typing.Literal['repo', 'remote_tracking']] | None" = None))]
    fn revert_operation(
        &self,
        target_op: &crate::operation::PyOperation,
        what: Option<Vec<String>>,
    ) -> PyResult<String> {
        with_mut_repo(self, |mut_repo| {
            crate::oplog::revert_operation(mut_repo, target_op, what)
        })
    }

    /// `jj undo` equivalent. Returns `(undone_op, restored_to_op,
    /// description)` -- pass `description` unchanged to `.commit()`
    /// afterward (it's not just a message, it's how future `undo()`/
    /// `redo()` calls recognize the undo-stack -- see the Rust docs on
    /// `pyjj_bindings.oplog.undo`). Does not commit on its own.
    ///
    /// Since jj 0.46 undoing an operation performed in another
    /// workspace is refused unless `allow_cross_workspace` is given;
    /// `workspace_name` defaults to this transaction's workspace.
    #[pyo3(signature = (workspace_name=None, *, allow_cross_workspace=false))]
    fn undo(
        &self,
        workspace_name: Option<String>,
        allow_cross_workspace: bool,
    ) -> PyResult<(
        crate::operation::PyOperation,
        crate::operation::PyOperation,
        String,
    )> {
        with_mut_repo(self, |mut_repo| {
            let workspace_name =
                workspace_name.unwrap_or_else(|| self.workspace_name.as_str().to_owned());
            crate::oplog::undo(
                mut_repo,
                Some(workspace_name.as_str()),
                allow_cross_workspace,
            )
        })
    }

    /// `jj redo` equivalent, the complement of `undo()`. Same return shape
    /// and description-handling as `undo()`, same cross-workspace rule
    /// (`--allow-cross-workspace`).
    #[pyo3(signature = (workspace_name=None, *, allow_cross_workspace=false))]
    fn redo(
        &self,
        workspace_name: Option<String>,
        allow_cross_workspace: bool,
    ) -> PyResult<(
        crate::operation::PyOperation,
        crate::operation::PyOperation,
        String,
    )> {
        with_mut_repo(self, |mut_repo| {
            let workspace_name =
                workspace_name.unwrap_or_else(|| self.workspace_name.as_str().to_owned());
            crate::oplog::redo(
                mut_repo,
                Some(workspace_name.as_str()),
                allow_cross_workspace,
            )
        })
    }

    /// `jj git push`: push the given bookmark updates in one go.
    ///
    /// `updates` is `(name, before, after)` a bookmark, with `None`
    /// standing for an absent ref on either side, and `tags` the same for
    /// tags. `push_options` is `jj git push -o`, and `on_message` as in
    /// `git_fetch`.
    #[pyo3(signature = (settings, remote, updates, push_options=Vec::new(), *, tags=Vec::new(), on_message: "collections.abc.Callable[[str, str], object] | None"=None))]
    fn git_push_updates(
        &self,
        py: Python<'_>,
        settings: &PyUserSettings,
        remote: &str,
        updates: Vec<crate::git::RefUpdate>,
        push_options: Vec<String>,
        tags: Vec<crate::git::RefUpdate>,
        on_message: Option<Py<PyAny>>,
    ) -> PyResult<crate::git::PyGitPushStats> {
        with_mut_repo_detached(py, self, |mut_repo| {
            let callback = crate::git::Sideband(on_message);
            crate::git::push_updates(
                mut_repo,
                settings,
                remote,
                updates,
                tags,
                push_options,
                callback,
            )
        })
    }

    /// Record one `key: value` on the operation this transaction will
    /// become. jj uses `args` for the command line that started it.
    fn set_attribute(&self, key: String, value: String) -> PyResult<()> {
        with_tx(self, |tx| {
            tx.set_attribute(key, value);
            Ok(())
        })
    }

    /// Commit this transaction and publish the operation.
    ///
    /// With `integrate=False` the operation is written but left out of the
    /// operation log, as `jj --no-integrate-operation` does. The result is
    /// the repo at that operation, and `Workspace.op_integrate()` adds it.
    ///
    /// Raises `TransactionError` and leaves the transaction open when a
    /// rewrite still has descendants to rebase: jj_lib asserts on that,
    /// and the panic would lose the transaction.
    #[pyo3(signature = (description, *, integrate=true))]
    fn commit(&self, description: String, integrate: bool) -> PyResult<PyReadonlyRepo> {
        with_tx(self, |tx| {
            if tx.repo().has_rewrites() {
                return Err(crate::errors::TransactionError::new_err(
                    "Rewritten commits have descendants that are not rebased; \
                     call rebase_descendants() before commit()",
                ));
            }
            Ok(())
        })?;
        let tx = self
            .inner
            .borrow_mut()
            .take()
            .ok_or_else(transaction_finished)?;
        let repo = commit_tx(tx, description, integrate)?;
        Ok(PyReadonlyRepo {
            inner: repo,
            workspace_root: self.workspace_root.clone(),
            workspace_name: self.workspace_name.clone(),
        })
    }

    /// The repository the transaction started from, without its writes.
    fn base_repo(&self) -> PyResult<PyReadonlyRepo> {
        with_tx(self, |tx| {
            Ok(PyReadonlyRepo {
                inner: tx.base_repo().clone(),
                workspace_root: self.workspace_root.clone(),
                workspace_name: self.workspace_name.clone(),
            })
        })
    }

    fn __repr__(&self) -> String {
        if self.inner.borrow().is_some() {
            "Transaction(open)".into()
        } else {
            "Transaction(consumed)".into()
        }
    }
}

// ── CommitBuilder ───────────────────────────────────────────────────────────

/// Builder for creating or rewriting commits.
///
/// Obtained from `Transaction.new_commit()` or `Transaction.rewrite_commit()`.
/// Call `write()` to finalize, or `abandon()` to abandon the old commit.
///
/// Holds the transaction it came from, not a borrow of its repo: jj_lib's
/// `CommitBuilder<'repo>` borrows the `MutableRepo`, which `commit()` frees.
fn sign_behavior(name: &str) -> PyResult<jj_lib::settings::SignBehavior> {
    use jj_lib::settings::SignBehavior;
    match name {
        "drop" => Ok(SignBehavior::Drop),
        "keep" => Ok(SignBehavior::Keep),
        "own" => Ok(SignBehavior::Own),
        "force" => Ok(SignBehavior::Force),
        _ => Err(crate::errors::JjError::new_err(format!(
            "unknown sign behavior: {name}"
        ))),
    }
}

#[pyclass(name = "CommitBuilder", unsendable)]
pub struct PyCommitBuilder {
    inner: Option<DetachedCommitBuilder>,
    tx: Py<PyTransaction>,
    abandoned: Vec<crate::ids::PyCommitId>,
}

impl PyCommitBuilder {
    pub(crate) fn bind<F>(tx: &Bound<'_, PyTransaction>, f: F) -> PyResult<Self>
    where
        F: FnOnce(&mut MutableRepo) -> PyResult<DetachedCommitBuilder>,
    {
        let builder = with_mut_repo(&tx.borrow(), f)?;
        Ok(Self {
            inner: Some(builder),
            tx: tx.clone().unbind(),
            abandoned: Vec::new(),
        })
    }

    fn bind_squash<F>(tx: &Bound<'_, PyTransaction>, f: F) -> PyResult<Option<Self>>
    where
        F: FnOnce(&mut MutableRepo) -> PyResult<Option<crate::rewrite::Squashed>>,
    {
        let squashed = with_mut_repo(&tx.borrow(), f)?;
        Ok(squashed.map(|(builder, abandoned)| Self {
            inner: Some(builder),
            tx: tx.clone().unbind(),
            abandoned: abandoned.into_iter().map(Into::into).collect(),
        }))
    }

    fn builder(&self) -> PyResult<&DetachedCommitBuilder> {
        self.inner.as_ref().ok_or_else(builder_consumed)
    }

    fn builder_mut(&mut self) -> PyResult<&mut DetachedCommitBuilder> {
        self.inner.as_mut().ok_or_else(builder_consumed)
    }
}

fn builder_consumed() -> PyErr {
    crate::errors::TransactionError::new_err("CommitBuilder already consumed")
}

#[pymethods]
impl PyCommitBuilder {
    /// The source commits a squash emptied and abandoned; empty for any
    /// other builder. jj combines descriptions only from these: a
    /// source that keeps changes keeps its own description.
    #[getter]
    fn abandoned_sources(&self) -> Vec<crate::ids::PyCommitId> {
        self.abandoned.clone()
    }

    fn set_tree<'a>(
        mut slf: PyRefMut<'a, Self>,
        tree: &crate::tree::PyMergedTree,
    ) -> PyResult<PyRefMut<'a, Self>> {
        slf.builder_mut()?.set_tree(tree.inner().clone());
        Ok(slf)
    }

    fn set_description(
        mut slf: PyRefMut<'_, Self>,
        description: String,
    ) -> PyResult<PyRefMut<'_, Self>> {
        slf.builder_mut()?.set_description(description);
        Ok(slf)
    }

    fn set_author(
        mut slf: PyRefMut<'_, Self>,
        author: PySignature,
    ) -> PyResult<PyRefMut<'_, Self>> {
        slf.builder_mut()?.set_author(author.0);
        Ok(slf)
    }

    fn set_committer(
        mut slf: PyRefMut<'_, Self>,
        committer: PySignature,
    ) -> PyResult<PyRefMut<'_, Self>> {
        slf.builder_mut()?.set_committer(committer.0);
        Ok(slf)
    }

    fn set_parents(
        mut slf: PyRefMut<'_, Self>,
        parent_ids: Vec<PyCommitId>,
    ) -> PyResult<PyRefMut<'_, Self>> {
        let ids: Vec<CommitId> = parent_ids.into_iter().map(|p| p.0).collect();
        slf.builder_mut()?.set_parents(ids);
        Ok(slf)
    }

    /// The author the commit will be written with. A rewrite of a
    /// discardable commit has already moved its timestamp to now.
    #[getter]
    fn author(&self) -> PyResult<PySignature> {
        Ok(PySignature(self.builder()?.author().clone()))
    }

    /// The committer the commit will be written with: the configured
    /// user, now.
    #[getter]
    fn committer(&self) -> PyResult<PySignature> {
        Ok(PySignature(self.builder()?.committer().clone()))
    }

    /// The description the commit will be written with.
    #[getter]
    fn description(&self) -> PyResult<String> {
        Ok(self.builder()?.description().to_owned())
    }

    /// The commits this one records as the ones it rewrites.
    fn predecessors(&self) -> PyResult<Vec<PyCommitId>> {
        Ok(self
            .builder()?
            .predecessors()
            .iter()
            .cloned()
            .map(PyCommitId)
            .collect())
    }

    /// Replace that list outright. `jj squash -A`/`-B`/`-o` uses this to
    /// drop the empty commit it created to squash into: that commit is a
    /// step nobody asked for, and an evolog that named it would read as a
    /// history the user never made.
    fn set_predecessors(
        mut slf: PyRefMut<'_, Self>,
        predecessors: Vec<PyCommitId>,
    ) -> PyResult<PyRefMut<'_, Self>> {
        let ids: Vec<CommitId> = predecessors.into_iter().map(|p| p.0).collect();
        slf.builder_mut()?.set_predecessors(ids);
        Ok(slf)
    }

    fn set_change_id<'a>(
        mut slf: PyRefMut<'a, Self>,
        change_id: &'a PyChangeId,
    ) -> PyResult<PyRefMut<'a, Self>> {
        slf.builder_mut()?.set_change_id(change_id.0.clone());
        Ok(slf)
    }

    /// Assigns a fresh, random change id instead of inheriting the source
    /// commit's (only meaningful when this builder came from
    /// `rewrite_commit()`/`split_remainder()`, which otherwise preserve it).
    fn generate_new_change_id(mut slf: PyRefMut<'_, Self>) -> PyResult<PyRefMut<'_, Self>> {
        slf.builder_mut()?.generate_new_change_id();
        Ok(slf)
    }

    /// Stops the new commit from recording the source commit as the one it
    /// rewrites. Without this, two commits built from the same
    /// `rewrite_commit()` both claim to rewrite it, and descendants and
    /// bookmarks then follow the wrong one. jj's own note applies: assign
    /// a new change id too, or the result is divergent.
    fn clear_rewrite_source(mut slf: PyRefMut<'_, Self>) -> PyResult<PyRefMut<'_, Self>> {
        slf.builder_mut()?.clear_rewrite_source();
        Ok(slf)
    }

    #[pyo3(signature = (behavior: "typing.Literal['drop', 'keep', 'own', 'force']"))]
    fn set_sign_behavior<'a>(
        mut slf: PyRefMut<'a, Self>,
        behavior: &'a str,
    ) -> Result<PyRefMut<'a, Self>, PyErr> {
        let behavior = sign_behavior(behavior)?;
        slf.builder_mut()?.set_sign_behavior(behavior);
        Ok(slf)
    }

    /// Write this commit to the repository. Returns the new [`Commit`].
    ///
    /// `repo` is optional and only recorded on the returned commit.
    ///
    /// A builder with no parents can only be a rewrite of the root
    /// commit, which has none. jj_lib asserts on that and aborts the
    /// process, so the check has to happen before the write: an
    /// assertion failure inside a native extension is a crash, not an
    /// exception Python can catch. `jj` never reaches it because its
    /// CLI refuses to rewrite immutable commits first, and the root
    /// commit is always immutable.
    #[pyo3(signature = (repo=None))]
    fn write(mut slf: PyRefMut<'_, Self>, repo: Option<&PyReadonlyRepo>) -> PyResult<PyCommit> {
        let tx = slf.tx.clone_ref(slf.py());
        let tx = tx.borrow(slf.py());
        let commit = with_mut_repo(&tx, |mut_repo| {
            let builder = slf.inner.take().ok_or_else(builder_consumed)?;
            if builder.parents().is_empty() {
                let root = mut_repo.store().root_commit_id();
                return Err(crate::errors::JjError::new_err(format!(
                    "The root commit {} is immutable",
                    &root.hex()[..12]
                )));
            }
            pollster::block_on(builder.write(mut_repo)).map_err(map_backend_err)
        })?;
        Ok(PyCommit {
            inner: commit,
            _repo: repo.map(|repo| repo.inner.clone()),
        })
    }

    /// Abandon the source commit instead of writing a new one.
    fn abandon(mut slf: PyRefMut<'_, Self>) -> PyResult<()> {
        let tx = slf.tx.clone_ref(slf.py());
        let tx = tx.borrow(slf.py());
        with_mut_repo(&tx, |mut_repo| {
            if let Some(builder) = slf.inner.take() {
                builder.abandon(mut_repo);
            }
            Ok(())
        })
    }

    fn __repr__(&self) -> String {
        if let Some(ref b) = self.inner {
            format!("CommitBuilder({})", b.change_id().reverse_hex())
        } else {
            "CommitBuilder(consumed)".into()
        }
    }
}
