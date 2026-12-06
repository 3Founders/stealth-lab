//! Capability-zero PII tokenizer.
//!
//! A `.wasm` sanitizer in the Open Polsia ABI: **zero imports**, one exported `memory`, and two
//! exported functions — `alloc(len) -> ptr` and `run(ptr, len) -> u64`. The host writes UTF-8 JSON
//! into linear memory, calls `run`, and reads back `(out_ptr << 32) | out_len`.
//!
//! ## What it does, and why it is a sanitizer
//!
//! It takes text that may contain a person's identifiers and returns the same text with the
//! identifiers replaced by numbered placeholders, plus a deterministic vault id. The GSTIN is
//! *kept*: it is a business tax id, not personal data, and the downstream accounting step needs
//! it. Everything else — PAN, bank account, mobile number, email — becomes a token.
//!
//! The point is that this happens in the sandbox, before any external model or API sees the text.
//! A `PRIVATE` field can therefore be downgraded to `INTERNAL` by a module whose behaviour the
//! host can inspect, hash and pin, rather than by trusting an endpoint.
//!
//! ## Determinism
//!
//! No clock, no randomness, no I/O. `token_vault_id` is `vault_` + the first 16 hex characters of
//! SHA-256 over the raw text, so the same input always produces the same id and a reviewer can
//! recompute it.
//!
//! ## Honest scope
//!
//! These are pattern matches, not an entity recogniser. They find well-formed Indian identifiers;
//! a name, an address or a malformed id passes through. The module says so in its output rather
//! than implying it found everything: `redaction_count` counts what it actually replaced.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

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
        // The host has already bounds-checked this range against the exported memory.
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

fn handle(input: &[u8]) -> Result<Value, String> {
    let request: Value = serde_json::from_slice(input).map_err(|e| format!("input is not JSON: {e}"))?;
    let raw = request
        .get("raw_text")
        .and_then(Value::as_str)
        .ok_or_else(|| "raw_text must be a string".to_string())?;
    let hint = request
        .get("vendor_gstin_hint")
        .and_then(Value::as_str)
        .unwrap_or("");

    Ok(tokenize(raw, hint))
}

fn tokenize(raw: &str, hint: &str) -> Value {
    let bytes = raw.as_bytes();
    let mut spans = find_spans(bytes);
    spans.sort_by_key(|span| span.start);

    let mut scrubbed = String::with_capacity(raw.len());
    let mut cursor = 0usize;
    let mut pan = 0usize;
    let mut account = 0usize;
    let mut email = 0usize;
    let mut mobile = 0usize;
    let mut redactions = 0usize;
    let mut gstin: Option<&str> = None;

    for span in &spans {
        scrubbed.push_str(&raw[cursor..span.start]);
        match span.kind {
            Kind::Gstin => {
                if gstin.is_none() {
                    gstin = Some(&raw[span.start..span.end]);
                }
                scrubbed.push_str(&raw[span.start..span.end]);
            }
            Kind::Pan => {
                pan += 1;
                redactions += 1;
                scrubbed.push_str(&format!("[TOKEN_PAN_{pan}]"));
            }
            Kind::Account => {
                account += 1;
                redactions += 1;
                scrubbed.push_str(&format!("[TOKEN_ACCT_{account}]"));
            }
            Kind::Email => {
                email += 1;
                redactions += 1;
                scrubbed.push_str(&format!("[TOKEN_EMAIL_{email}]"));
            }
            Kind::Mobile => {
                mobile += 1;
                redactions += 1;
                scrubbed.push_str(&format!("[TOKEN_MOBILE_{mobile}]"));
            }
        }
        cursor = span.end;
    }
    scrubbed.push_str(&raw[cursor..]);

    let vendor_gstin = match gstin {
        Some(found) => found.to_string(),
        None if gstin_at(hint.as_bytes(), 0).is_some() => hint.to_string(),
        None => String::new(),
    };

    json!({
        "scrubbed_text": scrubbed,
        "token_vault_id": format!("vault_{}", &sha256_hex(raw.as_bytes())[..16]),
        "vendor_gstin": vendor_gstin,
        "redaction_count": redactions,
    })
}

// ------------------------------------------------------------ the scanner

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    Gstin,
    Pan,
    Email,
    Mobile,
    Account,
}

#[derive(Clone, Copy, Debug)]
struct Span {
    start: usize,
    end: usize,
    kind: Kind,
}

fn find_spans(text: &[u8]) -> Vec<Span> {
    let mut spans: Vec<Span> = Vec::new();
    let mut used = vec![false; text.len()];

    // A GSTIN is kept, but it is marked used first: a PAN is a substring of every GSTIN, and the
    // standalone PAN later in the sentence is the one that must be masked.
    let mut i = 0;
    while i < text.len() {
        if !used[i] {
            if let Some(len) = gstin_at(text, i) {
                mark(&mut used, i, len);
                spans.push(Span {
                    start: i,
                    end: i + len,
                    kind: Kind::Gstin,
                });
                i += len;
                continue;
            }
        }
        i += 1;
    }

    scan(text, &mut used, &mut spans, Kind::Email, email_at);
    scan(text, &mut used, &mut spans, Kind::Mobile, mobile_at);
    scan(text, &mut used, &mut spans, Kind::Pan, pan_at);

    // Accounts last, and only as whole digit runs: a 10-digit mobile inside a 14-digit account
    // must not be read as a phone number, and vice versa.
    let mut i = 0;
    while i < text.len() {
        if text[i].is_ascii_digit() && !used[i] {
            let start = i;
            while i < text.len() && text[i].is_ascii_digit() {
                i += 1;
            }
            let len = i - start;
            if (9..=18).contains(&len) && !used[start..i].iter().any(|flag| *flag) {
                mark(&mut used, start, len);
                spans.push(Span {
                    start,
                    end: i,
                    kind: Kind::Account,
                });
            }
        } else {
            i += 1;
        }
    }

    spans
}

