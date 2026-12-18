//! Slice 27 — End-to-End Observability & Telemetry Core Model (`slice27observabilityspec.md`).
//!
//! Pure-Rust (WASM-safe, `#![forbid(unsafe_code)]`) data structures and algorithms for:
//! - OTel GenAI Semantic Convention spans (`RunSpan`) across all 13 Kell executors + harnesses.
//! - W3C Trace Context (`traceparent`) parsing, formatting, and deterministic trace IDs.
//! - Strict ZDR & PII edge redaction (`scrub_span`) before storage or OTLP export.
//! - O(N) hierarchical cost/token/fuel rollups, topological Critical Path (`Slack == 0`),
//!   and elastic idle-gap detection for multi-hour durable HITL pauses.

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

/// Maximum byte length of non-ZDR string attribute previews before truncation.
pub const MAX_ATTR_PREVIEW_BYTES: usize = 4096;

/// Idle gap threshold (5 seconds) above which the frontend waterfall splices out dead time.
pub const DEFAULT_IDLE_GAP_THRESHOLD_MS: i64 = 5_000;

/// W3C Span Link (used for durable `human` / `local_agent` pause→resume and fan-in joins).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpanLink {
    pub trace_id: String,
    pub span_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
}

/// Terminal or parked status of one span.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SpanStatus {
    Ok,
    Parked,
    Error {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        code: Option<String>,
        message: String,
    },
}

impl Default for SpanStatus {
    fn default() -> Self {
        Self::Ok
    }
}

/// Normalized token, fuel, and monetary usage for one span.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct SpanUsage {
    #[serde(default, skip_serializing_if = "is_zero_u64")]
    pub input_tokens: u64,
    #[serde(default, skip_serializing_if = "is_zero_u64")]
    pub output_tokens: u64,
    #[serde(default, skip_serializing_if = "is_zero_u64")]
    pub cached_tokens: u64,
    #[serde(default, skip_serializing_if = "is_zero_u64")]
    pub fuel_consumed: u64,
    #[serde(default, skip_serializing_if = "is_zero_u64")]
    pub fuel_limit: u64,
    #[serde(default, skip_serializing_if = "is_zero_f64")]
    pub cost_inr: f64,
    #[serde(default, skip_serializing_if = "is_zero_f64")]
    pub cost_usd: f64,
}

fn is_zero_u64(v: &u64) -> bool {
    *v == 0
}

fn is_zero_f64(v: &f64) -> bool {
    v.abs() < 1e-12
}

/// Security & IFC context attached to every span.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpanSecurity {
    #[serde(default = "default_data_class")]
    pub data_class: String, // "standard" | "strict_zdr"
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub network_zone: Option<String>, // "deny-all" | "public_only"
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub taint_in: Option<String>, // "TRUSTED" | "UNTRUSTED"
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub taint_out: Option<String>,
    #[serde(default)]
    pub redacted: bool,
}

fn default_data_class() -> String {
    "standard".to_string()
}

/// One structured observability span stored per room and exportable as OTLP/JSON.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunSpan {
    pub trace_id: String,
    pub span_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_span_id: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub links: Vec<SpanLink>,
    pub room_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub step_coord: Option<String>,
    #[serde(default = "default_attempt")]
    pub attempt: u32,
    pub executor: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub harness: Option<String>,
    pub operation: String,
    pub name: String,
    pub start_ms: i64,
    pub end_ms: i64,
    #[serde(default)]
    pub status: SpanStatus,
    #[serde(default)]
    pub usage: SpanUsage,
    #[serde(default)]
    pub security: SpanSecurity,
    #[serde(default)]
    pub attrs: Map<String, Value>,
}

fn default_attempt() -> u32 {
    1
}

impl RunSpan {
    pub fn duration_ms(&self) -> i64 {
        (self.end_ms - self.start_ms).max(0)
    }

    pub fn traceparent(&self) -> String {
        format_traceparent(&self.trace_id, &self.span_id)
    }

