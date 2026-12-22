use futures::TryStreamExt as _;
use pyo3::prelude::*;

use jj_lib::backend::CommitId;
use jj_lib::graph::{GraphEdge, GraphEdgeType, TopoGroupedGraph};
use jj_lib::repo::Repo as _;
use jj_lib::revset::RevsetEvaluationError;
use renderdag::{Ancestor, GraphRowRenderer, Renderer};

use crate::commit::{PyCommit, PyReadonlyRepo};
use crate::errors::{map_backend_err, map_revset_eval_err};
use crate::ids::PyCommitId;
use crate::settings::PyUserSettings;

/// One edge in a `GraphNode`, pointing at an ancestor.
///
/// `edge_type` is `"direct"` (an actual parent, present in the revset's
/// result), `"indirect"` (the nearest *visible* ancestor, when one or more
/// intermediate commits were filtered out of the revset -- the same "line
/// skips past elided commits" behavior `jj log` itself draws), or
/// `"missing"` (an ancestor outside the revset's domain entirely, e.g. a
/// shallow/truncated history boundary).
#[pyclass(name = "GraphEdge", frozen, get_all, skip_from_py_object)]
#[derive(Clone)]
pub struct PyGraphEdge {
    pub(crate) target: PyCommitId,
    pub(crate) edge_type: String,
}

/// One row of `ReadonlyRepo.log_graph()`: a commit plus its edges to
/// whichever ancestors are relevant within the revset (see `GraphEdge`).
#[pyclass(name = "GraphNode", frozen, get_all, skip_from_py_object)]
#[derive(Clone)]
pub struct PyGraphNode {
    commit: PyCommit,
    edges: Vec<PyGraphEdge>,
}

/// One row of a grouped commit graph, as jj_lib streams it.
type GraphRow = (CommitId, Vec<GraphEdge<CommitId>>);

pub(crate) fn edge_type_str(edge_type: GraphEdgeType) -> &'static str {
    match edge_type {
        GraphEdgeType::Direct => "direct",
        GraphEdgeType::Indirect => "indirect",
        GraphEdgeType::Missing => "missing",
    }
}

/// `jj log`'s graph, structured: like `revset()`, but each commit comes
/// with edges to its relevant ancestors (see `GraphEdge`) instead of being
/// a flat list, and rows are topologically grouped (`jj_lib::graph::
/// TopoGroupedGraph`, the same primitive `cli/src/commands/log.rs` itself
/// uses) so a branch's commits stay contiguous rather than interleaving
/// with unrelated branches -- the same ordering `jj log` shows by default.
/// `limit`, if given, stops after that many rows (applied to the grouped
/// stream, same as `jj log -n`).
pub fn log_graph(
    repo: &PyReadonlyRepo,
    settings: &PyUserSettings,
    revision: &str,
    limit: Option<usize>,
    files: Option<&jj_lib::fileset::FilesetExpression>,
    prioritize: Option<&str>,
) -> PyResult<Vec<PyGraphNode>> {
    let repo_ref = repo.inner.as_ref();
    let resolved = crate::revset::resolve_revset(
        repo_ref,
        &repo.workspace_root,
        &repo.workspace_name,
        settings,
        revision,
        files,
    )?;
    let evaluated = resolved.clone().evaluate(repo_ref).map_err(map_revset_eval_err)?;
    let mut grouped = TopoGroupedGraph::new(evaluated.stream_graph(), |id| id);
    if let Some(prioritize) = prioritize {
        let prio = crate::revset::resolve_revset(
            repo_ref,
            &repo.workspace_root,
            &repo.workspace_name,
            settings,
            prioritize,
            None,
        )?
        // `prioritize_branch` panics on a commit outside the graph; jj
        // intersects the two the same way.
        .intersection(&resolved)
        .evaluate(repo_ref)
        .map_err(map_revset_eval_err)?;
        let ids: Vec<jj_lib::backend::CommitId> = pollster::block_on(prio.stream().try_collect())
            .map_err(map_revset_eval_err)?;
        for id in ids {
            grouped.prioritize_branch(id);
        }
    }
    let store = repo.inner.store();

    pollster::block_on(collect_nodes(
        store,
        &repo.inner,
        grouped.stream(),
        limit,
        |_| true,
    ))
}

