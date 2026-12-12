//! Escrow: one locked budget per run, sliced recursively, held per step, settled once.
//!
//! The ledger is an append-only list of events on the blackboard, never a mutable balance. A
//! balance is *derived* from the events (`inflow - active holds - settled - sliced out`), which
//! means the number in the document and the number the kernel enforces cannot disagree, and a
//! `workspace.html` handed to an accountant replays to the same figure.
//!
//! Frames are strings. Frame `"0"` is the run; a sub-workflow gets a frame named after the step
//! that spawned it. Slicing a sub-budget is a real transfer: the parent can no longer spend it,
//! so a runaway child cannot overdraw the run it belongs to.
//!
//! ## Honest scope
//!
//! This is arithmetic over declared amounts, not a payment rail. `settle_step` records what a
//! step says it cost and refuses anything above its hold; it does not verify that claim, and it
//! does not move money. The host does that, and the events here are the instruction it follows.

use serde::{Deserialize, Serialize};

use crate::blackboard::{BlackboardDoc, StepStatus};
use crate::parser::StepCoord;
use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

/// The root frame: the run itself.
pub const ROOT_FRAME: &str = "0";

/// A creator's share of the margin. Weights are relative; the amounts are absolute.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct RoyaltySplit {
    pub author: String,
    pub weight: f64,
    pub amount_inr: f64,
}

#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum EscrowEvent {
    RunLocked {
        total_inr: f64,
        at_ms: u64,
    },
    SubBudgetSliced {
        parent_frame: String,
        child_frame: String,
        amount_inr: f64,
    },
    /// Unused or rolled-back child slice returned to the parent frame's available budget.
    SubBudgetReturned {
        parent_frame: String,
        child_frame: String,
        amount_inr: f64,
    },
    StepReserved {
        frame_id: String,
        step: StepCoord,
        amount_inr: f64,
    },
    StepSettled {
        frame_id: String,
        step: StepCoord,
        reserved_inr: f64,
        actual_inr: f64,
        payee: String,
    },
    /// A hold given back without spending it: a failed step, or one rerouted to its fallback.
    StepReservationReleased {
        frame_id: String,
        step: StepCoord,
        amount_inr: f64,
    },
    RunReleased {
        net_margin_inr: f64,
        spent_inr: f64,
        dispute_window_hours: u32,
        royalty_splits: Vec<RoyaltySplit>,
        at_ms: u64,
    },
    RunRefunded {
        amount_inr: f64,
        reason: String,
        at_ms: u64,
    },
}

// ------------------------------------------------------------------ balances

pub fn locked_inr(doc: &BlackboardDoc) -> f64 {
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::RunLocked { total_inr, .. } => Some(*total_inr),
            _ => None,
        })
        .sum()
}

pub fn settled_inr(doc: &BlackboardDoc) -> f64 {
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::StepSettled { actual_inr, .. } => Some(*actual_inr),
            _ => None,
        })
        .sum()
}

/// What a delegated step's child spent, as the parent recorded it when the step completed.
///
/// The parent does not settle a delegated step — the slice already took the money — so its own
/// `StepSettled` events do not include the child's spend. A budget bar that showed only
/// `settled_inr` would tell a person the child was free.
pub fn delegated_spent_inr(doc: &BlackboardDoc) -> f64 {
    let sliced: std::collections::HashSet<&str> = doc
        .escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetSliced { child_frame, .. } => Some(child_frame.as_str()),
            _ => None,
        })
        .collect();
    doc.steps
        .iter()
        .filter(|(coord, _)| sliced.contains(coord.raw_id.as_str()))
        .filter_map(|(_, record)| match &record.status {
            StepStatus::Done {
                actual_cost_inr, ..
            } => Some(*actual_cost_inr),
            _ => None,
        })
        .sum()
}

/// What the run spent in total: its own settlements plus its children's.
pub fn spent_inr(doc: &BlackboardDoc) -> f64 {
    round2(settled_inr(doc) + delegated_spent_inr(doc))
}

