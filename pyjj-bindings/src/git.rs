use std::collections::HashMap;
use std::io;

use pyo3::prelude::*;

use jj_lib::config::ConfigGetError;
use jj_lib::git::{
    self, GitFetch, GitFetchRefExpression, GitImportOptions, GitProgress, GitPushOptions,
    GitPushRefTargets, GitSidebandLineTerminator, GitSubprocessCallback,
};
use jj_lib::merge::Diff;
use jj_lib::ref_name::{RefName, RefNameBuf, RemoteName, RemoteRefSymbol};
use jj_lib::repo::{MutableRepo, Repo as _};
use jj_lib::settings::{RemoteSettings, RemoteSettingsMap};
use jj_lib::str_util::StringExpression;

use crate::commit::PyCommit;
use crate::errors::{
    map_git_export_err, map_git_fetch_err, map_git_import_err, map_git_push_err, map_py_err,
};
use crate::settings::PyUserSettings;

/// Hands what git and the remote say during a transfer to Python, as
/// `on_message("git" | "remote", text)`. `text` keeps its line end: a
/// `\r` line gets overwritten by the next one. No progress reporting.
pub struct Sideband(pub Option<Py<PyAny>>);

impl Sideband {
    fn tell(
        &self,
        source: &str,
        message: &[u8],
        term: Option<GitSidebandLineTerminator>,
    ) -> io::Result<()> {
        let Some(on_message) = &self.0 else {
            return Ok(());
        };
        let mut text = String::from_utf8_lossy(message).into_owned();
        // It's unlikely, but don't leave message without newline.
        text.push(term.map_or('\n', |term| term.as_byte().into()));
        Python::attach(|py| on_message.call1(py, (source, text)))
            .map(drop)
            .map_err(io::Error::other)
    }
}

impl GitSubprocessCallback for Sideband {
    fn needs_progress(&self) -> bool {
        false
    }

    fn progress(&mut self, _progress: &GitProgress) -> io::Result<()> {
        Ok(())
    }

    fn local_sideband(
        &mut self,
        message: &[u8],
        term: Option<GitSidebandLineTerminator>,
    ) -> io::Result<()> {
        self.tell("git", message, term)
    }

    fn remote_sideband(
        &mut self,
        message: &[u8],
        term: Option<GitSidebandLineTerminator>,
    ) -> io::Result<()> {
        self.tell("remote", message, term)
    }
}

/// `load_git_import_options` in jj's git_util.rs: `git.*` and
/// `remotes.<name>.auto-track-bookmarks`. A key `settings` did not load
/// falls back to jj's default.
fn import_options(settings: &PyUserSettings) -> PyResult<GitImportOptions> {
    let flag = |key: &'static str| match settings.0.get_bool(key) {
        Err(ConfigGetError::NotFound { .. }) => Ok(true),
        other => other.map_err(map_py_err),
    };
    let mut remote_auto_track_bookmarks = HashMap::new();
    for (name, remote) in remote_settings(settings)? {
        if let Some(text) = &remote.auto_track_bookmarks {
            let expr = remote_expression(&name, text, "auto-track-bookmarks")?;
            remote_auto_track_bookmarks.insert(name, expr.to_matcher());
        }
    }
    Ok(GitImportOptions {
        abandon_unreachable_commits: flag("git.abandon-unreachable-commits")?,
        record_synthetic_predecessors: flag("git.record-synthetic-predecessors")?,
        remote_auto_track_bookmarks,
    })
}

