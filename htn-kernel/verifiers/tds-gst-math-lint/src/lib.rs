//! Capability-zero GST + TDS arithmetic verifier for Indian SME invoices.
//!
//! Same ABI as every Open Polsia `.wasm`: zero imports, `memory`, `alloc`, `run`.
//!
//! ## What it checks
//!
//! 1. Every line's GST is `taxable_inr * rate / 100`, within ₹0.02.
//! 2. The lines plus their GST equal `gross_inr`, within ₹0.02.
//! 3. `tds_section` is one this lint knows, and `tds_rate_pct` is between 0 and 30.
//! 4. TDS is charged on the **taxable value, excluding GST** — CBDT Circular 23/2017 — and the
//!    expected net payable is `gross - tds`.
//! 5. If the invoice states a net payable, it must match, within ₹0.02.
//!
//! ## Why a tolerance and not exact equality
//!
//! The numbers arrive as JSON floats from an extraction model. ₹0.02 absorbs the difference
//! between rounding each line and rounding the total, without hiding a real arithmetic error —
//! the smallest plausible mistake here is ₹1, not ₹0.01.
//!
//! ## Honest scope
//!
//! This is arithmetic, not tax advice. It does not know whether 194C applies to a given contract,
//! whether the recipient holds a lower-deduction certificate, or whether GST is reverse-charged.
//! It checks that the numbers on the page agree with each other and with the section the invoice
//! claims. A `passed: true` means "internally consistent", and the field is named for what it is.

use serde_json::{json, Value};

// ------------------------------------------------------------------ the ABI

#[no_mangle]
pub extern "C" fn alloc(len: u32) -> u32 {
    if len == 0 {
        return 0;
    }
    let mut buffer: Vec<u8> = Vec::with_capacity(len as usize);
    let pointer = buffer.as_mut_ptr();
    std::mem::forget(buffer);
    pointer as u32
}

#[no_mangle]
pub extern "C" fn run(ptr: u32, len: u32) -> u64 {
    let input: &[u8] = if len == 0 {
        &[]
    } else {
        unsafe { std::slice::from_raw_parts(ptr as *const u8, len as usize) }
    };

    let output = match handle(input) {
        Ok(value) => serde_json::to_vec(&value).unwrap_or_else(|_| b"{}".to_vec()),
        Err(message) => serde_json::to_vec(&json!({ "error": message })).unwrap_or_else(|_| b"{}".to_vec()),
    };

    let mut buffer = output.into_boxed_slice();
    let out_ptr = buffer.as_mut_ptr() as u64;
    let out_len = buffer.len() as u64;
    std::mem::forget(buffer);
    (out_ptr << 32) | out_len
}

// -------------------------------------------------------------- the work

const TOLERANCE_INR: f64 = 0.02;
const KNOWN_SECTIONS: [&str; 6] = ["194C", "194J", "194H", "194I", "194Q", "EXEMPT"];

fn handle(input: &[u8]) -> Result<Value, String> {
    let request: Value = serde_json::from_slice(input).map_err(|e| format!("input is not JSON: {e}"))?;
    Ok(lint(&request))
}

fn lint(request: &Value) -> Value {
    let mut errors: Vec<String> = Vec::new();

    let items = match request.get("line_items").and_then(Value::as_array) {
        Some(items) if !items.is_empty() => items,
        _ => {
            return json!({
                "passed": false,
                "taxable_total_inr": 0.0,
                "gst_total_inr": 0.0,
                "tds_deducted_inr": 0.0,
                "net_payable_inr": 0.0,
                "errors": ["line_items must be a non-empty array"],
            })
        }
    };

    let mut taxable_total = 0.0f64;
    let mut gst_total = 0.0f64;

    for (index, item) in items.iter().enumerate() {
        let line = index + 1;
        let taxable = number(item, "taxable_inr");
        let rate = number(item, "gst_rate_pct");
        let gst = number(item, "gst_inr");

        let (taxable, rate, gst) = match (taxable, rate, gst) {
            (Some(t), Some(r), Some(g)) => (t, r, g),
            _ => {
                errors.push(format!(
                    "line {line}: taxable_inr, gst_rate_pct and gst_inr must all be numbers"
                ));
                continue;
            }
        };

        taxable_total += taxable;
        gst_total += gst;

        let expected = taxable * rate / 100.0;
        if (expected - gst).abs() > TOLERANCE_INR {
            errors.push(format!(
                "line {line}: GST {:.2} is not {:.2}% of taxable {:.2} (expected {:.2})",
                gst, rate, taxable, expected
            ));
        }
    }

    let gross = number(request, "gross_inr").unwrap_or(0.0);
    let declared_gross = taxable_total + gst_total;
    if (declared_gross - gross).abs() > TOLERANCE_INR {
        errors.push(format!(
            "gross {:.2} does not equal taxable {:.2} + GST {:.2} = {:.2}",
            gross, taxable_total, gst_total, declared_gross
        ));
    }

    let section = request
        .get("tds_section")
        .and_then(Value::as_str)
        .unwrap_or("");
    if !KNOWN_SECTIONS.contains(&section) {
        errors.push(format!(
            "tds_section `{section}` is not one of {}",
            KNOWN_SECTIONS.join(", ")
        ));
    }

    let rate = number(request, "tds_rate_pct").unwrap_or(-1.0);
    if !(0.0..=30.0).contains(&rate) {
        errors.push(format!("tds_rate_pct {rate} is outside 0..=30"));
    }

    // TDS is on the taxable value, excluding GST (CBDT Circular 23/2017).
    let tds = round2(taxable_total * rate.max(0.0) / 100.0);
    let net = round2(gross - tds);

    if let Some(claimed) = number(request, "claimed_net_payable_inr") {
        if (claimed - net).abs() > TOLERANCE_INR {
            errors.push(format!(
                "claimed net payable {:.2} differs from expected {:.2} by {:.2}",
                claimed,
                net,
                (claimed - net).abs()
            ));
        }
    }

    json!({
        "passed": errors.is_empty(),
        "taxable_total_inr": round2(taxable_total),
        "gst_total_inr": round2(gst_total),
        "tds_deducted_inr": tds,
        "net_payable_inr": net,
        "errors": errors,
    })
}

fn number(value: &Value, key: &str) -> Option<f64> {
    match value.get(key) {
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => s.trim().parse().ok(),
        _ => None,
    }
}

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}