    /// Canonical OTel GenAI operation name for a Kell executor string.
    pub fn default_operation_for(executor: &str, harness: Option<&str>) -> &'static str {
        if harness.is_some() {
            return "invoke_agent";
        }
        match executor {
            "model" => "chat",
            "mcp" | "stdio" | "webmcp" => "execute_tool",
            "a2a" | "langserve" => "invoke_agent",
            "python" => "sandbox.exec",
            "wasm" => "wasm.exec",
            "http" => "http.client",
            "human" => "human.checkpoint",
            "local_agent" => "local_agent.exec",
            "procedure" | "goal" | "db" => "way.sub_procedure",
            _ => "way.step",
        }
    }

    /// Render this span as an OTLP/JSON span object (`ExportTraceServiceRequest.resourceSpans[].scopeSpans[].spans[]`).
    pub fn to_otlp_json(&self) -> Value {
        let mut otlp_attrs = Vec::new();
        let push_str = |list: &mut Vec<Value>, k: &str, v: &str| {
            list.push(serde_json::json!({ "key": k, "value": { "stringValue": v } }));
        };
        let push_int = |list: &mut Vec<Value>, k: &str, v: i64| {
            list.push(serde_json::json!({ "key": k, "value": { "intValue": v.to_string() } }));
        };
        let push_dbl = |list: &mut Vec<Value>, k: &str, v: f64| {
            list.push(serde_json::json!({ "key": k, "value": { "doubleValue": v } }));
        };
        let push_bool = |list: &mut Vec<Value>, k: &str, v: bool| {
            list.push(serde_json::json!({ "key": k, "value": { "boolValue": v } }));
        };

        push_str(&mut otlp_attrs, "gen_ai.operation.name", &self.operation);
        push_str(&mut otlp_attrs, "kell.room_id", &self.room_id);
        push_str(&mut otlp_attrs, "kell.executor", &self.executor);
        push_str(&mut otlp_attrs, "kell.data_class", &self.security.data_class);
        if let Some(coord) = &self.step_coord {
            push_str(&mut otlp_attrs, "kell.step_coord", coord);
        }
        if let Some(h) = &self.harness {
            push_str(&mut otlp_attrs, "gen_ai.agent.name", h);
        }
        if let Some(zone) = &self.security.network_zone {
            push_str(&mut otlp_attrs, "kell.sandbox.network_zone", zone);
        }
        if self.security.redacted {
            push_bool(&mut otlp_attrs, "kell.redacted", true);
        }
        if self.usage.input_tokens > 0 {
            push_int(&mut otlp_attrs, "gen_ai.usage.input_tokens", self.usage.input_tokens as i64);
        }
        if self.usage.output_tokens > 0 {
            push_int(&mut otlp_attrs, "gen_ai.usage.output_tokens", self.usage.output_tokens as i64);
        }
        if self.usage.cached_tokens > 0 {
            push_int(&mut otlp_attrs, "gen_ai.usage.cached_tokens", self.usage.cached_tokens as i64);
        }
        if self.usage.fuel_consumed > 0 {
            push_int(&mut otlp_attrs, "wasm.fuel_consumed", self.usage.fuel_consumed as i64);
        }
        if self.usage.cost_inr > 0.0 {
            push_dbl(&mut otlp_attrs, "kell.cost_inr", self.usage.cost_inr);
        }
        if self.usage.cost_usd > 0.0 {
            push_dbl(&mut otlp_attrs, "gen_ai.cost.usd", self.usage.cost_usd);
        }
        for (k, v) in &self.attrs {
            match v {
                Value::String(s) => push_str(&mut otlp_attrs, k, s),
                Value::Bool(b) => push_bool(&mut otlp_attrs, k, *b),
                Value::Number(n) => {
                    if let Some(i) = n.as_i64() {
                        push_int(&mut otlp_attrs, k, i);
                    } else if let Some(f) = n.as_f64() {
                        push_dbl(&mut otlp_attrs, k, f);
                    }
                }
                other => push_str(&mut otlp_attrs, k, &other.to_string()),
            }
        }

        let status = match &self.status {
            SpanStatus::Ok | SpanStatus::Parked => serde_json::json!({ "code": 1 }),
            SpanStatus::Error { message, .. } => serde_json::json!({ "code": 2, "message": message }),
        };

        let links: Vec<Value> = self
            .links
            .iter()
            .map(|l| {
                serde_json::json!({
                    "traceId": l.trace_id,
                    "spanId": l.span_id,
                })
            })
            .collect();

        serde_json::json!({
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id.clone().unwrap_or_default(),
            "name": self.name,
            "kind": 1,
            "startTimeUnixNano": (self.start_ms.max(0) as u128 * 1_000_000).to_string(),
            "endTimeUnixNano": (self.end_ms.max(self.start_ms).max(0) as u128 * 1_000_000).to_string(),
            "attributes": otlp_attrs,
            "links": links,
            "status": status,
        })
    }
}