pub fn released_inr(doc: &BlackboardDoc) -> f64 {
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::RunReleased {
                net_margin_inr, ..
            } => Some(*net_margin_inr),
            _ => None,
        })
        .sum()
}

pub fn refunded_inr(doc: &BlackboardDoc) -> f64 {
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::RunRefunded { amount_inr, .. } => Some(*amount_inr),
            _ => None,
        })
        .sum()
}

fn frame_inflow(doc: &BlackboardDoc, frame: &str) -> f64 {
    if frame == ROOT_FRAME {
        return locked_inr(doc);
    }
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetSliced {
                child_frame,
                amount_inr,
                ..
            } if child_frame == frame => Some(*amount_inr),
            _ => None,
        })
        .sum()
}

fn frame_sliced_out(doc: &BlackboardDoc, frame: &str) -> f64 {
    let sliced: f64 = doc
        .escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetSliced {
                parent_frame,
                amount_inr,
                ..
            } if parent_frame == frame => Some(*amount_inr),
            _ => None,
        })
        .sum();
    let returned: f64 = doc
        .escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetReturned {
                parent_frame,
                amount_inr,
                ..
            } if parent_frame == frame => Some(*amount_inr),
            _ => None,
        })
        .sum();
    (sliced - returned).max(0.0)
}

fn frame_settled(doc: &BlackboardDoc, frame: &str) -> f64 {
    doc.escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::StepSettled {
                frame_id,
                actual_inr,
                ..
            } if frame_id == frame => Some(*actual_inr),
            _ => None,
        })
        .sum()
}

/// Holds that are live right now: reserved, not yet settled or given back.
pub fn active_reservation(doc: &BlackboardDoc, frame: &str, coord: &StepCoord) -> Option<f64> {
    let mut live: Option<f64> = None;
    for event in &doc.escrow_events {
        match event {
            EscrowEvent::StepReserved {
                frame_id,
                step,
                amount_inr,
            } if frame_id == frame && step == coord => live = Some(*amount_inr),
            EscrowEvent::StepSettled { frame_id, step, .. }
            | EscrowEvent::StepReservationReleased { frame_id, step, .. }
                if frame_id == frame && step == coord =>
            {
                live = None
            }
            _ => {}
        }
    }
    live
}

pub fn reserved_active(doc: &BlackboardDoc, frame: &str) -> f64 {
    let mut live: Vec<(StepCoord, f64)> = Vec::new();
    for event in &doc.escrow_events {
        match event {
            EscrowEvent::StepReserved {
                frame_id,
                step,
                amount_inr,
            } if frame_id == frame => {
                live.retain(|(coord, _)| coord != step);
                live.push((step.clone(), *amount_inr));
            }
            EscrowEvent::StepSettled { frame_id, step, .. }
            | EscrowEvent::StepReservationReleased { frame_id, step, .. }
                if frame_id == frame =>
            {
                live.retain(|(coord, _)| coord != step);
            }
            _ => {}
        }
    }
    live.iter().map(|(_, amount)| amount).sum()
}

/// What is left to spend in a frame: inflow minus live holds, settled spend and slices handed on.
pub fn available_inr(doc: &BlackboardDoc, frame: &str) -> f64 {
    round2(
        frame_inflow(doc, frame)
            - reserved_active(doc, frame)
            - frame_settled(doc, frame)
            - frame_sliced_out(doc, frame),
    )
}

// ---------------------------------------------------------------- operations

pub fn lock_run(doc: &mut BlackboardDoc, total_inr: f64, now_ms: u64) -> Result<()> {
    if !total_inr.is_finite() || total_inr < 0.0 {
        return Err(KernelError::InvalidDocument(format!(
            "cannot lock an invalid or negative budget ({total_inr})"
        )));
    }
    if doc
        .escrow_events
        .iter()
        .any(|event| matches!(event, EscrowEvent::RunLocked { .. }))
    {
        return Err(KernelError::IllegalTransition {
            coord: ROOT_FRAME.to_string(),
            detail: "the run budget is already locked".to_string(),
        });
    }
    doc.escrow_events.push(EscrowEvent::RunLocked { total_inr, at_ms: now_ms });
    Ok(())
}