/// The auto-tracking half of jj's `cmd_bookmark_create`.
pub fn auto_track_new_bookmark(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    name: &str,
) -> PyResult<Vec<String>> {
    let name = RefName::new(name);
    let mut existing = Vec::new();
    for (remote, setting) in remote_settings(settings)? {
        let expressions = [
            (&setting.auto_track_bookmarks, "auto-track-bookmarks"),
            (&setting.auto_track_created_bookmarks, "auto-track-created-bookmarks"),
        ]
        .into_iter()
        .filter_map(|(text, field)| Some(remote_expression(&remote, text.as_ref()?, field)))
        .collect::<PyResult<Vec<_>>>()?;
        if !StringExpression::union_all(expressions).to_matcher().is_match(name.as_str()) {
            continue;
        }
        let Some(view) = mut_repo.view().get_remote_view(&remote) else {
            continue;
        };
        if view.bookmarks.contains_key(name) {
            existing.push(remote.as_str().to_owned());
        }
        pollster::block_on(mut_repo.track_remote_bookmark(name.to_remote_symbol(&remote)))
            .map_err(map_py_err)?;
    }
    Ok(existing)
}

fn remote_settings(settings: &PyUserSettings) -> PyResult<RemoteSettingsMap> {
    RemoteSettings::table_from_settings(&settings.0).map_err(map_py_err)
}

/// `parse_remote_string_expression` in jj's revset_util.rs.
fn remote_expression(name: &RemoteName, text: &str, field: &str) -> PyResult<StringExpression> {
    jj_lib::revset::parse_string_expression(&mut jj_lib::revset::RevsetDiagnostics::new(), text)
        .map_err(|err| {
            crate::errors::JjError::new_err(format!(
                "Invalid `remotes.{}.{field}`: {}",
                name.as_symbol(),
                err.kind()
            ))
        })
}

/// Reflect changes made in the underlying (colocated) Git repo into the jj
/// view: new/moved/deleted Git refs become remote bookmarks/tags, reachable
/// commits become visible. Returns a summary dict.
pub fn import_refs(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
) -> PyResult<PyGitImportStats> {
    let stats = pollster::block_on(git::import_refs(mut_repo, &import_options(settings)?))
        .map_err(map_git_import_err)?;
    Ok(PyGitImportStats::new(mut_repo, stats, None))
}
/// `jj`'s colocated-repo HEAD update: point git's `HEAD` at the first
/// parent of `workspace_name`'s working-copy commit, which is what
/// `finish_transaction` does just before it exports refs. jj keeps HEAD
/// one step behind `@`, because `@` is the commit being written, not a
/// checked-out one. Does nothing when the workspace has no working-copy
/// commit in this transaction.
///
/// `Some(why)` when git moved HEAD in the meantime. jj warns and goes on
/// (`try_reset_git_head`), because the next snapshot imports that HEAD.
pub fn reset_head(
    mut_repo: &mut MutableRepo,
    workspace_name: &str,
    workspace_root: &std::path::Path,
) -> PyResult<Option<String>> {
    use jj_lib::ref_name::WorkspaceNameBuf;
    let name = WorkspaceNameBuf::from(workspace_name);
    let Some(id) = mut_repo.view().get_wc_commit_id(&name).cloned() else {
        return Ok(None);
    };
    let commit = pollster::block_on(mut_repo.store().get_commit_async(&id))
        .map_err(crate::errors::map_backend_err)?;
    // The transaction's starting working-copy commit: jj leaves the git
    // index alone when only `@`'s description or tree moved.
    let old_commit = match mut_repo.base_repo().view().get_wc_commit_id(&name).cloned() {
        Some(old_id) => Some(
            pollster::block_on(mut_repo.store().get_commit_async(&old_id))
                .map_err(crate::errors::map_backend_err)?,
        ),
        None => None,
    };
    match pollster::block_on(git::reset_head(
        mut_repo,
        name.as_ref(),
        workspace_root,
        (old_commit.as_ref(), &commit),
    )) {
        Ok(()) => Ok(None),
        Err(err @ git::GitResetHeadError::UpdateHeadRef(_)) => {
            Ok(Some(crate::errors::error_chain_body(&err)))
        }
        Err(err) => Err(map_py_err(err)),
    }
}

/// Reflect bookmark/tag changes made in the jj view into the underlying
/// (colocated) Git repo's refs. Returns a summary dict.
/// `export_refs` without the Python summary, for callers already inside
/// `py.detach()` that only need the side effect.
pub fn export_refs_only(mut_repo: &mut MutableRepo) -> PyResult<()> {
    export_refs(mut_repo).map(|_| ())
}

