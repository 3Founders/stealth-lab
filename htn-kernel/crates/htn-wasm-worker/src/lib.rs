//! The JavaScript API a page calls.
//!
//! A run is a handle: create it, tick it, answer what it asks. The host loop is the same one the
//! server runs, written for a page:
//!
//! ```js
//! import init, { create_run, tick, complete, workspace_html } from "./htn_wasm_worker.js";
//! await init();
//!
//! const run = create_run(procedureText, goalText ?? null, { raw_text: "…" });
//! for (;;) {
//!   const action = tick(run);
//!   if (action.kind === "invoke") {
//!     const output = await __htnRunWasm(action.url, action.inputs); // or fetch()
//!     complete(run, action.coord, output, action.max_cost_inr);
//!   } else if (action.kind === "done" || action.kind === "idle") {
//!     break;
//!   }
//! }
//! document.body.innerHTML = workspace_html(run);
//! ```
//!
//! `.wasm` steps are the only ones the page cannot do itself, which is why they are the only ones
//! the shim owns. Everything else is `fetch`, and `BrowserHal` already knows how to do that.

#![cfg(target_arch = "wasm32")]

pub mod browser_hal;

use htn_core::blackboard::BlackboardDoc;
use htn_core::parser::{parse_goal, parse_procedure};
use htn_core::{Engine, KernelAction, StepCoord};
use indexmap::IndexMap;
use serde_json::{json, Value};
use wasm_bindgen::prelude::*;

use crate::browser_hal::BrowserHal;

/// One run, held by JavaScript.
#[wasm_bindgen]
pub struct RunHandle {
    engine: Engine,
    doc: BlackboardDoc,
    hal: BrowserHal,
}

#[wasm_bindgen]
pub fn create_run(
    procedure: &str,
    goal: Option<String>,
    inputs: JsValue,
) -> Result<RunHandle, JsValue> {
    let procedure = parse_procedure(procedure).map_err(|e| JsValue::from_str(&e.to_string()))?;
    let goal = match goal.as_deref().map(str::trim).filter(|text| !text.is_empty()) {
        Some(text) => Some(parse_goal(text).map_err(|e| JsValue::from_str(&e.to_string()))?),
        None => None,
    };

    let inputs: IndexMap<String, Value> = if inputs.is_undefined() || inputs.is_null() {
        IndexMap::new()
    } else {
        let map: std::collections::BTreeMap<String, Value> =
            serde_wasm_bindgen::from_value(inputs).map_err(|e| JsValue::from_str(&e.to_string()))?;
        map.into_iter().collect()
    };

    let run_id = format!("wasm-{}", js_sys::Date::now() as u64);
    let hal = BrowserHal::new();
    let now = htn_core::PlatformHal::now_epoch_ms(&hal);
    let (engine, doc) = Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;

    Ok(RunHandle { engine, doc, hal })
}

/// Ask the engine what is next. Returns `{ kind, ... }`.
#[wasm_bindgen]
pub fn tick(run: &mut RunHandle) -> Result<JsValue, JsValue> {
    let now = htn_core::PlatformHal::now_epoch_ms(&run.hal);
    let action = run
        .engine
        .step(&mut run.doc, now)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;

    let value = match action {
        KernelAction::InvokeStep(invocation) => json!({
            "kind": "invoke",
            "coord": invocation.coord.raw_id,
            "executor": invocation.executor.label(),
            "url": invocation.url,
            "inputs": invocation.inputs,
            "max_cost_inr": invocation.max_cost_inr,
        }),
        KernelAction::InvokeParallelBatch { steps } => json!({
            "kind": "invoke_batch",
            "steps": steps
                .iter()
                .map(|invocation| json!({
                    "coord": invocation.coord.raw_id,
                    "executor": invocation.executor.label(),
                    "url": invocation.url,
                    "inputs": invocation.inputs,
                    "max_cost_inr": invocation.max_cost_inr,
                }))
                .collect::<Vec<_>>(),
        }),
        KernelAction::SuspendForHuman {
            coord,
            callback_id,
            prompt,
            ..
        } => json!({
            "kind": "suspend",
            "coord": coord.raw_id,
            "callback_id": callback_id,
            "prompt": prompt,
        }),
        KernelAction::FlushCommitsAndFinish {
            commits,
            net_margin_inr,
            dispute_window_hours,
        } => json!({
            "kind": "done",
            "commits": commits.len(),
            "net_margin_inr": net_margin_inr,
            "dispute_window_hours": dispute_window_hours,
        }),
        KernelAction::RollbackAndFail {
            message, refund_inr, ..
        } => json!({ "kind": "failed", "message": message, "refund_inr": refund_inr }),
        KernelAction::PollAsyncStep { coord, .. } => {
            json!({ "kind": "poll", "coord": coord.raw_id })
        }
        KernelAction::SpawnSubWorkflow { coord, url, .. } => {
            json!({ "kind": "spawn", "coord": coord.raw_id, "url": url })
        }
        KernelAction::Idle => json!({ "kind": "idle" }),
    };

    serde_wasm_bindgen::to_value(&value).map_err(|e| JsValue::from_str(&e.to_string()))
}