fn scan(
    text: &[u8],
    used: &mut [bool],
    spans: &mut Vec<Span>,
    kind: Kind,
    matcher: fn(&[u8], usize) -> Option<usize>,
) {
    let mut i = 0;
    while i < text.len() {
        if used[i] {
            i += 1;
            continue;
        }
        match matcher(text, i) {
            Some(len) => {
                mark(used, i, len);
                spans.push(Span {
                    start: i,
                    end: i + len,
                    kind,
                });
                i += len;
            }
            None => i += 1,
        }
    }
}

fn mark(used: &mut [bool], start: usize, len: usize) {
    for flag in &mut used[start..start + len] {
        *flag = true;
    }
}

fn is_alnum_upper(c: u8) -> bool {
    c.is_ascii_digit() || c.is_ascii_uppercase()
}

/// `[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]`
fn gstin_at(text: &[u8], i: usize) -> Option<usize> {
    if i + 15 > text.len() {
        return None;
    }
    if i > 0 && text[i - 1].is_ascii_alphanumeric() {
        return None;
    }
    let s = &text[i..i + 15];
    if !s[0].is_ascii_digit() || !s[1].is_ascii_digit() {
        return None;
    }
    if !s[2..7].iter().all(|c| c.is_ascii_uppercase()) {
        return None;
    }
    if !s[7..11].iter().all(|c| c.is_ascii_digit()) {
        return None;
    }
    if !s[11].is_ascii_uppercase() {
        return None;
    }
    if !is_alnum_upper(s[12]) || s[12] == b'0' {
        return None;
    }
    if s[13] != b'Z' {
        return None;
    }
    if !is_alnum_upper(s[14]) {
        return None;
    }
    if i + 15 < text.len() && text[i + 15].is_ascii_alphanumeric() {
        return None;
    }
    Some(15)
}

/// `[A-Z]{5}[0-9]{4}[A-Z]`
fn pan_at(text: &[u8], i: usize) -> Option<usize> {
    if i + 10 > text.len() {
        return None;
    }
    if i > 0 && text[i - 1].is_ascii_alphanumeric() {
        return None;
    }
    let s = &text[i..i + 10];
    if !s[..5].iter().all(|c| c.is_ascii_uppercase()) {
        return None;
    }
    if !s[5..9].iter().all(|c| c.is_ascii_digit()) {
        return None;
    }
    if !s[9].is_ascii_uppercase() {
        return None;
    }
    if i + 10 < text.len() && text[i + 10].is_ascii_alphanumeric() {
        return None;
    }
    Some(10)
}

fn email_at(text: &[u8], i: usize) -> Option<usize> {
    let local_char = |c: u8| {
        c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'%' | b'+' | b'-')
    };
    if i > 0 && local_char(text[i - 1]) {
        return None;
    }
    let mut j = i;
    while j < text.len() && local_char(text[j]) {
        j += 1;
    }
    if j == i || j >= text.len() || text[j] != b'@' {
        return None;
    }
    j += 1;
    let domain_start = j;
    while j < text.len() && (text[j].is_ascii_alphanumeric() || matches!(text[j], b'.' | b'-')) {
        j += 1;
    }
    // Trailing punctuation belongs to the sentence, not the address.
    let mut end = j;
    while end > domain_start && text[end - 1] == b'.' {
        end -= 1;
    }
    let domain = &text[domain_start..end];
    let dot = domain.iter().rposition(|c| *c == b'.')?;
    if dot == 0 {
        return None;
    }
    let tld = &domain[dot + 1..];
    if tld.len() < 2 || !tld.iter().all(|c| c.is_ascii_alphabetic()) {
        return None;
    }
    Some(end - i)
}

fn mobile_at(text: &[u8], i: usize) -> Option<usize> {
    let ten_digits = |start: usize| -> bool {
        start + 10 <= text.len()
            && text[start..start + 10].iter().all(|c| c.is_ascii_digit())
            && matches!(text[start], b'6'..=b'9')
    };

    if text[i..].starts_with(b"+91") {
        if i > 0 && text[i - 1].is_ascii_digit() {
            return None;
        }
        let mut j = i + 3;
        while j < text.len() && (text[j] == b' ' || text[j] == b'-') {
            j += 1;
        }
        if !ten_digits(j) {
            return None;
        }
        let end = j + 10;
        if end < text.len() && text[end].is_ascii_digit() {
            return None;
        }
        return Some(end - i);
    }

    if i > 0 && text[i - 1].is_ascii_digit() {
        return None;
    }
    if !ten_digits(i) {
        return None;
    }
    let end = i + 10;
    if end < text.len() && text[end].is_ascii_digit() {
        return None;
    }
    Some(10)
}

fn sha256_hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let digest = Sha256::digest(bytes);
    let mut out = String::with_capacity(digest.len() * 2);
    for byte in digest {
        out.push(DIGITS[(byte >> 4) as usize] as char);
        out.push(DIGITS[(byte & 0x0f) as usize] as char);
    }
    out
}
