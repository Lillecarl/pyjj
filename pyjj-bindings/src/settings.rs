use pyo3::prelude::*;
use serde::de::{Deserialize as _, Error as _, IntoDeserializer as _};

use jj_lib::config::{ConfigLayer, ConfigSource, ConfigValue};
use jj_lib::settings::UserSettings;

use crate::ids::PySignature;

/// One layer of the stacked config, as `UserSettings.config_layers()`
/// returns it. `entries` maps dotted keys (`"user.name"`) to values in
/// TOML syntax (`"\"Jane\""`), the way `jj config list -T` renders them,
/// in the order the layer's document holds them -- the order jj lists.
#[pyclass(name = "ConfigLayer", frozen)]
pub struct PyConfigLayer {
    #[pyo3(get)]
    source: String,
    #[pyo3(get)]
    path: Option<String>,
    entries: Vec<(String, String)>,
}

#[pymethods]
impl PyConfigLayer {
    #[getter]
    fn entries<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
        let dict = pyo3::types::PyDict::new(py);
        for (name, value) in &self.entries {
            dict.set_item(name, value)?;
        }
        Ok(dict)
    }
}

/// Flatten one layer's TOML document to dotted keys, in document order.
/// Tables recurse, inline tables too (jj's `resolved_config_values`
/// splits them, since each inner value may be overridden on its own);
/// anything else (values, arrays, arrays of tables) renders whole at
/// its own key, since dotted syntax cannot name inside them. Values
/// render decor-free: `to_string()` would otherwise leak the whitespace
/// (or comments) sitting between the key and the value in the source.
fn flatten_layer(table: &dyn toml_edit::TableLike, prefix: String, out: &mut Vec<(String, String)>) {
    for (key, item) in table.iter() {
        // TOML's own key quoting, as jj prints a config name.
        let part = toml_edit::Key::new(key).display_repr().into_owned();
        let dotted = if prefix.is_empty() {
            part
        } else {
            format!("{prefix}.{part}")
        };
        match item {
            toml_edit::Item::Table(table) => flatten_layer(table, dotted, out),
            toml_edit::Item::Value(toml_edit::Value::InlineTable(table)) => {
                flatten_layer(table, dotted, out)
            }
            toml_edit::Item::Value(value) => {
                let mut bare = value.clone();
                *bare.decor_mut() = Default::default();
                out.push((dotted, bare.to_string()));
            }
            _ => {
                out.push((dotted, item.to_string().trim_start().to_string()));
            }
        }
    }
}

/// One `--config NAME=VALUE` as a `CommandArg` layer.
///
/// Splits on the first `=`, so values may contain more of them. The
/// value parses as TOML, except a value starting with anything but `"`,
/// `'`, `[` or `{` falls back to a bare string when TOML parsing fails
/// (`--config user.name=Foo`, not `--config user.name="Foo"`).
fn parse_config_pair(text: &str) -> Result<ConfigLayer, String> {
    let (name, value) = text
        .split_once('=')
        .ok_or_else(|| "--config must be specified as NAME=VALUE".to_string())?;
    let name: jj_lib::config::ConfigNamePathBuf =
        name.parse().map_err(|err: toml_edit::TomlError| {
            format!("--config name cannot be parsed\nCaused by: {err}")
        })?;
    let strict = matches!(value.as_bytes().first(), Some(b'"' | b'\'' | b'[' | b'{'));
    let toml_value = match value.parse::<toml_edit::Value>() {
        Ok(value) => value,
        Err(err) if strict => {
            return Err(format!("--config value cannot be parsed\nCaused by: {err}"));
        }
        Err(_) => toml_edit::Value::from(value.to_string()),
    };
    let mut layer = ConfigLayer::empty(ConfigSource::CommandArg);
    layer
        .set_value(name, toml_value)
        .map_err(|err| crate::errors::error_chain_body(&err))?;
    Ok(layer)
}