pub fn export_refs(mut_repo: &mut MutableRepo) -> PyResult<PyGitExportStats> {
    let stats = git::export_refs(mut_repo).map_err(map_git_export_err)?;
    type Failed = [(
        jj_lib::ref_name::RemoteRefSymbolBuf,
        git::FailedRefExportReason,
    )];
    let reasons = |failed: &Failed| {
        failed
            .iter()
            .map(|(symbol, reason)| {
                let chain: Vec<String> =
                    std::iter::successors(Some(reason as &dyn std::error::Error), |err| {
                        err.source()
                    })
                    .map(ToString::to_string)
                    .collect();
                (symbol.to_string(), chain.join(": "))
            })
            .collect()
    };
    Ok(PyGitExportStats {
        failed_bookmarks: reasons(&stats.failed_bookmarks),
        failed_tags: reasons(&stats.failed_tags),
        failed_to_set: stats
            .failed_bookmarks
            .iter()
            .chain(&stats.failed_tags)
            .any(|(_, reason)| matches!(reason, git::FailedRefExportReason::FailedToSet(_))),
    })
}

/// Names of all configured Git remotes.
pub fn list_remotes(store: &jj_lib::store::Store) -> PyResult<Vec<String>> {
    Ok(git::get_all_remote_names(store)
        .map_err(map_py_err)?
        .into_iter()
        .map(|name| name.as_str().to_string())
        .collect())
}

/// Every configured Git remote, as `(name, fetch_url, push_url)`.
///
/// `jj git remote list` prints the URL beside each name, and says so
/// when fetch and push differ. A remote with an empty `[remote "..."]`
/// section is skipped, the way jj skips it.
pub fn remote_urls(store: &jj_lib::store::Store) -> PyResult<Vec<(String, String, String)>> {
    let git_repo = git::get_git_repo(store).map_err(map_py_err)?;
    let mut out = Vec::new();
    for name in git_repo.remote_names() {
        let Some(remote) = git_repo.try_find_remote(bstr::BStr::new(&name)) else {
            continue; // an empty [remote "<name>"] section
        };
        let remote = remote.map_err(|err| {
            crate::errors::JjError::new_err(format!(
                "Failed to load configured remote {name}: {err}"
            ))
        })?;
        let url = |direction| {
            remote
                .url(direction)
                .map(|url| url.to_bstring().to_string())
                .unwrap_or_default()
        };
        out.push((
            name.to_string(),
            url(gix::remote::Direction::Fetch),
            url(gix::remote::Direction::Push),
        ));
    }
    Ok(out)
}

/// The remotes that fetch from or push to one of `urls`, as configured:
/// Git's `insteadOf` rewrites do not apply. A section that does not load
/// is skipped, as jj skips it in this advisory check.
pub fn remotes_with_url(store: &jj_lib::store::Store, urls: &[String]) -> PyResult<Vec<String>> {
    let git_repo = git::get_git_repo(store).map_err(map_py_err)?;
    let mut names = Vec::new();
    for name in git_repo.remote_names() {
        let Some(Ok(remote)) =
            git_repo.try_find_remote_without_url_rewrite(bstr::BStr::new(&name))
        else {
            continue;
        };
        let configured = [gix::remote::Direction::Fetch, gix::remote::Direction::Push]
            .map(|direction| remote.url(direction).map(gix::Url::to_bstring));
        if configured
            .iter()
            .flatten()
            .any(|url| urls.iter().any(|wanted| url == wanted.as_str()))
        {
            names.push(name.to_string());
        }
    }
    Ok(names)
}

/// `absolute_git_url` in jj's git_util.rs: `source` as Git stores it for
/// a remote. A local path becomes absolute, read relative to `cwd`; a
/// URL stays as it is.
#[pyfunction]
pub fn absolute_git_url(cwd: std::path::PathBuf, source: &str) -> PyResult<String> {
    let mut url = gix::url::parse(source).map_err(map_py_err)?;
    url.canonicalize(&cwd).map_err(map_py_err)?;
    Ok(String::from_utf8(url.to_bstring().into()).unwrap_or_else(|_| source.to_owned()))
}