/// Move `amount_inr` from a parent frame to a child frame. The parent can no longer spend it.
pub fn slice_sub_budget(
    doc: &mut BlackboardDoc,
    parent_frame: &str,
    child_frame: &str,
    amount_inr: f64,
) -> Result<()> {
    if !amount_inr.is_finite() || amount_inr < 0.0 {
        return Err(KernelError::InvalidDocument(format!(
            "a sub-budget must be a finite, non-negative amount ({amount_inr})"
        )));
    }
    let available = available_inr(doc, parent_frame);
    if amount_inr > available + 1e-9 {
        return Err(KernelError::BudgetExhausted {
            frame: parent_frame.to_string(),
            requested: amount_inr,
            available,
        });
    }
    doc.escrow_events.push(EscrowEvent::SubBudgetSliced {
        parent_frame: parent_frame.to_string(),
        child_frame: child_frame.to_string(),
        amount_inr,
    });
    Ok(())
}

/// Return unused or rolled-back sub-budget from `child_frame` back to `parent_frame`.
/// Clamped to the net outstanding slice so a child can never inflate its parent's budget.
pub fn return_sub_budget(
    doc: &mut BlackboardDoc,
    parent_frame: &str,
    child_frame: &str,
    amount_inr: f64,
) -> Result<f64> {
    if !amount_inr.is_finite() || amount_inr < 0.0 {
        return Err(KernelError::InvalidDocument(format!(
            "a returned sub-budget must be finite and non-negative ({amount_inr})"
        )));
    }
    let sliced: f64 = doc
        .escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetSliced {
                parent_frame: p,
                child_frame: c,
                amount_inr: a,
            } if p == parent_frame && c == child_frame => Some(*a),
            _ => None,
        })
        .sum();
    let already_returned: f64 = doc
        .escrow_events
        .iter()
        .filter_map(|event| match event {
            EscrowEvent::SubBudgetReturned {
                parent_frame: p,
                child_frame: c,
                amount_inr: a,
            } if p == parent_frame && c == child_frame => Some(*a),
            _ => None,
        })
        .sum();
    let outstanding = (sliced - already_returned).max(0.0);
    let to_return = round2(amount_inr.min(outstanding));
    if to_return <= 0.0 {
        return Ok(0.0);
    }
    doc.escrow_events.push(EscrowEvent::SubBudgetReturned {
        parent_frame: parent_frame.to_string(),
        child_frame: child_frame.to_string(),
        amount_inr: to_return,
    });
    Ok(to_return)
}

/// Hold `max_inr` for a step. Idempotent: asking twice for the same step keeps one hold.
pub fn reserve_step(
    doc: &mut BlackboardDoc,
    frame: &str,
    step: &StepCoord,
    max_inr: f64,
) -> Result<()> {
    // A `NaN` compares false against every bound, so it slipped past the availability check and poisoned the
    // frame's arithmetic; a negative amount would *credit* the budget. Neither is a cost.
    if !max_inr.is_finite() || max_inr < 0.0 {
        return Err(KernelError::Pricing(format!(
            "step {}: a reservation must be a finite, non-negative amount, got {max_inr}",
            step.raw_id
        )));
    }
    if active_reservation(doc, frame, step).is_some() {
        return Ok(());
    }
    let available = available_inr(doc, frame);
    if max_inr > available + 1e-9 {
        return Err(KernelError::BudgetExhausted {
            frame: frame.to_string(),
            requested: max_inr,
            available,
        });
    }
    doc.escrow_events.push(EscrowEvent::StepReserved {
        frame_id: frame.to_string(),
        step: step.clone(),
        amount_inr: max_inr,
    });
    Ok(())
}