/// User configuration loaded from jj config files.
///
/// The third field is the directory a relative path in a revset's
/// fileset (`files("x")`) is read from: `None` reads it from the
/// workspace root, which is what a library caller gets; the CLI sets its
/// own cwd, as jj reads it.
#[pyclass(name = "UserSettings", frozen, skip_from_py_object)]
#[derive(Clone)]
pub struct PyUserSettings(
    pub(crate) UserSettings,
    pub(crate) Vec<String>,
    pub(crate) Option<std::path::PathBuf>,
);

/// `Style` in jj's `formatter.rs`, with each colour as its config spells it.
#[derive(Default, serde::Deserialize)]
#[serde(default, rename_all = "kebab-case")]
struct ColorStyle {
    #[serde(deserialize_with = "deserialize_color")]
    fg: Option<String>,
    #[serde(deserialize_with = "deserialize_color")]
    bg: Option<String>,
    bold: Option<bool>,
    dim: Option<bool>,
    italic: Option<bool>,
    underline: Option<bool>,
    crossed_out: Option<bool>,
    reverse: Option<bool>,
}

impl ColorStyle {
    fn from_value(value: ConfigValue) -> Result<Self, toml_edit::de::Error> {
        if value.is_str() {
            Ok(Self {
                fg: deserialize_color(value.into_deserializer())?,
                ..Self::default()
            })
        } else if value.is_inline_table() {
            Self::deserialize(value.into_deserializer())
        } else {
            Err(toml_edit::de::Error::custom(format!(
                "invalid type: {}, expected a color name or a table of styles",
                value.type_name()
            )))
        }
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
        let dict = pyo3::types::PyDict::new(py);
        for (name, color) in [("fg", &self.fg), ("bg", &self.bg)] {
            if let Some(color) = color {
                dict.set_item(name, color)?;
            }
        }
        for (name, on) in [
            ("bold", self.bold),
            ("dim", self.dim),
            ("italic", self.italic),
            ("underline", self.underline),
            ("crossed_out", self.crossed_out),
            ("reverse", self.reverse),
        ] {
            if let Some(on) = on {
                dict.set_item(name, on)?;
            }
        }
        Ok(dict)
    }
}

fn deserialize_color<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<String>, D::Error> {
    let color = String::deserialize(deserializer)?;
    if is_color(&color) {
        Ok(Some(color))
    } else {
        Err(D::Error::custom(format!("Invalid color: {color}")))
    }
}

/// Whether jj's `color_for_string` takes `color`.
fn is_color(color: &str) -> bool {
    let base = color.strip_prefix("bright ").unwrap_or(color);
    let named = matches!(
        base,
        "black" | "red" | "green" | "yellow" | "blue" | "magenta" | "cyan" | "white"
    );
    let indexed = color
        .strip_prefix("ansi-color-")
        .filter(|index| *index == "0" || !index.starts_with('0'))
        .is_some_and(|index| index.parse::<u8>().is_ok());
    let hex = color.len() == 7
        && color
            .strip_prefix('#')
            .is_some_and(|digits| digits.chars().all(|c| c.is_ascii_hexdigit()));
    color == "default" || named || indexed || hex
}

fn config_key(key: &str) -> PyResult<jj_lib::config::ConfigNamePathBuf> {
    key.parse().map_err(|err| {
        crate::errors::ConfigError::new_err(format!("invalid config key `{key}`: {err}"))
    })
}

impl PyUserSettings {
    /// The value at dotted `key`, or `None` where no layer sets it.
    pub(crate) fn get_opt<T: serde::de::DeserializeOwned>(&self, key: &str) -> PyResult<Option<T>> {
        let path = config_key(key)?;
        match self.0.config().get::<T>(path) {
            Ok(value) => Ok(Some(value)),
            Err(jj_lib::config::ConfigGetError::NotFound { .. }) => Ok(None),
            Err(err) => Err(crate::errors::map_config_err(err)),
        }
    }