/// `jj_lib::git::import_head_commit`: makes the commit the backing Git
/// repository has checked out visible.
pub fn import_head_commit(mut_repo: &mut MutableRepo) -> PyResult<Option<PyCommit>> {
    let commit =
        pollster::block_on(git::import_head_commit(mut_repo)).map_err(map_git_import_err)?;
    Ok(commit.map(|inner| PyCommit { inner, _repo: None }))
}

/// Add a Git remote. Runs `git remote add` under the hood (via the Git
/// backend's on-disk repo), not just an in-memory record. `push_url` sets
/// a separate push URL.
pub fn add_remote(
    mut_repo: &mut MutableRepo,
    name: &str,
    url: &str,
    push_url: Option<&str>,
) -> PyResult<()> {
    git::add_remote(mut_repo, RemoteName::new(name), url, push_url).map_err(map_py_err)
}

/// Remove a Git remote.
pub fn remove_remote(mut_repo: &mut MutableRepo, name: &str) -> PyResult<()> {
    git::remove_remote(mut_repo, RemoteName::new(name)).map_err(map_py_err)
}

/// `jj git remote rename` equivalent: renames the remote in the underlying
/// Git repo's config and updates every remote-tracking bookmark/tag/Git ref
/// that referred to the old name to refer to the new one instead.
pub fn rename_remote(mut_repo: &mut MutableRepo, old_name: &str, new_name: &str) -> PyResult<()> {
    git::rename_remote(
        mut_repo,
        RemoteName::new(old_name),
        RemoteName::new(new_name),
    )
    .map_err(map_py_err)
}

/// `jj git remote set-url` equivalent: updates the remote's fetch URL
/// and/or push URL in the underlying Git repo's config. Passing `None` for
/// either leaves that URL unchanged (there's no way to unset just one via
/// this call, matching `jj_lib::git::set_remote_urls`'s own contract).
pub fn set_remote_urls(
    store: &jj_lib::store::Store,
    name: &str,
    url: Option<&str>,
    push_url: Option<&str>,
) -> PyResult<()> {
    git::set_remote_urls(store, RemoteName::new(name), url, push_url).map_err(map_py_err)
}

/// Start tracking `{bookmark}@{remote}`: merges its current target into the
/// local bookmark of the same name, and future `git_import_refs()`/
/// `git_fetch()` calls will keep merging updates in automatically.
pub fn track_remote_bookmark(
    mut_repo: &mut MutableRepo,
    remote: &str,
    bookmark: &str,
) -> PyResult<()> {
    let symbol = RefName::new(bookmark).to_remote_symbol(RemoteName::new(remote));
    pollster::block_on(mut_repo.track_remote_bookmark(symbol)).map_err(map_py_err)
}

/// Stop tracking `{bookmark}@{remote}`.
pub fn untrack_remote_bookmark(mut_repo: &mut MutableRepo, remote: &str, bookmark: &str) {
    let symbol = RefName::new(bookmark).to_remote_symbol(RemoteName::new(remote));
    mut_repo.untrack_remote_bookmark(symbol);
}

/// `jj tag track` equivalent for one remote tag: a tracked remote tag
/// merges into the local tag of the same name on the next fetch.
pub fn track_remote_tag(mut_repo: &mut MutableRepo, remote: &str, tag: &str) -> PyResult<()> {
    let symbol = RefName::new(tag).to_remote_symbol(RemoteName::new(remote));
    pollster::block_on(mut_repo.track_remote_tag(symbol)).map_err(map_py_err)
}

/// `jj tag untrack` equivalent for one remote tag.
pub fn untrack_remote_tag(mut_repo: &mut MutableRepo, remote: &str, tag: &str) {
    let symbol = RefName::new(tag).to_remote_symbol(RemoteName::new(remote));
    mut_repo.untrack_remote_tag(symbol);
}

