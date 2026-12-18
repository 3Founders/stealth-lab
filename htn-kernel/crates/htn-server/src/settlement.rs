//! Settlement: who gets paid, and how long the run stays disputable.
//!
//! ## The dispute window is a function of *how* the run was verified
//!
//! A run whose `## Verify` steps are a `.wasm` module and inline `assert:` is arithmetic a machine
//! can re-run; a 24-hour window is enough to notice a wrong answer. A run verified by a model, an
//! agent, or a person is a judgement, and judgements are contestable for longer — 72 hours. The
//! same window applies to any run above ₹25,000, because a large invoice deserves a second look.
//!
//! ## Royalties follow the causal DAG, not a flat table
//!
//! A child run records `parent_run_id` and `parent_budget_frame`. Walking those edges from the root
//! gives the tree of documents a single purchase actually paid for. Each node keeps the margin it
//! did not hand to a child: `locked - settled - refunded - sliced_out`. Summing the nodes gives
//! `root.locked - all spend`, which is exactly the money the run kept.
//!
//! ## Honest scope
//!
//! This computes shares; it does not move money. It also trusts the documents it is given — a
//! caller that can write an arbitrary `workspace.html` can claim an arbitrary margin. The escrow
//! ledger is append-only and the documents are content-addressed by the store, which is what makes
//! that trust reasonable in a deployment and not in a test.

use std::collections::HashMap;

use htn_core::blackboard::BlackboardDoc;
use htn_core::escrow::{self, EscrowEvent};
use htn_core::parser::Workflow;

/// 24 hours for a machine-checkable run, 72 for a judgement or a large sum.
pub fn dispute_window(goal: Option<&Workflow>, has_human_step: bool, locked_inr: f64) -> u32 {
    if has_human_step || locked_inr > 25_000.0 {
        return 72;
    }
    match goal {
        Some(goal) if verify_is_judgement(goal) => 72,
        _ => 24,
    }
}

/// A verify step is a judgement when it is not a `.wasm` module or an inline assertion.
pub fn verify_is_judgement(goal: &Workflow) -> bool {
    goal.steps.iter().any(|step| {
        let url = step.url.as_str();
        if url.is_empty() {
            // An assert-only step is arithmetic.
            return false;
        }
        let path = url.split(['?', '#']).next().unwrap_or("");
        if path.ends_with(".wasm") {
            return false;
        }
        url.starts_with("langserve+")
            || url.starts_with("a2a+")
            || url.starts_with("mcp+")
            || url.starts_with("http://")
            || url.starts_with("https://")
            || url.starts_with("htn://human")
    })
}

/// The margin a run kept for itself: what it locked, minus what it spent, refunded or handed down.
pub fn own_margin_inr(doc: &BlackboardDoc) -> f64 {
    let mut sliced_out = 0.0;
    for event in &doc.escrow_events {
        if let EscrowEvent::SubBudgetSliced {
            parent_frame,
            amount_inr,
            ..
        } = event
        {
            if parent_frame == escrow::ROOT_FRAME {
                sliced_out += *amount_inr;
            }
        }
    }
    round2(
        escrow::locked_inr(doc) - escrow::settled_inr(doc) - escrow::refunded_inr(doc) - sliced_out,
    )
}

/// One node of the causal tree.
#[derive(Clone, Debug, PartialEq)]
pub struct RunNode {
    pub run_id: String,
    pub parent_run_id: Option<String>,
    pub parent_budget_frame: Option<String>,
    pub margin_inr: f64,
    pub depth: u32,
}

/// Rebuild the tree from the documents' own `parent_run_id` / `parent_budget_frame` metadata.
pub fn tree(docs: &[BlackboardDoc]) -> Vec<RunNode> {
    let parents: HashMap<&str, &BlackboardDoc> = docs
        .iter()
        .map(|doc| (doc.run_id.as_str(), doc))
        .collect();

    docs.iter()
        .map(|doc| {
            let mut depth = 0u32;
            let mut cursor = doc;
            // Walk up until the root, with a bound so a cycle cannot hang settlement.
            while let Some(parent) = cursor.parent_run_id.as_deref().and_then(|id| parents.get(id)) {
                depth += 1;
                if depth > htn_core::engine::MAX_DEPTH {
                    break;
                }
                cursor = parent;
            }
            RunNode {
                run_id: doc.run_id.clone(),
                parent_run_id: doc.parent_run_id.clone(),
                parent_budget_frame: doc.parent_budget_frame.clone(),
                margin_inr: own_margin_inr(doc),
                depth,
            }
        })
        .collect()
}

