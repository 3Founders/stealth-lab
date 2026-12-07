//! Capability-zero equality verifier: did an attempt reproduce the values a person pinned?
//!
//! Same ABI as every Open Polsia `.wasm`: zero imports, `memory`, `alloc`, `run`.
//!
//! ## What it checks
//!
//! Input is `{ "expected": { … }, "actual": { … } }`. For every key in `expected`, the value in
//! `actual` must be equal. A missing key is a mismatch. An extra key in `actual` is ignored — an
//! attempt is allowed to produce more than it was asked for.
//!
//! ## Why exact equality and not a tolerance
//!
//! The pinned values came out of a document a person corrected, so they are the same JSON the
//! attempt will be compared against. A tolerance here would hide the case this verifier exists
//! for: a model that is one rupee out. Numbers compare as `f64`, which means `1` and `1.0` are
//! equal and `1000` and `1000.01` are not.
//!
//! ## Honest scope
//!
//! This is equality, not correctness. If the person who pinned the value was wrong, the verifier
//! enshrines the mistake — which is why a mined regression problem is a *record of a correction*,
//! not a claim that the correction was right.

use serde_json::{json, Map, Value};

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
        Err(message) => {
            serde_json::to_vec(&json!({ "passed": false, "error": message, "mismatches": [] }))
                .unwrap_or_else(|_| b"{}".to_vec())
        }
    };

    let mut buffer = output.into_boxed_slice();
    let out_ptr = buffer.as_mut_ptr() as u64;
    let out_len = buffer.len() as u64;
    std::mem::forget(buffer);
    (out_ptr << 32) | out_len
}

// -------------------------------------------------------------- the work

fn handle(input: &[u8]) -> Result<Value, String> {
    let request: Value =
        serde_json::from_slice(input).map_err(|e| format!("input is not JSON: {e}"))?;
    Ok(compare(&request))
}

fn compare(request: &Value) -> Value {
    let expected = request.get("expected").and_then(Value::as_object);
    let actual = request.get("actual").and_then(Value::as_object);
    let (Some(expected), Some(actual)) = (expected, actual) else {
        return json!({
            "passed": false,
            "error": "`expected` and `actual` must both be objects",
            "mismatches": [],
        });
    };
    if expected.is_empty() {
        return json!({
            "passed": false,
            "error": "`expected` is empty, so nothing was pinned to reproduce",
            "mismatches": [],
        });
    }

    let mut mismatches: Vec<Value> = Vec::new();
    for (key, want) in expected {
        match actual.get(key) {
            Some(got) if equal(want, got) => {}
            Some(got) => mismatches.push(json!({
                "field": key,
                "expected": want,
                "actual": got,
            })),
            None => mismatches.push(json!({
                "field": key,
                "expected": want,
                "actual": Value::Null,
                "missing": true,
            })),
        }
    }

    let checked = expected.len();
    json!({
        "passed": mismatches.is_empty(),
        "checked": checked,
        "mismatches": mismatches,
    })
}

/// JSON equality with numbers compared as `f64`, so `1` and `1.0` agree.
fn equal(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => match (x.as_f64(), y.as_f64()) {
            (Some(x), Some(y)) => x == y,
            _ => x == y,
        },
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y.iter()).all(|(x, y)| equal(x, y))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len()
                && x.iter()
                    .all(|(key, value)| y.get(key).map(|other| equal(value, other)).unwrap_or(false))
        }
        _ => a == b,
    }
}

#[allow(dead_code)]
fn object(pairs: &[(&str, Value)]) -> Value {
    let mut map = Map::new();
    for (key, value) in pairs {
        map.insert((*key).to_string(), value.clone());
    }
    Value::Object(map)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_matching_attempt_passes() {
        let result = compare(&json!({
            "expected": { "approved": true, "decided_by": "alice", "amount": 1000.0 },
            "actual": { "approved": true, "decided_by": "alice", "amount": 1000, "extra": 1 },
        }));
        assert_eq!(result["passed"], json!(true));
        assert_eq!(result["checked"], json!(3));
    }

    #[test]
    fn a_wrong_value_fails_and_names_the_field() {
        let result = compare(&json!({
            "expected": { "amount": 1000.0 },
            "actual": { "amount": 1000.01 },
        }));
        assert_eq!(result["passed"], json!(false));
        assert_eq!(result["mismatches"][0]["field"], json!("amount"));
    }

    #[test]
    fn a_missing_field_is_a_mismatch() {
        let result = compare(&json!({
            "expected": { "approved": true },
            "actual": {},
        }));
        assert_eq!(result["passed"], json!(false));
        assert_eq!(result["mismatches"][0]["missing"], json!(true));
    }

    #[test]
    fn an_empty_expectation_is_refused() {
        let result = compare(&json!({ "expected": {}, "actual": {} }));
        assert_eq!(result["passed"], json!(false));
    }
}