/// The refs one `jj git fetch` asks `remote` for.
///
/// jj builds two expressions per remote, one for bookmarks and one for
/// tags. The three cases are `--tracked`, a fetch that names branches
/// or tags, and a plain fetch.
///
/// A plain fetch reads the remote's own bookmark refspec out of the Git
/// config and asks for every tag. Naming anything asks for exactly what
/// was named, which is why `-b side` brings no tag with it.
///
/// A plain fetch honours `remotes.<name>.fetch-bookmarks` and
/// `fetch-tags` first, as jj does.
fn fetch_expressions(
    mut_repo: &MutableRepo,
    settings: &PyUserSettings,
    remote_name: &RemoteName,
    branches: Option<Vec<String>>,
    tags: Option<Vec<String>>,
    tracked: bool,
    ignored: &mut Vec<(String, String, String)>,
) -> PyResult<(StringExpression, StringExpression)> {
    if tracked {
        // Only what this repository already tracks, named exactly. A
        // remote bookmark nobody tracks is not asked for again.
        let view = mut_repo.view();
        let bookmark = StringExpression::union_all(
            view.local_remote_bookmarks(remote_name)
                .filter(|(_, targets)| targets.remote_ref.is_tracked())
                .map(|(name, _)| StringExpression::exact(name.as_str()))
                .collect(),
        );
        let tag = StringExpression::union_all(
            view.local_remote_tags(remote_name)
                .filter(|(_, targets)| targets.remote_ref.is_tracked())
                .map(|(name, _)| StringExpression::exact(name.as_str()))
                .collect(),
        );
        return Ok((bookmark, tag));
    }

    let is_specific = branches.is_some() || tags.is_some();
    let remote = remote_settings(settings)?.remove(remote_name);
    let configured = |text: Option<&String>, field: &str| {
        text.map(|text| remote_expression(remote_name, text, field))
            .transpose()
    };
    let bookmark = match branches {
        Some(patterns) => crate::name_pattern::parse_union(&patterns)?,
        None if is_specific => StringExpression::none(),
        None => {
            if let Some(expr) = configured(
                remote.as_ref().and_then(|r| r.fetch_bookmarks.as_ref()),
                "fetch-bookmarks",
            )? {
                expr
            } else {
                let git_repo = git::get_git_backend(mut_repo.store())
                    .map_err(map_py_err)?
                    .git_repo();
                let (git::IgnoredRefspecs(refspecs), expr) =
                    git::load_default_fetch_bookmarks(remote_name, &git_repo)
                        .map_err(map_py_err)?;
                ignored.extend(refspecs.into_iter().map(|it| {
                    (
                        remote_name.as_symbol().to_string(),
                        it.refspec.to_string(),
                        it.reason.to_owned(),
                    )
                }));
                expr
            }
        }
    };
    let tag = match tags {
        Some(patterns) => crate::name_pattern::parse_union(&patterns)?,
        None if is_specific => StringExpression::none(),
        None => configured(
            remote.as_ref().and_then(|r| r.fetch_tags.as_ref()),
            "fetch-tags",
        )?
        .unwrap_or_else(StringExpression::all),
    };
    Ok((bookmark, tag))
}

/// What `jj git clone` asks a new remote for. Naming branches or tags
/// narrows the whole clone; otherwise the remote's settings decide, and
/// everything is fetched without them.
pub fn clone_expressions(
    settings: &PyUserSettings,
    remote: &str,
    branches: Option<Vec<String>>,
    tags: Option<Vec<String>>,
) -> PyResult<(StringExpression, StringExpression)> {
    let remote_name = RemoteName::new(remote);
    let is_specific = branches.is_some() || tags.is_some();
    let configured = remote_settings(settings)?.remove(remote_name);
    let pick = |named: Option<Vec<String>>, text: Option<&String>, field: &str| match named {
        Some(patterns) => crate::name_pattern::parse_union(&patterns),
        None if is_specific => Ok(StringExpression::none()),
        None => text.map_or(Ok(StringExpression::all()), |text| {
            remote_expression(remote_name, text, field)
        }),
    };
    Ok((
        pick(
            branches,
            configured.as_ref().and_then(|r| r.fetch_bookmarks.as_ref()),
            "fetch-bookmarks",
        )?,
        pick(
            tags,
            configured.as_ref().and_then(|r| r.fetch_tags.as_ref()),
            "fetch-tags",
        )?,
    ))
}

