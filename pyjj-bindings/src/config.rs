//! Loads jj's real config layers (system/user config files, `revset-aliases`
//! defaults, environment variable overrides) so callers see the same
//! effective config as the `jj` CLI would in the same environment.
//!
//! This mirrors `ConfigEnv` in jj's `cli` crate (which isn't reusable as a
//! library dependency -- it's tied to `cli`'s own `Ui`/`CommandError`
//! types), reimplemented directly against `jj_lib::config`'s public
//! `StackedConfig`/`ConfigLayer` API plus the same `etcetera`/`whoami`
//! crates `cli` uses for platform config-dir/hostname discovery, so the
//! file locations and precedence order match exactly.
//!
//! Repo-level and workspace-level config load too, but only when a caller
//! names a repository (`load_config_for_repo`). They are not part of
//! `load_default_config`, which has no repository to name.
//!
//! jj puts those behind an id indirection (`SecureConfig`, in
//! `jj_lib::secure_config`): the repository holds only a hex id in
//! `.jj/repo/config-id`, and the config itself lives under the *user's*
//! config directory at `<config>/jj/repos/<id>/config.toml`. `.jj` is not
//! part of a git clone, so a clone carries no config and cannot make its
//! aliases or merge-tool commands take effect. The check that keeps the
//! indirection honest is the metadata beside the config, which records
//! the repository the directory was created for; a directory recording a
//! different path is not loaded. That check goes through
//! `jj_lib::secure_config`, so the protobuf stays jj's business.
//!
//! Skipping these layers is not the safe choice it looks like. It makes
//! `immutable_heads()` set with `jj config set --repo` have no effect, so
//! a rewrite that real jj refuses goes through here instead.

use std::env;
use std::path::{Path, PathBuf};

use etcetera::BaseStrategy as _;
use jj_lib::config::{
    ConfigLayer, ConfigLoadError, ConfigMigrateLayerError, ConfigMigrationRule, ConfigNamePathBuf,
    ConfigSource, ConfigValue, StackedConfig,
};
use pyo3::prelude::*;

const OP_HOSTNAME: &str = "operation.hostname";
const OP_USERNAME: &str = "operation.username";

/// jj's built-in `revset-aliases` (`trunk()`, `immutable_heads()`,
/// `mutable()`, `visible()`, `hidden()`, etc.) and revset-driven command
/// defaults. These live in the `jj` CLI's bundled config, not `jj_lib`'s
/// own (much smaller) defaults -- without them, revset expressions that
/// real `jj` users take for granted (like `mutable()`) don't resolve at
/// all. Vendored into `vendor/revsets.toml` (copied from jj's
/// `cli/src/config/revsets.toml` -- see that file's own header comment
/// about keeping `docs/revsets.md` in sync when updating it) rather than
/// reached via a path into a jj monorepo checkout, since this crate has no
/// such checkout as a sibling. Re-sync it whenever the `jj-lib` version
/// pin in `Cargo.toml` is bumped to a release with revset-alias changes.
///
/// The other files are the rest of jj's `default_config_layers`, in its
/// order, so `config get` reports jj's built-in values and the CLI reads
/// the same defaults jj does (`ui.editor`, `merge-tools.*`, ...).
fn default_config_layers() -> Vec<ConfigLayer> {
    let parse = |text: &'static str| {
        ConfigLayer::parse(ConfigSource::Default, text).expect("bundled vendor config should parse")
    };
    let mut layers = vec![
        parse(include_str!("../vendor/colors.toml")),
        parse(include_str!("../vendor/hints.toml")),
        parse(include_str!("../vendor/merge_tools.toml")),
        parse(include_str!("../vendor/misc.toml")),
        parse(include_str!("../vendor/revsets.toml")),
        parse(include_str!("../vendor/templates.toml")),
    ];
    if cfg!(unix) {
        layers.push(parse(include_str!("../vendor/unix.toml")));
    }
    layers
}