// ------------------------------------------------------------------ W3C Trace Context

/// Format a W3C `traceparent` header (`00-<32-hex>-<16-hex>-01`).
pub fn format_traceparent(trace_id: &str, span_id: &str) -> String {
    format!("00-{trace_id}-{span_id}-01")
}

/// Parse a W3C `traceparent` header into `(trace_id, parent_span_id)`.
pub fn parse_traceparent(raw: &str) -> Option<(String, String)> {
    let parts: Vec<&str> = raw.trim().split('-').collect();
    if parts.len() != 4 {
        return None;
    }
    let trace_id = parts[1];
    let span_id = parts[2];
    if trace_id.len() != 32
        || span_id.len() != 16
        || !trace_id.chars().all(|c| c.is_ascii_hexdigit())
        || !span_id.chars().all(|c| c.is_ascii_hexdigit())
        || trace_id.chars().all(|c| c == '0')
        || span_id.chars().all(|c| c == '0')
    {
        return None;
    }
    Some((trace_id.to_ascii_lowercase(), span_id.to_ascii_lowercase()))
}

/// Deterministic 32-hex W3C trace id derived from a room/run id (so top-level rooms
/// without an inbound `traceparent` still have a stable, collision-free trace id).
pub fn deterministic_trace_id(seed: &str) -> String {
    let digest = Sha256::digest(format!("kell-trace:{seed}").as_bytes());
    hex::encode(&digest[..16])
}

/// Deterministic 16-hex W3C span id derived from `(room_id, coord, attempt, salt)`.
pub fn deterministic_span_id(room_id: &str, coord: &str, attempt: u32, salt: &str) -> String {
    let digest = Sha256::digest(format!("kell-span:{room_id}:{coord}:{attempt}:{salt}").as_bytes());
    hex::encode(&digest[..8])
}

// ------------------------------------------------------------------ Edge Redaction (ZDR / PII)

const ALWAYS_STRIP_KEYS: &[&str] = &[
    "authorization",
    "http.request.header.authorization",
    "cookie",
    "http.request.header.cookie",
    "set-cookie",
    "http.response.header.set-cookie",
    "x-api-key",
    "api_key",
    "password",
    "secret",
    "token",
];

const CONTENT_KEYS: &[&str] = &[
    "gen_ai.prompt",
    "gen_ai.completion",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
    "prompt",
    "completion",
    "input",
    "output",
    "stdout",
    "stderr",
    "body",
    "args",
];

/// Scrub secrets, PII, and (under `strict_zdr`) all raw content from a `RunSpan`
/// BEFORE it is persisted to Postgres/SQLite or exported via OTLP.
pub fn scrub_span(span: &mut RunSpan) {
    let strict_zdr = span.security.data_class.eq_ignore_ascii_case("strict_zdr");
    let mut scrubbed_any = false;
    let mut replacement_attrs = Map::new();

    for (key, value) in std::mem::take(&mut span.attrs) {
        let lower = key.to_ascii_lowercase();

        // 1. Always strip credential / auth headers regardless of data class.
        if ALWAYS_STRIP_KEYS.iter().any(|k| lower == *k || lower.ends_with(&format!(".{k}"))) {
            replacement_attrs.insert(key, Value::String("[REDACTED]".to_string()));
            scrubbed_any = true;
            continue;
        }

        // 2. Under strict_zdr, drop raw content payloads completely and record only hash + byte length.
        let is_content = CONTENT_KEYS.iter().any(|k| lower == *k || lower.contains(k));
        if strict_zdr && is_content {
            let serialized = match &value {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            };
            let digest = hex::encode(Sha256::digest(serialized.as_bytes()));
            replacement_attrs.insert(format!("{key}_sha256"), Value::String(digest));
            replacement_attrs.insert(format!("{key}_bytes"), Value::from(serialized.len() as u64));
            scrubbed_any = true;
            continue;
        }

        // 3. Mask inline bearer tokens, API keys, and krt1 leases in string attributes.
        match value {
            Value::String(s) => {
                let (masked, changed) = mask_inline_secrets(&s);
                if changed {
                    scrubbed_any = true;
                }
                let final_s = if masked.len() > MAX_ATTR_PREVIEW_BYTES {
                    let mut end = MAX_ATTR_PREVIEW_BYTES;
                    while end > 0 && !masked.is_char_boundary(end) {
                        end -= 1;
                    }
                    format!("{}…[truncated {}B]", &masked[..end], masked.len() - end)
                } else {
                    masked
                };
                replacement_attrs.insert(key, Value::String(final_s));
            }
            other => {
                replacement_attrs.insert(key, other);
            }
        }
    }

    span.attrs = replacement_attrs;

    // Also mask inline secrets in error messages.
    if let SpanStatus::Error { message, .. } = &mut span.status {
        let (masked, changed) = mask_inline_secrets(message);
        if changed {
            *message = masked;
            scrubbed_any = true;
        }
    }

    if strict_zdr || scrubbed_any {
        span.security.redacted = true;
    }
}