/// `jj git fetch` equivalent: runs `git fetch` (as a subprocess, so it
/// reuses the system's normal Git authentication — SSH agent, credential
/// helpers, etc.) against each of `remotes`, then imports what all of
/// them brought into the view at once.
///
/// `branches` and `tags` are name patterns, `tracked` asks for only what
/// this repository already tracks; see `fetch_expressions` for what each
/// combination asks the remote for.
pub fn fetch(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    remotes: &[String],
    branches: Option<Vec<String>>,
    tags: Option<Vec<String>>,
    tracked: bool,
    mut callback: Sideband,
) -> PyResult<PyGitImportStats> {
    let subprocess_options =
        jj_lib::git::GitSubprocessOptions::from_settings(&settings.0).map_err(map_py_err)?;
    let import_options = import_options(settings)?;

    let mut ignored = Vec::new();
    let mut wanted = Vec::with_capacity(remotes.len());
    for remote in remotes {
        let remote_name = RemoteName::new(remote);
        let (bookmark, tag) = fetch_expressions(
            mut_repo,
            settings,
            remote_name,
            branches.clone(),
            tags.clone(),
            tracked,
            &mut ignored,
        )?;
        wanted.push((remote_name, GitFetchRefExpression { bookmark, tag }));
    }

    let mut git_fetch =
        GitFetch::new(mut_repo, subprocess_options, &import_options).map_err(map_py_err)?;
    for (remote_name, expr) in &wanted {
        git_fetch
            .fetch(remote_name, expr, &mut callback, None)
            .map_err(map_git_fetch_err)?;
    }
    let stats = pollster::block_on(git_fetch.import_refs()).map_err(map_git_import_err)?;

    let mut result = PyGitImportStats::new(mut_repo, stats, None);
    result.ignored_refspecs = ignored;
    Ok(result)
}

/// One remote bookmark or tag a Git import changed.
#[pyclass(name = "ImportedRef", module = "pyjj_bindings", frozen, get_all, from_py_object)]
#[derive(Clone)]
pub struct PyImportedRef {
    pub name: String,
    pub remote: String,
    /// `"new"`, `"updated"` or `"deleted"`.
    pub change: String,
    /// Whether it is tracked, after the import.
    pub tracked: bool,
}

/// What a Git import did: `git_import_refs`, `git_fetch` and
/// `git_fetch_all`. `default_branch` is set by `git_fetch_all` only.
#[pyclass(name = "GitImportStats", module = "pyjj_bindings", frozen, get_all)]
pub struct PyGitImportStats {
    /// Commits no ref reaches any more.
    pub abandoned_commits: Vec<PyCommit>,
    /// How many commits Git holds rewritten versions of.
    pub rewritten_commits: usize,
    /// Sorted by name, then remote.
    pub changed_remote_bookmarks: Vec<PyImportedRef>,
    pub changed_remote_tags: Vec<PyImportedRef>,
    pub failed_ref_names: Vec<String>,
    /// `(remote, refspec, why)`: the remote's Git refspecs a plain
    /// `git_fetch` could not follow.
    pub ignored_refspecs: Vec<(String, String, String)>,
    /// The remote's default branch, as `git remote show` reports it.
    pub default_branch: Option<String>,
}

