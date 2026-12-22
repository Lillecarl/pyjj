//! What jj says when a revset, a fileset or a name pattern does not
//! parse: `Failed to parse <what>: <kind>`, every cause, and a hint.
//! Ported from `cli/src/command_error.rs`.

use std::error::Error;
use std::iter;

use pyo3::prelude::*;

use jj_lib::fileset::{FilePatternParseError, FilesetParseError, FilesetParseErrorKind};
use jj_lib::repo_path::RepoPathBuf;
use jj_lib::revset::{RevsetParseError, RevsetParseErrorKind};
use jj_lib::str_util::StringPatternParseError;
use jj_lib::ui_path::UiPathParseError;

use crate::errors::{JjError, error_causes};

pub(crate) const MAX_SIMILAR_NAMES: usize = 5;

fn message(what: &str, kind: impl std::fmt::Display, err: &dyn Error) -> String {
    format!("Failed to parse {what}: {kind}{}", error_causes(Some(err)))
}

/// A revset that does not parse, as a `RevsetParseError`.
pub(crate) fn revset(err: RevsetParseError) -> PyErr {
    crate::errors::RevsetParseError::new_err_hinted(
        message("revset", err.kind(), &err),
        revset_hint(&err).into_iter().collect(),
    )
}

/// `what` read by jj's revset parser, such as a name pattern.
pub(crate) fn pattern(what: &str, err: &RevsetParseError) -> PyErr {
    JjError::new_err_hinted(
        message(what, err.kind(), err),
        revset_hint(err).into_iter().collect(),
    )
}

pub(crate) fn fileset(err: FilesetParseError) -> PyErr {
    JjError::new_err_hinted(
        message("fileset", err.kind(), &err),
        fileset_hint(&err).into_iter().collect(),
    )
}

/// jj's `format_similarity_hint`.
fn similarity_hint(name: &str, candidates: &[String]) -> Option<String> {
    if candidates.is_empty() {
        return None;
    }
    let similar = jj_lib::dsl_util::take_most_similar(name, candidates, MAX_SIMILAR_NAMES);
    let quoted: Vec<String> = similar.iter().map(|name| format!("`{name}`")).collect();
    Some(did_you_mean(&quoted, candidates.len()))
}

/// `quoted` out of `total` candidates, in a sentence.
pub(crate) fn did_you_mean(quoted: &[String], total: usize) -> String {
    let names = quoted.join(", ");
    match total - quoted.len() {
        0 => format!("Did you mean {names}?"),
        n => format!("Did you mean {names}, or {n} others?"),
    }
}

fn revset_hint(err: &RevsetParseError) -> Option<String> {
    // Only for the bottom error, which is usually the root cause.
    let bottom = iter::successors(Some(err), |err| err.origin()).last()?;
    match bottom.kind() {
        RevsetParseErrorKind::SyntaxError => Some(
            "See https://docs.jj-vcs.dev/latest/revsets/ or use `jj help -k revsets` for revsets \
             syntax and how to quote symbols."
                .to_owned(),
        ),
        RevsetParseErrorKind::NotPostfixOperator {
            similar_op,
            description,
            ..
        }
        | RevsetParseErrorKind::NotInfixOperator {
            similar_op,
            description,
            ..
        } => Some(format!("Did you mean `{similar_op}` for {description}?")),
        RevsetParseErrorKind::NoSuchFunction { name, candidates } => {
            similarity_hint(name, candidates)
        }
        RevsetParseErrorKind::InvalidFunctionArguments { .. }
        | RevsetParseErrorKind::Expression(_) => source_hint(bottom),
        _ => None,
    }
}

fn fileset_hint(err: &FilesetParseError) -> Option<String> {
    match err.kind() {
        FilesetParseErrorKind::SyntaxError => Some(
            "See https://docs.jj-vcs.dev/latest/filesets/ or use `jj help -k filesets` for \
             filesets syntax and how to match file paths."
                .to_owned(),
        ),
        FilesetParseErrorKind::NoSuchFunction { name, candidates } => {
            similarity_hint(name, candidates)
        }
        FilesetParseErrorKind::InvalidArguments { .. } | FilesetParseErrorKind::Expression(_) => {
            source_hint(err)
        }
        _ => None,
    }
}

/// jj's `find_source_parse_error_hint`, for the errors a revset or a
/// fileset holds.
fn source_hint(err: &dyn Error) -> Option<String> {
    let source = err.source()?;
    if let Some(source) = source.downcast_ref::<FilePatternParseError>() {
        file_pattern_hint(source)
    } else if let Some(source) = source.downcast_ref::<FilesetParseError>() {
        fileset_hint(source)
    } else if let Some(source) = source.downcast_ref::<RevsetParseError>() {
        revset_hint(source)
    } else if let Some(StringPatternParseError::InvalidKind(_)) = source.downcast_ref() {
        Some(
            "Try prefixing with one of `exact:`, `glob:`, `regex:`, `substring:`, or one of these \
             with `-i` suffix added (e.g. `glob-i:`) for case-insensitive matching"
                .to_owned(),
        )
    } else {
        None
    }
}

fn file_pattern_hint(err: &FilePatternParseError) -> Option<String> {
    match err {
        FilePatternParseError::InvalidKind(_) => Some(
            "See https://docs.jj-vcs.dev/latest/filesets/#file-patterns or `jj help -k filesets` \
             for valid prefixes."
                .to_owned(),
        ),
        // Suggest root:"<path>" when the input reads as a repo-relative path.
        FilePatternParseError::UiPath(UiPathParseError::Fs(err)) => {
            RepoPathBuf::from_relative_path(&err.input)
                .ok()
                .map(|path| format!("Consider using root:{path:?} to specify repo-relative path"))
        }
        _ => None,
    }
}