fn mask_inline_secrets(input: &str) -> (String, bool) {
    let mut out = String::with_capacity(input.len());
    let mut changed = false;
    let mut i = 0;
    let bytes = input.as_bytes();
    while i < bytes.len() {
        let rest = &input[i..];
        let matched_prefix = if rest.starts_with("Bearer ") {
            Some("Bearer ")
        } else if rest.starts_with("krt1.") {
            Some("krt1.")
        } else if rest.starts_with("sk-") {
            Some("sk-")
        } else if rest.starts_with("ghp_") || rest.starts_with("gho_") {
            Some(&rest[..4])
        } else {
            None
        };

        if let Some(prefix) = matched_prefix {
            let mut end = i + prefix.len();
            while end < bytes.len() {
                let b = bytes[end];
                if b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b'=') {
                    end += 1;
                } else {
                    break;
                }
            }
            if end > i + prefix.len() + 4 {
                out.push_str("[REDACTED]");
                changed = true;
                i = end;
                continue;
            }
        }

        // Advance one UTF-8 char.
        let ch = rest.chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    (out, changed)
}

// ------------------------------------------------------------------ Rollups, Critical Path & Idle Gaps

/// A spliced idle interval where zero spans were actively computing (e.g. a 2-hour HITL pause).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct IdleGap {
    pub start_ms: i64,
    pub end_ms: i64,
    pub duration_ms: i64,
}

/// Per-executor aggregate metrics.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct ExecutorRollup {
    pub count: u32,
    pub errors: u32,
    pub total_duration_ms: i64,
    pub cost_inr: f64,
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub fuel_consumed: u64,
}

/// Complete trace summary computed in O(N) over a flat `RunSpan` list.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct TraceRollup {
    pub span_count: usize,
    pub error_count: usize,
    pub total_cost_inr: f64,
    pub total_cost_usd: f64,
    pub total_input_tokens: u64,
    pub total_output_tokens: u64,
    pub total_cached_tokens: u64,
    pub total_fuel_consumed: u64,
    pub trace_start_ms: i64,
    pub trace_end_ms: i64,
    pub wall_duration_ms: i64,
    pub active_compute_ms: i64,
    pub critical_path_ms: i64,
    pub critical_span_ids: Vec<String>,
    pub idle_gaps: Vec<IdleGap>,
    pub by_executor: BTreeMap<String, ExecutorRollup>,
}

/// API payload returned by `GET /api/rooms/:id/trace`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraceResponse {
    pub trace_id: String,
    pub room_id: String,
    pub spans: Vec<RunSpan>,
    pub rollup: TraceRollup,
}