impl PyGitImportStats {
    fn new(
        repo: &MutableRepo,
        stats: git::GitImportStats,
        default_branch: Option<&RefNameBuf>,
    ) -> Self {
        let refs = |updates: &[git::GitImportRefUpdate], tracked: &dyn Fn(RemoteRefSymbol<'_>) -> bool| {
            updates
                .iter()
                .map(|update| PyImportedRef {
                    name: update.symbol.name.as_str().to_owned(),
                    remote: update.symbol.remote.as_str().to_owned(),
                    change: match (
                        update.old_remote_ref.target.is_absent(),
                        update.new_target.is_absent(),
                    ) {
                        (true, false) => "new",
                        (false, true) => "deleted",
                        _ => "updated",
                    }
                    .to_owned(),
                    tracked: tracked(update.symbol.as_ref()),
                })
                .collect()
        };
        let view = repo.view();
        Self {
            rewritten_commits: stats.rewritten_commit_ids.len(),
            changed_remote_bookmarks: refs(&stats.changed_remote_bookmarks, &|symbol| {
                view.get_remote_bookmark(symbol).is_tracked()
            }),
            changed_remote_tags: refs(&stats.changed_remote_tags, &|symbol| {
                view.get_remote_tag(symbol).is_tracked()
            }),
            failed_ref_names: stats
                .failed_ref_names
                .iter()
                .map(|n| n.to_string())
                .collect(),
            ignored_refspecs: Vec::new(),
            abandoned_commits: stats
                .abandoned_commits
                .into_iter()
                .map(|inner| PyCommit { inner, _repo: None })
                .collect(),
            default_branch: default_branch.map(|name| name.as_str().to_owned()),
        }
    }
}

/// What a Git export did: the refs jj could not write to the Git repo.
#[pyclass(name = "GitExportStats", module = "pyjj_bindings", frozen, get_all)]
pub struct PyGitExportStats {
    /// `(name@remote, why)` for each.
    pub failed_bookmarks: Vec<(String, String)>,
    pub failed_tags: Vec<(String, String)>,
    /// Whether Git refused to write one of them, as it does a name that
    /// is another's parent directory.
    pub failed_to_set: bool,
}

/// `fetch_all_inner`'s result: the stats, and the default branch as a
/// ref name, for `Workspace.clone_git()` to check out.
pub struct FetchAllResult {
    pub default_branch: Option<RefNameBuf>,
    pub stats: git::GitImportStats,
}

impl FetchAllResult {
    /// The stats for Python. Whether a ref is tracked is read from `repo`
    /// as it is now.
    pub fn into_stats(self, repo: &MutableRepo) -> PyGitImportStats {
        PyGitImportStats::new(repo, self.stats, self.default_branch.as_ref())
    }
}

/// `jj git clone`'s fetch step: fetches *all* branches and tags from
/// `remote` (as a subprocess) and imports them, additionally querying the
/// remote's default branch name (`git remote show`, same as `GitFetch::
/// get_default_branch`) -- unlike `fetch()`, which only fetches the named
/// bookmarks and fetches no tags.
pub fn fetch_all_inner(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    remote: &str,
    bookmark: StringExpression,
    tag: StringExpression,
    depth: Option<u32>,
    mut callback: Sideband,
) -> PyResult<FetchAllResult> {
    let remote_name = RemoteName::new(remote);
    let subprocess_options =
        jj_lib::git::GitSubprocessOptions::from_settings(&settings.0).map_err(map_py_err)?;
    let import_options = import_options(settings)?;

    let expr = GitFetchRefExpression { bookmark, tag };

    let depth = depth.and_then(std::num::NonZeroU32::new);

    let mut git_fetch =
        GitFetch::new(mut_repo, subprocess_options, &import_options).map_err(map_py_err)?;
    git_fetch
        .fetch(remote_name, &expr, &mut callback, depth)
        .map_err(|err| {
            if err.is_object_format_mismatch() {
                crate::errors::GitObjectFormatMismatchError::new_err(err.to_string())
            } else {
                map_git_fetch_err(err)
            }
        })?;
    let default_branch = git_fetch
        .get_default_branch(remote_name)
        .map_err(map_git_fetch_err)?;
    let stats = pollster::block_on(git_fetch.import_refs()).map_err(map_git_import_err)?;

    Ok(FetchAllResult {
        stats,
        default_branch,
    })
}