/// Values jj derives from the environment that config files should be free
/// to override (`operation.hostname`/`operation.username`, from
/// `whoami`, falling back to `$USER` for the username on platforms where
/// `whoami` can't determine it).
fn env_base_layer() -> ConfigLayer {
    let mut layer = ConfigLayer::empty(ConfigSource::EnvBase);
    if let Ok(value) = whoami::hostname() {
        let _ = layer.set_value(OP_HOSTNAME, value);
    }
    if let Ok(value) = whoami::username() {
        let _ = layer.set_value(OP_USERNAME, value);
    } else if let Ok(value) = env::var("USER") {
        let _ = layer.set_value(OP_USERNAME, value);
    }
    // Above the defaults, so `$EDITOR` beats the default `nano` and user
    // config beats `$EDITOR`, as in jj. jj ignores `$PAGER` on purpose.
    if !env::var("NO_COLOR").unwrap_or_default().is_empty() {
        let _ = layer.set_value("ui.color", "never");
    }
    if let Ok(value) = env::var("VISUAL") {
        let _ = layer.set_value("ui.editor", value);
    } else if let Ok(value) = env::var("EDITOR") {
        let _ = layer.set_value("ui.editor", value);
    }
    layer
}

/// Environment variables that override config values (highest-precedence
/// layer short of actual command-line arguments, which don't apply to a
/// library). Mirrors `cli`'s `env_overrides_layer`.
fn env_overrides_layer() -> ConfigLayer {
    let mut layer = ConfigLayer::empty(ConfigSource::EnvOverrides);
    if let Ok(value) = env::var("JJ_USER") {
        let _ = layer.set_value("user.name", value);
    }
    if let Ok(value) = env::var("JJ_EMAIL") {
        let _ = layer.set_value("user.email", value);
    }
    if let Ok(value) = env::var("JJ_TIMESTAMP") {
        let _ = layer.set_value("debug.commit-timestamp", value);
    }
    if let Ok(Ok(value)) = env::var("JJ_RANDOMNESS_SEED").map(|s| s.parse::<i64>()) {
        let _ = layer.set_value("debug.randomness-seed", value);
    }
    if let Ok(value) = env::var("JJ_OP_TIMESTAMP") {
        let _ = layer.set_value("debug.operation-timestamp", value);
    }
    if let Ok(value) = env::var("JJ_OP_HOSTNAME") {
        let _ = layer.set_value(OP_HOSTNAME, value);
    }
    if let Ok(value) = env::var("JJ_OP_USERNAME") {
        let _ = layer.set_value(OP_USERNAME, value);
    }
    if let Ok(value) = env::var("JJ_EDITOR") {
        let _ = layer.set_value("ui.editor", value);
    }
    if let Ok(value) = env::var("JJ_PAGER") {
        let _ = layer.set_value("ui.pager", value);
    }
    layer
}

/// The user's home directory, canonicalized the way the `jj` CLI does
/// (`etcetera::home_dir` through `dunce::canonicalize`): it locates
/// `~/.jjconfig.toml` below, and since jj 0.46 it is also the `~`
/// that config values expand against (`UserSettings::from_config_and_home_dir`).
pub(crate) fn home_dir() -> Option<PathBuf> {
    etcetera::home_dir()
        .ok()
        .map(|d| dunce::canonicalize(&d).unwrap_or(d))
}

/// System-wide config paths: `/etc/jj/config.toml` and `/etc/jj/conf.d/` on
/// Unix (jj has no defined system config location on Windows). Suppressed
/// entirely when `JJ_CONFIG` is set, matching `jj`'s own behavior -- an
/// explicit `JJ_CONFIG` means "use only this," not "use this in addition
/// to the usual places."
fn system_config_paths() -> Vec<PathBuf> {
    if env::var_os("JJ_CONFIG").is_some() {
        return Vec::new();
    }
    if cfg!(unix) {
        let etc = Path::new("/etc");
        vec![etc.join("jj/config.toml"), etc.join("jj/conf.d")]
    } else {
        Vec::new()
    }
}

