use jj_lib::ref_name::{RefName, RemoteName};
use jj_lib::revset::{self, RevsetDiagnostics, RevsetParseError};
use jj_lib::str_util::{StringExpression, StringMatcher};
use pyo3::prelude::*;

/// `parse_union_name_patterns` in jj's revset_util.rs.
pub fn parse_union(texts: &[String]) -> PyResult<StringExpression> {
    let mut diagnostics = RevsetDiagnostics::new();
    let expressions = texts
        .iter()
        .map(|text| revset::parse_string_expression(&mut diagnostics, text))
        .collect::<Result<_, _>>()
        .map_err(|err| crate::parse_errors::pattern("name pattern", &err))?;
    Ok(StringExpression::union_all(expressions))
}

/// The names of bookmarks, tags or remotes that any of `patterns`
/// selects, read by jj's own parser: glob by default, `exact:`,
/// `substring:`, `regex:` and their `-i` forms, joined with `|`, `&` and
/// `~`. Raises `JjError` for a pattern jj refuses.
#[pyclass(name = "NamePatterns", module = "pyjj_bindings", frozen)]
pub struct PyNamePatterns {
    expression: StringExpression,
    matcher: StringMatcher,
}

impl From<StringExpression> for PyNamePatterns {
    fn from(expression: StringExpression) -> Self {
        let matcher = expression.to_matcher();
        Self {
            expression,
            matcher,
        }
    }
}

#[pymethods]
impl PyNamePatterns {
    #[new]
    fn new(patterns: Vec<String>) -> PyResult<Self> {
        Ok(parse_union(&patterns)?.into())
    }

    /// Whether any pattern selects `name`.
    fn matches(&self, name: &str) -> bool {
        self.matcher.is_match(name)
    }

    /// The patterns that name one string exactly, in argument order. jj
    /// warns about those when they match nothing, and never about a glob.
    #[getter]
    fn exact_names(&self) -> Vec<&str> {
        self.expression.exact_strings().collect()
    }

    fn __repr__(&self) -> String {
        format!("NamePatterns({:?})", self.expression)
    }
}

/// Splits the names `track` and `untrack` take into patterns and
/// `NAME@REMOTE` symbols: `(patterns, [(name, remote), ...])`, with
/// `patterns` `None` when every argument is a symbol.
#[pyfunction]
pub fn parse_names_or_remote_symbols(
    texts: Vec<String>,
) -> PyResult<(Option<PyNamePatterns>, Vec<(String, String)>)> {
    let wrap = |err: RevsetParseError| crate::parse_errors::pattern("name pattern or remote symbol", &err);
    let mut diagnostics = RevsetDiagnostics::new();
    let mut expressions = Vec::new();
    let mut symbols = Vec::new();
    for text in &texts {
        let node = revset::parse_program(text).map_err(wrap)?;
        if let revset::ExpressionKind::RemoteSymbol(symbol) = node.kind {
            symbols.push((symbol.name.into_string(), symbol.remote.into_string()));
        } else {
            expressions
                .push(revset::expect_string_expression(&mut diagnostics, &node).map_err(wrap)?);
        }
    }
    let patterns =
        (!expressions.is_empty()).then(|| StringExpression::union_all(expressions).into());
    Ok((patterns, symbols))
}

/// One bookmark or tag name as a command line gives it: a revset symbol,
/// so a name with other characters is quoted. The reverse of
/// `format_ref_symbol`. `kind` names it in the error.
#[pyfunction]
#[pyo3(signature = (text, kind: "typing.Literal['bookmark', 'tag']"))]
pub fn parse_ref_symbol(text: &str, kind: &str) -> PyResult<String> {
    revset::parse_symbol(text)
        .map_err(|err| crate::parse_errors::pattern(&format!("{kind} name"), &err))
}

/// A bookmark or tag name as jj writes it in a message: quoted unless it
/// reads as a plain revset symbol. With `remote`, `NAME@REMOTE`.
#[pyfunction]
#[pyo3(signature = (name, remote=None))]
pub fn format_ref_symbol(name: &str, remote: Option<&str>) -> String {
    let name = RefName::new(name);
    match remote {
        Some(remote) => name.to_remote_symbol(RemoteName::new(remote)).to_string(),
        None => name.as_symbol().to_string(),
    }
}