/// `Transaction.git_fetch_all()`'s implementation -- see `fetch_all_inner`.
/// Returns the same stats shape as `fetch()`, plus `default_branch`
/// (`Optional[str]`).
pub fn fetch_all(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    remote: &str,
) -> PyResult<PyGitImportStats> {
    let result = fetch_all_inner(
        mut_repo,
        settings,
        remote,
        StringExpression::all(),
        StringExpression::all(),
        None,
        Sideband(None),
    )?;
    Ok(result.into_stats(mut_repo))
}

/// `(name, before, after)`: one bookmark or tag of a push.
pub type RefUpdate = (
    String,
    Option<crate::ids::PyCommitId>,
    Option<crate::ids::PyCommitId>,
);

/// `jj git push`, with the caller deciding what to push.
///
/// `bookmarks` and `tags` have one entry a ref, where `before` is the commit the remote is expected to hold and `after`
/// the one to put there. `None` on either side means the ref is absent
/// -- `before: None` creates it, `after: None` deletes it. Git rejects
/// the push when the remote does not hold `before`, which is how a
/// concurrent push is caught.
///
/// One call pushes every update together, because git does: a push is
/// one connection, and jj reports the whole batch's result at once.
///
/// `push_options` carries `jj git push -o`, the values git sends to the
/// receiving side. A remote that does not advertise push options
/// refuses the push outright.
///
/// Which refs jj selects, and which selections it refuses, is `jj git
/// push`'s own logic and lives in `pyjj.push`.
pub fn push_updates(
    mut_repo: &mut MutableRepo,
    settings: &PyUserSettings,
    remote: &str,
    bookmarks: Vec<RefUpdate>,
    tags: Vec<RefUpdate>,
    push_options: Vec<String>,
    mut callback: Sideband,
) -> PyResult<PyGitPushStats> {
    let mut updates = bookmarks.iter().chain(&tags);
    if let Some((name, _, _)) = updates.find(|(_, before, after)| before == after) {
        // jj-lib panics on a (None, None) update; jj never sends one.
        return Err(pyo3::exceptions::PyValueError::new_err(format!(
            "update for `{name}` does not move it: before and after are the same"
        )));
    }
    let remote_name = RemoteName::new(remote);
    let targets = |updates: Vec<RefUpdate>| {
        updates
            .into_iter()
            .map(|(name, before, after)| {
                (
                    RefNameBuf::from(name.as_str()),
                    Diff::new(before.map(|id| id.0), after.map(|id| id.0)),
                )
            })
            .collect()
    };
    let targets = GitPushRefTargets {
        bookmarks: targets(bookmarks),
        tags: targets(tags),
    };

    let subprocess_options =
        jj_lib::git::GitSubprocessOptions::from_settings(&settings.0).map_err(map_py_err)?;
    let stats = git::push_refs(
        mut_repo,
        subprocess_options,
        remote_name,
        &targets,
        &mut callback,
        &GitPushOptions {
            remote_push_options: push_options,
        },
    )
    .map_err(map_git_push_err)?;
    Ok(stats.into())
}

/// What one `git_push_updates` call did, ref by ref.
#[pyclass(name = "GitPushStats", module = "pyjj_bindings", frozen, get_all)]
pub struct PyGitPushStats {
    /// Refs the remote took.
    pub pushed: Vec<String>,
    /// `(ref, reason)`: refs that moved on the remote since the last fetch.
    pub rejected: Vec<(String, Option<String>)>,
    /// `(ref, reason)`: refs the remote refused.
    pub remote_rejected: Vec<(String, Option<String>)>,
}

impl From<git::GitPushStats> for PyGitPushStats {
    fn from(stats: git::GitPushStats) -> Self {
        let refs = |refs: Vec<(jj_lib::ref_name::GitRefNameBuf, Option<String>)>| {
            refs.into_iter()
                .map(|(name, reason)| (name.as_str().to_owned(), reason))
                .collect()
        };
        Self {
            pushed: stats
                .pushed
                .iter()
                .map(|name| name.as_str().to_owned())
                .collect(),
            rejected: refs(stats.rejected),
            remote_rejected: refs(stats.remote_rejected),
        }
    }
}