/// The rows of a commit graph, at most `limit`, with the edges `keep`
/// accepts.
pub(crate) async fn collect_nodes(
    store: &std::sync::Arc<jj_lib::store::Store>,
    repo: &std::sync::Arc<jj_lib::repo::ReadonlyRepo>,
    rows: impl futures::Stream<Item = Result<GraphRow, RevsetEvaluationError>>,
    limit: Option<usize>,
    keep: impl Fn(&GraphEdge<CommitId>) -> bool,
) -> PyResult<Vec<PyGraphNode>> {
    let mut rows = std::pin::pin!(rows);
    let mut nodes = Vec::new();
    while limit.is_none_or(|limit| nodes.len() < limit)
        && let Some((commit_id, edges)) = rows.try_next().await.map_err(map_revset_eval_err)?
    {
        let inner = store
            .get_commit_async(&commit_id)
            .await
            .map_err(map_backend_err)?;
        nodes.push(PyGraphNode {
            commit: PyCommit {
                inner,
                _repo: Some(repo.clone()),
            },
            edges: edges
                .into_iter()
                .filter(&keep)
                .map(|edge| PyGraphEdge {
                    target: PyCommitId::from(edge.target),
                    edge_type: edge_type_str(edge.edge_type).to_string(),
                })
                .collect(),
        });
    }
    Ok(nodes)
}

/// jj's own graph drawing, as a stateful renderer.
///
/// jj does not draw its graph itself: it hands each row to Sapling's
/// `renderdag` crate, which owns the column bookkeeping and the box
/// glyphs. Reimplementing that would be a second drawing that agrees
/// with jj's only until one of them changes, so this binds the same
/// crate at the same version jj pins.
///
/// The renderer is stateful and rows must arrive in order, exactly as
/// in jj's `SaplingGraphLog::add_node`. `next_row` returns the whole
/// rendered row -- graph column and message laid out together, ending
/// in a newline -- because renderdag decides how many lines a row takes
/// and where the message sits among them.
#[pyclass(name = "GraphRenderer", unsendable)]
pub struct PyGraphRenderer {
    inner: Box<dyn Renderer<String, Output = String>>,
}

/// The edges of one row, as `(target, edge_type)` pairs. See
/// `GraphEdge` for the three types.
fn to_ancestors(parents: Vec<(String, String)>) -> Vec<Ancestor<String>> {
    parents
        .into_iter()
        .map(|(target, edge_type)| match edge_type.as_str() {
            "indirect" => Ancestor::Ancestor(target),
            "missing" => Ancestor::Anonymous,
            _ => Ancestor::Parent(target),
        })
        .collect()
}

#[pymethods]
impl PyGraphRenderer {
    /// `style` is jj's `ui.graph.style`: `"curved"` (the default),
    /// `"square"`, `"ascii"` or `"ascii-large"`.
    #[new]
    #[pyo3(signature = (style: "typing.Literal['curved', 'square', 'ascii', 'ascii-large']" = "curved"))]
    fn new(style: &str) -> PyResult<Self> {
        let builder = GraphRowRenderer::new().output().with_min_row_height(0);
        let inner: Box<dyn Renderer<String, Output = String>> = match style {
            "ascii" => Box::new(builder.build_ascii()),
            "ascii-large" => Box::new(builder.build_ascii_large()),
            "curved" => Box::new(builder.build_box_drawing()),
            "square" => Box::new(builder.build_box_drawing().with_square_glyphs()),
            other => {
                return Err(crate::errors::JjError::new_err(format!(
                    "unknown graph style `{other}`"
                )));
            }
        };
        Ok(Self { inner })
    }

    /// How wide the graph column is for a row, which is what jj
    /// subtracts from the terminal width before wrapping the message.
    fn width(&self, node: String, parents: Vec<(String, String)>) -> u64 {
        let ancestors = to_ancestors(parents);
        self.inner.width(Some(&node), Some(&ancestors))
    }

    /// One row: the node, its edges, the glyph to draw it with, and the
    /// text to lay beside it.
    fn next_row(
        &mut self,
        node: String,
        parents: Vec<(String, String)>,
        glyph: String,
        text: String,
    ) -> String {
        self.inner
            .next_row(node, to_ancestors(parents), glyph, text)
    }
}