#[derive(Clone, Debug, PartialEq)]
pub struct RoyaltyShare {
    pub run_id: String,
    pub author: String,
    pub amount_inr: f64,
}

/// The read graph, as weights for [`royalties`]: `run_id -> [(author, weight)]`.
///
/// For every child document, each field the *spawning step* declared as an output and the child
/// actually produced is one unit of weight for that field's author. That is the edge "the parent
/// read the child's output", derived from data the engine already records — no Shapley, which needs
/// subset re-evaluation a third-party tool cannot provide.
///
/// A node with no children has no weights and keeps its own margin: only a margin a parent earned
/// *from a child's output* is shared with that child's author.
pub fn read_graph_weights(docs: &[BlackboardDoc]) -> HashMap<String, Vec<(String, f64)>> {
    let by_run: HashMap<&str, &BlackboardDoc> =
        docs.iter().map(|doc| (doc.run_id.as_str(), doc)).collect();

    let mut weights: HashMap<String, Vec<(String, f64)>> = HashMap::new();
    for child in docs {
        let (Some(parent_id), Some(frame)) = (
            child.parent_run_id.as_deref(),
            child.parent_budget_frame.as_deref(),
        ) else {
            continue;
        };
        let Some(parent) = by_run.get(parent_id) else {
            continue;
        };
        let spawn_coord = htn_core::StepCoord::parse(frame).ok();
        let Some(spawn_coord) = spawn_coord else {
            continue;
        };
        let Some(step) = parent.steps.get(&spawn_coord) else {
            continue;
        };
        for key in &step.writes {
            let Some(field) = child.fields.get(key) else {
                continue;
            };
            // An input field is authored by "input": the child did not produce it, so reading it is
            // not an edge in the causal graph.
            if field.author == "input" {
                continue;
            }
            let entry = weights.entry(parent.run_id.clone()).or_default();
            match entry.iter_mut().find(|(author, _)| author == &field.author) {
                Some((_, weight)) => *weight += 1.0,
                None => entry.push((field.author.clone(), 1.0)),
            }
        }
    }
    weights
}

/// Split each node's margin across that node's creators, in proportion to their weights.
pub fn royalties(nodes: &[RunNode], weights: &HashMap<String, Vec<(String, f64)>>) -> Vec<RoyaltyShare> {
    let mut shares = Vec::new();
    for node in nodes {
        let Some(authors) = weights.get(&node.run_id) else {
            continue;
        };
        let total: f64 = authors.iter().map(|(_, weight)| weight.max(0.0)).sum();
        if total <= 0.0 {
            continue;
        }
        for (author, weight) in authors {
            shares.push(RoyaltyShare {
                run_id: node.run_id.clone(),
                author: author.clone(),
                amount_inr: round2(node.margin_inr * weight.max(0.0) / total),
            });
        }
    }
    shares
}

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}

#[cfg(test)]
mod tests {
    use super::*;
    use htn_core::blackboard::{FieldEntry, StepRecord, StepStatus};
    use htn_core::escrow::EscrowEvent;
    use htn_core::parser::{Sensitivity, StepCoord};

    fn field(value: f64, author: &str) -> FieldEntry {
        FieldEntry {
            value: serde_json::json!(value),
            label: "x".to_string(),
            section: "outputs".to_string(),
            sensitivity: Sensitivity::Public,
            integrity: htn_core::Integrity::Trusted,
            author: author.to_string(),
            pinned: false,
            media_type: None,
            origin: None,
            partial: false,
            output_hash: None,
        }
    }

    fn step(coord: &str, writes: &[&str]) -> (StepCoord, StepRecord) {
        let coord = StepCoord::parse(coord).expect("a coordinate");
        (
            coord.clone(),
            StepRecord {
                coord,
                label: "spawn".to_string(),
                status: StepStatus::Done {
                    completed_at_ms: 1,
                    actual_cost_inr: 0.0,
                },
                depends_on: Vec::new(),
                reads: Vec::new(),
                writes: writes.iter().map(|w| w.to_string()).collect(),
                fallback_used: false,
            },
        )
    }

