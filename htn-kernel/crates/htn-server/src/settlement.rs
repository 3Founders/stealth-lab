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