/// Report a step's result. `cost` is the host's measurement, never the worker's claim.
#[wasm_bindgen]
pub fn complete(
    run: &mut RunHandle,
    coord: &str,
    output: JsValue,
    cost: f64,
) -> Result<(), JsValue> {
    let coord = StepCoord::parse(coord).map_err(|e| JsValue::from_str(&e.to_string()))?;
    let output: Value =
        serde_wasm_bindgen::from_value(output).map_err(|e| JsValue::from_str(&e.to_string()))?;
    let now = htn_core::PlatformHal::now_epoch_ms(&run.hal);
    run.engine
        .complete_step(&mut run.doc, &coord, output, cost, now)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;
    Ok(())
}

/// Report several branch results at once.
#[wasm_bindgen]
pub fn complete_batch(run: &mut RunHandle, results: JsValue) -> Result<(), JsValue> {
    #[derive(serde::Deserialize)]
    struct Result {
        coord: String,
        output: Value,
        #[serde(default)]
        cost: f64,
    }
    let results: Vec<Result> =
        serde_wasm_bindgen::from_value(results).map_err(|e| JsValue::from_str(&e.to_string()))?;
    let now = htn_core::PlatformHal::now_epoch_ms(&run.hal);
    let mut batch = Vec::with_capacity(results.len());
    for item in results {
        let coord = StepCoord::parse(&item.coord).map_err(|e| JsValue::from_str(&e.to_string()))?;
        batch.push((coord, item.output, item.cost));
    }
    run.engine
        .complete_parallel_batch(&mut run.doc, batch, now)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;
    Ok(())
}

/// Answer a `htn://human` step.
#[wasm_bindgen]
pub fn submit_human_callback(
    run: &mut RunHandle,
    coord: &str,
    callback_id: &str,
    payload: JsValue,
) -> Result<(), JsValue> {
    let coord = StepCoord::parse(coord).map_err(|e| JsValue::from_str(&e.to_string()))?;
    let payload: Value = if payload.is_undefined() || payload.is_null() {
        json!({})
    } else {
        serde_wasm_bindgen::from_value(payload).map_err(|e| JsValue::from_str(&e.to_string()))?
    };
    let now = htn_core::PlatformHal::now_epoch_ms(&run.hal);
    run.engine
        .resume_human(&mut run.doc, &coord, callback_id, payload, now)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;
    Ok(())
}

/// A person edited a field in the canvas. Pins it and marks the downstream steps stale.
#[wasm_bindgen]
pub fn apply_human_edit(
    run: &mut RunHandle,
    key: &str,
    value: JsValue,
    editor: &str,
) -> Result<u32, JsValue> {
    let value: Value =
        serde_wasm_bindgen::from_value(value).map_err(|e| JsValue::from_str(&e.to_string()))?;
    run.doc
        .apply_human_edit(key, value, editor)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;
    if run.doc.status == "VERIFIED" {
        run.doc.status = "RUNNING".to_string();
    }
    Ok(run.doc.revision)
}

/// Fold a whole edited `workspace.html` back into the run.
///
/// This is the connection between the document a person edits and the state the engine reads: the
/// page renders `render_workspace_html(run)`, the person changes a value, and this hands the file
/// back. A document from a revision the run has left is refused with a stale-edit error rather
/// than applied, so a slow edit cannot re-pin a value the run already replaced.
#[wasm_bindgen]
pub fn sync_workspace_html(run: &mut RunHandle, html: &str) -> Result<JsValue, JsValue> {
    let changed = run
        .doc
        .sync_from_workspace_html(html)
        .map_err(|e| JsValue::from_str(&e.to_string()))?;
    if run.doc.status == "VERIFIED" {
        run.doc.status = "RUNNING".to_string();
    }
    serde_wasm_bindgen::to_value(&changed).map_err(|e| JsValue::from_str(&e.to_string()))
}

/// The blackboard as data, for a page that patches its DOM instead of reloading it.
#[wasm_bindgen]
pub fn document_json(run: &RunHandle) -> JsValue {
    serde_wasm_bindgen::to_value(&run.doc.snapshot_json()).unwrap_or(JsValue::NULL)
}

/// The run as a document, ready for `document.body.innerHTML` or an IndexedDB blob.
#[wasm_bindgen]
pub fn render_workspace_html(run: &RunHandle) -> String {
    run.doc.to_html()
}

/// Where the run is, for a status line.
#[wasm_bindgen]
pub fn run_status(run: &RunHandle) -> JsValue {
    serde_wasm_bindgen::to_value(&json!({
        "run_id": run.doc.run_id,
        "status": run.doc.status,
        "revision": run.doc.revision,
    }))
    .unwrap_or(JsValue::NULL)
}