/// User config paths, in ascending precedence order (later entries win on
/// conflicting keys): `~/.jjconfig.toml` (legacy, included if it exists,
/// or if there's no platform config dir to fall back to),
/// `<platform config dir>/jj/config.toml`, then
/// `<platform config dir>/jj/conf.d/` if it exists. All of this is skipped
/// in favor of `JJ_CONFIG`'s paths (`:`-separated on Unix, `;` on Windows)
/// if that env var is set.
fn user_config_paths() -> Vec<PathBuf> {
    if let Some(paths) = env::var_os("JJ_CONFIG") {
        return env::split_paths(&paths)
            .filter(|p| !p.as_os_str().is_empty())
            .collect();
    }

    let base_strategy = etcetera::choose_base_strategy().ok();
    let user_config_dir = base_strategy.map(|s| s.config_dir());
    let home_dir = home_dir();

    let home_config_path = home_dir.map(|mut home| {
        home.push(".jjconfig.toml");
        home
    });
    let platform_config_path = user_config_dir.clone().map(|mut dir| {
        dir.push("jj");
        dir.push("config.toml");
        dir
    });
    let platform_config_dir = user_config_dir.map(|mut dir| {
        dir.push("jj");
        dir.push("conf.d");
        dir
    });

    let mut paths = Vec::new();
    if let Some(path) = &home_config_path
        && (path.exists() || platform_config_path.is_none())
    {
        paths.push(path.clone());
    }
    if let Some(path) = platform_config_path {
        paths.push(path);
    }
    if let Some(path) = platform_config_dir
        && path.exists()
    {
        paths.push(path);
    }
    paths
}

fn load_layers_at(
    config: &mut StackedConfig,
    source: ConfigSource,
    paths: &[PathBuf],
) -> Result<(), ConfigLoadError> {
    for path in paths {
        if !path.exists() {
            continue;
        }
        if path.is_dir() {
            config.load_dir(source, path)?;
        } else {
            config.load_file(source, path)?;
        }
    }
    Ok(())
}

/// Builds the full effective config `jj` itself would use in this
/// environment: jj_lib's own built-in defaults, the bundled `revsets.toml`
/// aliases, system config, hostname/username, user config, then env var
/// overrides -- everything except repo/workspace config (see module docs)
/// and command-line `--config` (not applicable to a library).
pub fn load_default_config() -> Result<StackedConfig, ConfigLoadError> {
    let mut config = load_user_layers()?;
    config.add_layer(env_overrides_layer());
    Ok(config)
}

/// Every layer below the scoped ones: defaults, `revsets.toml`, env base,
/// system and user config.
fn load_user_layers() -> Result<StackedConfig, ConfigLoadError> {
    let mut config = StackedConfig::with_defaults();
    for layer in default_config_layers() {
        config.add_layer(layer);
    }
    config.add_layer(env_base_layer());
    load_layers_at(&mut config, ConfigSource::System, &system_config_paths())?;
    load_layers_at(&mut config, ConfigSource::User, &user_config_paths())?;
    Ok(config)
}

/// Where per-repo and per-workspace config directories live:
/// `<platform config dir>/jj/{repos,workspaces}`.
///
/// `JJ_CONFIG` replaces the user layer but not this one, exactly as in
/// jj: the env var names config *files*, and the id indirection is a
/// directory scheme underneath it.
pub(crate) fn secure_config_root(kind: &str) -> Option<PathBuf> {
    let base = etcetera::choose_base_strategy().ok()?;
    let mut dir = base.config_dir();
    dir.push("jj");
    dir.push(kind);
    Some(dir)
}

/// The config file a scope holds, if it has one already.
///
/// A repository that has never had scoped config set gets no id minted
/// by being looked at. jj's own `maybe_load_config` decides, and like jj
/// it may still write: it migrates a legacy `.jj/repo/config.toml` and
/// refreshes stale metadata. Its errors propagate, as in jj: dropping
/// them would load without the repo layer, and `immutable_heads()` set
/// there would stop applying without a word.
fn existing_scoped_config(
    workspace_root: &Path,
    repo_path: &Path,
    kind: &str,
    warnings: &mut Vec<String>,
) -> PyResult<Option<PathBuf>> {
    let loaded = crate::secure_config::load_scoped(workspace_root, repo_path, kind, false)?;
    warnings.extend(loaded.warnings);
    Ok(loaded.config_file.filter(|path| path.exists()))
}