/// Close a hold at what the step actually cost. Anything unused goes back to the frame.
pub fn settle_step(
    doc: &mut BlackboardDoc,
    frame: &str,
    step: &StepCoord,
    actual_inr: f64,
    payee: &str,
) -> Result<()> {
    let reserved = active_reservation(doc, frame, step).ok_or_else(|| KernelError::NoReservation {
        frame: frame.to_string(),
        coord: step.raw_id.clone(),
    })?;
    // The same rule as a reservation: `NaN` defeats `>` and a negative settlement would refund money that was
    // never held. A settle is a cost, and a cost is finite and non-negative.
    if !actual_inr.is_finite() || actual_inr < 0.0 {
        return Err(KernelError::Pricing(format!(
            "step {}: a settlement must be a finite, non-negative amount, got {actual_inr}",
            step.raw_id
        )));
    }
    if actual_inr > reserved + 1e-9 {
        return Err(KernelError::SettlementExceedsReservation {
            coord: step.raw_id.clone(),
            actual: actual_inr,
            reserved,
        });
    }
    doc.escrow_events.push(EscrowEvent::StepSettled {
        frame_id: frame.to_string(),
        step: step.clone(),
        reserved_inr: reserved,
        actual_inr,
        payee: payee.to_string(),
    });
    Ok(())
}

/// Give a hold back without spending it.
pub fn release_reservation(doc: &mut BlackboardDoc, frame: &str, step: &StepCoord) -> Result<()> {
    match active_reservation(doc, frame, step) {
        Some(amount_inr) => {
            doc.escrow_events.push(EscrowEvent::StepReservationReleased {
                frame_id: frame.to_string(),
                step: step.clone(),
                amount_inr,
            });
            Ok(())
        }
        // Nothing held is not an error: a step can fail before it was ever reserved.
        None => Ok(()),
    }
}

/// Close the run: compute the margin, choose the dispute window, and split the royalties.
///
/// The window is 72 hours when a person was part of the run or the run was large (over ₹25,000);
/// 24 hours otherwise. That asymmetry is deliberate: a human review and a large sum both deserve
/// a longer chance to be disputed.
pub fn release_run(
    doc: &mut BlackboardDoc,
    has_human_step: bool,
    authors: &[(String, f64)],
    now_ms: u64,
) -> Result<(f64, u32)> {
    if doc
        .escrow_events
        .iter()
        .any(|event| matches!(event, EscrowEvent::RunReleased { .. }))
    {
        return Err(KernelError::IllegalTransition {
            coord: ROOT_FRAME.to_string(),
            detail: "the run has already been released".to_string(),
        });
    }
    let locked = locked_inr(doc);
    let spent = spent_inr(doc);
    let net = round2((locked - spent).max(0.0));
    let dispute_window_hours = if has_human_step || locked > 25_000.0 {
        72
    } else {
        24
    };

    let total_weight: f64 = authors.iter().map(|(_, weight)| weight.max(0.0)).sum();
    let royalty_splits = if total_weight > 0.0 {
        authors
            .iter()
            .map(|(author, weight)| RoyaltySplit {
                author: author.clone(),
                weight: *weight,
                amount_inr: round2(net * weight.max(0.0) / total_weight),
            })
            .collect()
    } else {
        Vec::new()
    };

    doc.escrow_events.push(EscrowEvent::RunReleased {
        net_margin_inr: net,
        spent_inr: spent,
        dispute_window_hours,
        royalty_splits,
        at_ms: now_ms,
    });
    Ok((net, dispute_window_hours))
}

/// Refund everything that was not spent. Returns the amount refunded, or `0.0` when this run was already refunded.
///
/// Idempotent on purpose: a rollback can be reached from the worker, from a route, and from a retried claim, and two
/// refunds for one run is money leaving twice.
pub fn rollback_and_refund(doc: &mut BlackboardDoc, reason: &str, now_ms: u64) -> Result<f64> {
    if doc
        .escrow_events
        .iter()
        .any(|event| matches!(event, EscrowEvent::RunRefunded { .. }))
    {
        return Ok(0.0);
    }
    let amount = round2((locked_inr(doc) - spent_inr(doc)).max(0.0));
    doc.escrow_events.push(EscrowEvent::RunRefunded {
        amount_inr: amount,
        reason: reason.to_string(),
        at_ms: now_ms,
    });
    Ok(amount)
}

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}