    /// A parent that kept ₹5 and a child that produced the fields the parent's step declares.
    fn parent_and_child() -> (BlackboardDoc, BlackboardDoc) {
        let mut parent = BlackboardDoc::new("run-parent", "Parent", "p", None);
        parent.escrow_events.push(EscrowEvent::RunLocked {
            total_inr: 10.0,
            at_ms: 1,
        });
        parent.escrow_events.push(EscrowEvent::SubBudgetSliced {
            parent_frame: "0".to_string(),
            child_frame: "1".to_string(),
            amount_inr: 5.0,
        });
        let (coord, record) = step("1", &["total", "tax"]);
        parent.steps.insert(coord, record);

        let mut child = BlackboardDoc::new("run-child", "Child", "c", None);
        child.parent_run_id = Some("run-parent".to_string());
        child.parent_budget_frame = Some("1".to_string());
        child.fields.insert("total".to_string(), field(100.0, "alice"));
        child.fields.insert("tax".to_string(), field(18.0, "alice"));
        child
            .fields
            .insert("input_only".to_string(), field(1.0, "input"));
        (parent, child)
    }

    #[test]
    fn the_read_graph_is_the_edge_from_a_parent_step_to_the_child_fields_it_wrote() {
        let (parent, child) = parent_and_child();
        let weights = read_graph_weights(&[parent.clone(), child.clone()]);
        let authors = weights.get("run-parent").expect("the parent has an edge");
        assert_eq!(
            authors,
            &vec![("alice".to_string(), 2.0)],
            "two fields read, one author, two units of weight"
        );
        assert!(
            !weights.contains_key("run-child"),
            "a child with no children of its own shares nothing: {weights:?}"
        );
    }

    #[test]
    fn royalties_follow_the_read_graph_and_never_exceed_the_parent_margin() {
        let (parent, child) = parent_and_child();
        let docs = vec![parent, child];
        let nodes = tree(&docs);
        let parent_node = nodes
            .iter()
            .find(|node| node.run_id == "run-parent")
            .expect("the parent node");
        // locked 10, sliced 5 out, nothing settled: the parent kept 5.
        assert_eq!(parent_node.margin_inr, 5.0);

        let shares = royalties(&nodes, &read_graph_weights(&docs));
        let total: f64 = shares.iter().map(|share| share.amount_inr).sum();
        assert_eq!(shares.len(), 1, "{shares:?}");
        assert_eq!(shares[0].author, "alice");
        assert_eq!(shares[0].amount_inr, 5.0, "the whole margin was earned on it");
        assert!(
            total <= parent_node.margin_inr + 1e-9,
            "attribution is capped at the parent's own margin"
        );
    }

    #[test]
    fn two_children_split_the_parent_margin_by_fields_read() {
        let (mut parent, child) = parent_and_child();
        let (coord, record) = step("2", &["other"]);
        parent.steps.insert(coord, record);

        let mut second = BlackboardDoc::new("run-child-2", "Child two", "c2", None);
        second.parent_run_id = Some("run-parent".to_string());
        second.parent_budget_frame = Some("2".to_string());
        second.fields.insert("other".to_string(), field(7.0, "bob"));

        let docs = vec![parent, child, second];
        let nodes = tree(&docs);
        let shares = royalties(&nodes, &read_graph_weights(&docs));
        let total: f64 = shares.iter().map(|share| share.amount_inr).sum();
        // Two fields from alice, one from bob: 5 * 2/3 and 5 * 1/3.
        assert_eq!(shares.len(), 2, "{shares:?}");
        assert_eq!(total, 5.0, "the shares sum to the margin, never past it");
        let alice = shares.iter().find(|s| s.author == "alice").unwrap();
        let bob = shares.iter().find(|s| s.author == "bob").unwrap();
        assert!((alice.amount_inr - 3.33).abs() < 0.01, "{alice:?}");
        assert!((bob.amount_inr - 1.67).abs() < 0.01, "{bob:?}");
    }
}