/// jj's config as the CLI sees it inside a repository: everything
/// `load_default_config` loads, then the repo and workspace layers.
///
/// `repo_path` is `.jj/repo` (jj's own `reset_repo_path` takes the
/// same), and `workspace_root` the directory holding `.jj`.
/// Also returns the warnings jj prints while it loads the scoped layers.
pub fn load_config_for_repo(
    repo_path: &Path,
    workspace_root: &Path,
) -> PyResult<(StackedConfig, Vec<String>)> {
    let load_err = crate::errors::map_config_err;
    let mut config = load_user_layers().map_err(load_err)?;
    let mut warnings = Vec::new();
    for (kind, source) in [
        ("repo", ConfigSource::Repo),
        ("workspace", ConfigSource::Workspace),
    ] {
        if let Some(path) = existing_scoped_config(workspace_root, repo_path, kind, &mut warnings)?
        {
            load_layers_at(&mut config, source, &[path]).map_err(load_err)?;
        }
    }
    config.add_layer(env_overrides_layer());
    Ok((config, warnings))
}

/// Applies jj's `default_config_migrations` to every layer of `config`,
/// and words a warning for each as jj does.
pub(crate) fn migrate(config: &mut StackedConfig) -> PyResult<Vec<String>> {
    let applied = jj_lib::config::migrate(config, &migrations())
        .map_err(crate::errors::map_config_err)?;
    Ok(applied
        .into_iter()
        .map(|(source, change)| {
            let level = match source {
                ConfigSource::Default => "default-provided",
                ConfigSource::System => "system-level",
                ConfigSource::EnvBase | ConfigSource::EnvOverrides => "environment-provided",
                ConfigSource::User => "user-level",
                ConfigSource::Repo => "repo-level",
                ConfigSource::Workspace => "workspace-level",
                ConfigSource::CommandArg => "CLI-provided",
            };
            format!("Deprecated {level} config: {change}")
        })
        .collect())
}

/// The names of the `fix.tools` entries in `layer` with a `line-range-arg`.
fn tools_with_line_range_arg(layer: &ConfigLayer) -> Vec<String> {
    let Ok(Some(tools)) = layer.look_up_table("fix.tools") else {
        return Vec::new();
    };
    tools
        .iter()
        .filter(|(_, tool)| {
            tool.as_table_like()
                .is_some_and(|tool| tool.contains_key("line-range-arg"))
        })
        .map(|(name, _)| name.to_owned())
        .collect()
}

/// `default_config_migrations` in jj's `cli/src/config.rs`.
fn migrations() -> Vec<ConfigMigrationRule> {
    vec![
        ConfigMigrationRule::custom(
            |layer| !tools_with_line_range_arg(layer).is_empty(),
            |layer| {
                let mut changes = Vec::new();
                for tool in tools_with_line_range_arg(layer) {
                    let key = |name| ConfigNamePathBuf::from_iter(["fix", "tools", &tool, name]);
                    let (old, new) = (key("line-range-arg"), key("line-range-args"));
                    let Ok(Some(value)) = layer.delete_value(&old) else {
                        continue;
                    };
                    if matches!(layer.look_up_item(&new), Ok(Some(_))) {
                        changes.push(format!("remove {old} (ignored because {new} is set)"));
                        continue;
                    }
                    let Some(text) = value.as_str() else {
                        return Err(ConfigMigrateLayerError::Type {
                            name: old.to_string(),
                            error: format!(
                                "Failed to migrate {old}, which was expected to be a string"
                            )
                            .into(),
                        });
                    };
                    layer.set_value(&new, ConfigValue::from_iter([text]))?;
                    changes.push(format!(
                        "replace {old} with {new} = [{}]",
                        value.decorated("", "")
                    ));
                }
                Ok(changes.join(", "))
            },
        ),
        ConfigMigrationRule::rename_update_value(
            "git.sign-on-push",
            "revsets.git-sign-on-push",
            |value| {
                let sign = value.as_bool().ok_or("expected a boolean")?;
                Ok(if sign { "~signed() & mine()" } else { "none()" }.into())
            },
        ),
    ]
}