    /// Settings from `config`, with `warnings` from loading it plus one per
    /// deprecated setting, which is read under its new name, and one per
    /// alias declaration that does not load.
    pub(crate) fn from_config(
        mut config: jj_lib::config::StackedConfig,
        mut warnings: Vec<String>,
    ) -> PyResult<Self> {
        // `with_command_args` passes the warnings it already holds, and
        // the alias check sees the same base layers again.
        let migrated = crate::config::migrate(&mut config)?;
        for warning in migrated.into_iter().chain(crate::revset::alias_warnings(&config)?) {
            if !warnings.contains(&warning) {
                warnings.push(warning);
            }
        }
        let settings = UserSettings::from_config_and_home_dir(config, crate::config::home_dir())
            .map_err(crate::errors::map_config_err)?;
        Ok(Self(settings, warnings, None))
    }
}

#[pymethods]
impl PyUserSettings {
    /// Creates settings from jj's real config, the same way the `jj` CLI
    /// would see it in this environment: built-in defaults, `revset-aliases`
    /// (`trunk()`, `mutable()`, etc.), system config (`/etc/jj/config.toml`
    /// on Unix), hostname/username, user config (`~/.jjconfig.toml` /
    /// platform config dir), then `JJ_USER`/`JJ_EMAIL`/etc. env var
    /// overrides -- everything except repo/workspace config (which arrive
    /// through `for_repo`) and command-line `--config`/`--config-file`
    /// (which arrive through `with_command_args`).
    ///
    /// Pass `load_config=False` to skip all of that and get only jj_lib's
    /// own built-in defaults (empty user name/email, no revset aliases) --
    /// useful for hermetic tests that shouldn't depend on the machine's
    /// real jj config.
    ///
    /// Repo and workspace config need a repository to belong to, so they
    /// arrive through `for_repo` instead.
    #[new]
    #[pyo3(signature = (*, load_config=true))]
    fn new(load_config: bool) -> PyResult<Self> {
        let config = if load_config {
            crate::config::load_default_config().map_err(crate::errors::map_config_err)?
        } else {
            jj_lib::config::StackedConfig::with_defaults()
        };
        Self::from_config(config, Vec::new())
    }

    /// What jj would print as a warning while it loads this config: a
    /// scoped config it migrated or could not match, and each alias
    /// declaration it skipped. The settings are usable regardless.
    #[getter]
    fn warnings(&self) -> Vec<String> {
        self.1.clone()
    }

    /// The same config the `jj` CLI would see *inside this repository*:
    /// everything the constructor loads, plus the repo and workspace
    /// layers jj keeps under the user's own config directory.
    ///
    /// `repo_path` is `.jj/repo` (`Workspace.repo_path`), and
    /// `workspace_root` the directory holding `.jj`. Without these
    /// layers `immutable_heads()` set by `jj config set --repo` has no
    /// effect, and a rewrite real jj refuses goes through.
    #[staticmethod]
    fn for_repo(
        repo_path: std::path::PathBuf,
        workspace_root: std::path::PathBuf,
    ) -> PyResult<Self> {
        let (config, warnings) = crate::config::load_config_for_repo(&repo_path, &workspace_root)?;
        Self::from_config(config, warnings)
    }