/// Compute recursive cost/token/fuel rollups, O(N) critical path (`Slack == 0`, Last Finishing Child),
/// and elastic idle gaps over a flat list of `RunSpan`s belonging to one trace.
pub fn summarize_trace(spans: &[RunSpan], idle_gap_threshold_ms: i64) -> TraceRollup {
    if spans.is_empty() {
        return TraceRollup::default();
    }

    let mut rollup = TraceRollup {
        span_count: spans.len(),
        trace_start_ms: i64::MAX,
        trace_end_ms: i64::MIN,
        ..TraceRollup::default()
    };

    let mut by_id: HashMap<&str, &RunSpan> = HashMap::with_capacity(spans.len());
    let mut children: HashMap<&str, Vec<&str>> = HashMap::new();
    let mut active_intervals: Vec<(i64, i64)> = Vec::new();

    for s in spans {
        by_id.insert(s.span_id.as_str(), s);
        if let Some(parent) = s.parent_span_id.as_deref() {
            if !parent.is_empty() {
                children.entry(parent).or_default().push(s.span_id.as_str());
            }
        }
        rollup.trace_start_ms = rollup.trace_start_ms.min(s.start_ms);
        rollup.trace_end_ms = rollup.trace_end_ms.max(s.end_ms);
        rollup.total_cost_inr += s.usage.cost_inr;
        rollup.total_cost_usd += s.usage.cost_usd;
        rollup.total_input_tokens += s.usage.input_tokens;
        rollup.total_output_tokens += s.usage.output_tokens;
        rollup.total_cached_tokens += s.usage.cached_tokens;
        rollup.total_fuel_consumed += s.usage.fuel_consumed;

        let is_err = matches!(s.status, SpanStatus::Error { .. });
        if is_err {
            rollup.error_count += 1;
        }

        let exec_entry = rollup.by_executor.entry(s.executor.clone()).or_default();
        exec_entry.count += 1;
        if is_err {
            exec_entry.errors += 1;
        }
        exec_entry.total_duration_ms += s.duration_ms();
        exec_entry.cost_inr += s.usage.cost_inr;
        exec_entry.input_tokens += s.usage.input_tokens;
        exec_entry.output_tokens += s.usage.output_tokens;
        exec_entry.fuel_consumed += s.usage.fuel_consumed;

        // Exclude synthetic parked/idle intervals and container root spans from active compute intervals.
        if !matches!(s.status, SpanStatus::Parked) && s.operation != "way.run" && s.end_ms > s.start_ms {
            active_intervals.push((s.start_ms, s.end_ms));
        }
    }

    rollup.wall_duration_ms = (rollup.trace_end_ms - rollup.trace_start_ms).max(0);

    // Merge overlapping active intervals to compute true active compute time and idle gaps.
    active_intervals.sort_unstable();
    let mut merged: Vec<(i64, i64)> = Vec::new();
    for (start, end) in active_intervals {
        if let Some(last) = merged.last_mut() {
            if start <= last.1 {
                last.1 = last.1.max(end);
                continue;
            }
        }
        merged.push((start, end));
    }

    for (start, end) in &merged {
        rollup.active_compute_ms += end - start;
    }
    let threshold = idle_gap_threshold_ms.max(0);
    for pair in merged.windows(2) {
        let gap_start = pair[0].1;
        let gap_end = pair[1].0;
        let dur = gap_end - gap_start;
        if dur >= threshold && threshold > 0 {
            rollup.idle_gaps.push(IdleGap {
                start_ms: gap_start,
                end_ms: gap_end,
                duration_ms: dur,
            });
        }
    }

    // Critical path via Last Finishing Child (LFC) walk from the latest-ending root span.
    let roots: Vec<&RunSpan> = spans
        .iter()
        .filter(|s| {
            s.parent_span_id
                .as_deref()
                .map(|p| p.is_empty() || !by_id.contains_key(p))
                .unwrap_or(true)
        })
        .collect();

    let mut critical_ids = Vec::new();
    let mut visited: HashSet<&str> = HashSet::new();
    if let Some(mut cur) = roots.into_iter().max_by_key(|s| (s.end_ms, s.duration_ms())) {
        let mut crit_ms = 0i64;
        loop {
            if !visited.insert(cur.span_id.as_str()) {
                break;
            }
            critical_ids.push(cur.span_id.clone());
            let Some(kids) = children.get(cur.span_id.as_str()) else {
                crit_ms += cur.duration_ms();
                break;
            };
            // Pick the Last Finishing Child (LFC); any child finishing earlier has positive slack.
            let next = kids
                .iter()
                .filter_map(|id| by_id.get(id).copied())
                .filter(|c| !matches!(c.status, SpanStatus::Parked))
                .max_by_key(|c| (c.end_ms, c.duration_ms()));
            match next {
                Some(lfc) => {
                    // Add non-overlapping self time of parent before/after LFC if any.
                    let self_before = (lfc.start_ms - cur.start_ms).max(0);
                    let self_after = (cur.end_ms - lfc.end_ms).max(0);
                    crit_ms += self_before + self_after;
                    cur = lfc;
                }
                None => {
                    crit_ms += cur.duration_ms();
                    break;
                }
            }
        }
        rollup.critical_path_ms = crit_ms.min(rollup.wall_duration_ms.max(crit_ms));
    }
    rollup.critical_span_ids = critical_ids;

    rollup
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_span(
        span_id: &str,
        parent: Option<&str>,
        executor: &str,
        start: i64,
        end: i64,
        cost_inr: f64,
    ) -> RunSpan {
        RunSpan {
            trace_id: deterministic_trace_id("room-1"),
            span_id: span_id.to_string(),
            parent_span_id: parent.map(String::from),
            links: Vec::new(),
            room_id: "room-1".to_string(),
            step_coord: Some(span_id.to_string()),
            attempt: 1,
            executor: executor.to_string(),
            harness: None,
            operation: RunSpan::default_operation_for(executor, None).to_string(),
            name: format!("step {span_id}"),
            start_ms: start,
            end_ms: end,
            status: SpanStatus::Ok,
            usage: SpanUsage {
                input_tokens: 100,
                output_tokens: 50,
                cost_inr,
                ..SpanUsage::default()
            },
            security: SpanSecurity::default(),
            attrs: Map::new(),
        }
    }

    #[test]
    fn traceparent_roundtrip_and_validation() {
        let tid = deterministic_trace_id("room-abc");
        let sid = deterministic_span_id("room-abc", "1", 1, "step");
        let tp = format_traceparent(&tid, &sid);
        assert_eq!(parse_traceparent(&tp), Some((tid, sid)));
        assert_eq!(parse_traceparent("00-00000000000000000000000000000000-1234567890abcdef-01"), None);
        assert_eq!(parse_traceparent("bad-header"), None);
    }

    #[test]
    fn strict_zdr_scrubber_drops_content_and_masks_secrets() {
        let mut span = mk_span("s1", None, "model", 0, 1000, 1.5);
        span.security.data_class = "strict_zdr".to_string();
        span.attrs.insert("gen_ai.prompt".into(), Value::String("top secret source code".into()));
        span.attrs.insert("authorization".into(), Value::String("Bearer sk-1234567890abcdef".into()));
        span.attrs.insert("note".into(), Value::String("lease krt1.abcdef1234567890 ok".into()));

        scrub_span(&mut span);
        assert!(span.security.redacted);
        assert!(!span.attrs.contains_key("gen_ai.prompt"));
        assert!(span.attrs.contains_key("gen_ai.prompt_sha256"));
        assert_eq!(span.attrs.get("gen_ai.prompt_bytes"), Some(&Value::from(22u64)));
        assert_eq!(span.attrs.get("authorization"), Some(&Value::String("[REDACTED]".into())));
        assert_eq!(span.attrs.get("note"), Some(&Value::String("lease [REDACTED] ok".into())));
    }

    #[test]
    fn summarize_trace_picks_last_finishing_child_and_splices_idle_gap() {
        let mut root = mk_span("root", None, "procedure", 0, 20_000, 0.0);
        root.operation = "way.run".to_string();
        let fast = mk_span("2a", Some("root"), "mcp", 1_000, 2_000, 0.2);
        let slow = mk_span("2b", Some("root"), "model", 1_000, 4_000, 1.8);
        // 12-second idle gap (4_000 -> 16_000) while human is away
        let after = mk_span("3", Some("root"), "python", 16_000, 20_000, 0.5);

        let rollup = summarize_trace(&[root, fast, slow, after], 5_000);
        assert_eq!(rollup.span_count, 4);
        assert!((rollup.total_cost_inr - 2.5).abs() < 1e-9);
        assert_eq!(rollup.idle_gaps.len(), 1);
        assert_eq!(rollup.idle_gaps[0].duration_ms, 12_000);
        assert_eq!(rollup.active_compute_ms, 7_000); // 3000 + 4000
        assert!(rollup.critical_span_ids.contains(&"3".to_string()));
        assert!(!rollup.critical_span_ids.contains(&"2a".to_string()));
    }
}