    /// Returns these settings with `--config NAME=VALUE` /
    /// `--config-file PATH` layers applied, in the order given: each
    /// item is a `("config" | "config-file", text)` pair, mirroring the
    /// flags' argv order (interleavings included).
    ///
    /// Both spellings share the `CommandArg` source, which outranks every
    /// file and env layer, and layers of one source keep insertion order
    /// -- so each flag wins over every flag before it, whichever kind
    /// either is, exactly like the real CLI. Failures (a `--config`
    /// without `=`, an unreadable file, TOML that does not parse, a value
    /// whose type a setting rejects) raise `JjError` carrying the body of
    /// what `jj` prints, `Config error: ` prefix and help footer aside.
    ///
    /// Empty input clones without rebuilding, so a command given neither
    /// flag keeps its change-id RNG sequence (rebuilding would restart
    /// it -- `UserSettings::from_config_and_home_dir` seeds a fresh RNG).
    fn with_command_args(&self, args: Vec<(String, String)>) -> PyResult<Self> {
        if args.is_empty() {
            return Ok(Self(self.0.clone(), self.1.clone(), self.2.clone()));
        }
        let mut config = self.0.config().clone();
        for (kind, text) in &args {
            match kind.as_str() {
                "config" => {
                    let layer =
                        parse_config_pair(text).map_err(crate::errors::ConfigError::new_err)?;
                    config.add_layer(layer);
                }
                "config-file" => {
                    let path = std::path::PathBuf::from(text);
                    let content = std::fs::read_to_string(&path).map_err(|err| {
                        crate::errors::ConfigError::new_err(format!(
                            "Failed to read configuration file\n\
                             Caused by:\n\
                             1: Cannot access {}\n\
                             2: {err}",
                            path.display()
                        ))
                    })?;
                    let document: toml_edit::DocumentMut =
                        content.parse().map_err(|err: toml_edit::TomlError| {
                            crate::errors::ConfigError::new_err(format!(
                                "Configuration cannot be parsed as TOML document\n\
                                 Caused by: {err}\n\
                                 Hint: Check the config file: {}",
                                path.display()
                            ))
                        })?;
                    let mut layer = ConfigLayer::with_data(ConfigSource::CommandArg, document);
                    layer.path = Some(path);
                    config.add_layer(layer);
                }
                _ => {
                    return Err(crate::errors::ConfigError::new_err(format!(
                        "unknown config argument kind `{kind}`"
                    )));
                }
            }
        }
        let warnings = self.1.clone();
        let mut settings = Self::from_config(config, warnings)?;
        settings.2 = self.2.clone();
        Ok(settings)
    }

    /// These settings with `cwd` as the directory a relative path in a
    /// revset's fileset is read from, as jj reads it from its own
    /// working directory. Clones without rebuilding, so the change-id
    /// RNG carries on.
    fn with_cwd(&self, cwd: std::path::PathBuf) -> Self {
        Self(self.0.clone(), self.1.clone(), Some(cwd))
    }

    /// The directory `with_cwd` set, or `None`.
    #[getter]
    fn cwd(&self) -> Option<std::path::PathBuf> {
        self.2.clone()
    }

    #[getter]
    fn user_name(&self) -> &str {
        self.0.user_name()
    }

    #[getter]
    fn user_email(&self) -> &str {
        self.0.user_email()
    }

    #[getter]
    fn operation_hostname(&self) -> &str {
        self.0.operation_hostname()
    }

    #[getter]
    fn operation_username(&self) -> &str {
        self.0.operation_username()
    }

    /// The default signature (name + email + current timestamp).
    fn signature(&self) -> PySignature {
        self.0.signature().into()
    }

    /// Reads an arbitrary dotted config key (e.g. `"revsets.log"`,
    /// `"ui.default-command"`) as a string. Returns `None` if the key isn't
    /// set anywhere in the loaded config layers (including built-in
    /// defaults); raises `JjError` if it's set but isn't a string (e.g. a
    /// table or a list). No dedicated per-key getters exist elsewhere in
    /// this API on purpose -- this one generic accessor covers every
    /// string-valued config key a caller might need, the same way `jj`
    /// itself reads arbitrary config via `StackedConfig::get`.
    fn get_string(&self, key: &str) -> PyResult<Option<String>> {
        self.get_opt(key)
    }

    /// The value at dotted `key` as `jj config get` prints it: a string
    /// as itself, anything else (a table, an array, a number) in TOML
    /// syntax with its decoration trimmed. `None` where no layer sets it.
    fn get_value_text(&self, key: &str) -> PyResult<Option<String>> {
        let path = config_key(key)?;
        match self.0.get_value(path) {
            Ok(jj_lib::config::ConfigValue::String(v)) => Ok(Some(v.into_value())),
            Ok(value) => Ok(Some(value.decorated("", "").to_string())),
            Err(jj_lib::config::ConfigGetError::NotFound { .. }) => Ok(None),
            Err(err) => Err(crate::errors::map_config_err(err)),
        }
    }

    /// Reads an arbitrary dotted config key as a list of strings (e.g.
    /// `merge-tools.<name>.edit-args`). Returns `None` if unset anywhere;
    /// raises `JjError` if present but not a string list.
    fn get_string_list(&self, key: &str) -> PyResult<Option<Vec<String>>> {
        self.get_opt(key)
    }

    /// Reads an arbitrary dotted config key as a boolean (e.g.
    /// `merge-tools.<name>.merge-tool-edits-conflict-markers`). Returns
    /// `None` if unset anywhere; raises `JjError` if present but not a
    /// bool.
    fn get_bool(&self, key: &str) -> PyResult<Option<bool>> {
        self.get_opt(key)
    }

    /// Reads an arbitrary dotted config key as an integer (e.g.
    /// `run.jobs`). Returns `None` if unset anywhere; raises `JjError` if
    /// present but not an integer.
    fn get_int(&self, key: &str) -> PyResult<Option<i64>> {
        self.get_opt(key)
    }

    /// The names in the table at a dotted key, over every layer (e.g.
    /// `aliases`, or `fix.tools`). Empty if the table is unset anywhere.
    /// A name may need quotes to stand in a dotted key again.
    fn table_keys(&self, key: &str) -> PyResult<Vec<String>> {
        let path = config_key(key)?;
        Ok(self.0.config().table_keys(path).map(str::to_owned).collect())
    }

    /// The `colors` table as jj's formatter reads it: `(labels, style)` in
    /// table order, which breaks ties between rules. A style holds the
    /// attributes the rule sets: `fg` and `bg` (`"red"`, `"bright red"`,
    /// `"default"`, `"ansi-color-81"`, `"#ff1525"`), and `bold`, `dim`,
    /// `italic`, `underline`, `crossed_out` and `reverse`. Raises
    /// `ConfigError` for a value jj refuses.
    fn color_rules<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<Vec<(Vec<String>, Bound<'py, pyo3::types::PyDict>)>> {
        let config = self.0.config();
        config
            .table_keys("colors")
            .map(|key| {
                let style = config
                    .get_value_with(["colors", key], ColorStyle::from_value)
                    .map_err(crate::errors::map_config_err)?;
                let labels = key.split_whitespace().map(str::to_owned).collect();
                Ok((labels, style.to_dict(py)?))
            })
            .collect()
    }

    /// Every layer of the stacked config, lowest precedence first: the
    /// built-in defaults, system/user/repo/workspace files (whichever
    /// exist), then env overrides. Each layer carries its source name
    /// (`"default"`, `"user"`, ...), the file it was read from (if any),
    /// and its own entries as dotted-key to TOML-syntax-value strings.
    /// `jj config list` is built on this: `--include-defaults` keeps
    /// the default layers, `--include-overridden` keeps shadowed values,
    /// and `-T` templates see each value's source and path.
    fn config_layers(&self) -> PyResult<Vec<PyConfigLayer>> {
        self.0
            .config()
            .layers()
            .iter()
            .map(|layer| {
                let mut entries = Vec::new();
                flatten_layer(layer.data.as_table(), String::new(), &mut entries);
                Ok(PyConfigLayer {
                    source: layer.source.to_string(),
                    path: layer.path.as_ref().map(|p| p.display().to_string()),
                    entries,
                })
            })
            .collect()
    }

    fn __repr__(&self) -> String {
        format!("UserSettings({} <{}>)", self.user_name(), self.user_email())
    }
}
