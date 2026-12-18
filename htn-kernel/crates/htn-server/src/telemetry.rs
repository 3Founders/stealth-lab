//! W3C trace context and OTLP export (`slice08spec.md` §3.5).
//!
//! A request that opens a room carries a `traceparent` and usually an `X-Request-ID`. Both are
//! carried into the room's logs and back out on every kernel call, so one trace follows a purchase
//! from the gateway through the room worker into the model or tool endpoint.
//!
//! ## Export is opt-in and fire-and-forget
//!
//! `OTEL_EXPORTER_OTLP_ENDPOINT` unset means every span is dropped: a deployment without a collector
//! pays nothing. Set, spans go to `{endpoint}/v1/traces` as OTLP/JSON, in a detached task, with a
//! short timeout. A collector that is down must never fail a run — the span is observability, and the
//! run is the product. That is why `record` never awaits and never propagates an error.
//!
//! ## What a span may carry
//!
//! Attributes are ids and counts: `run_id`, `coord`, `executor`, `status`, `cost_inr`. Never a field
//! value, a prompt, or a tool argument — a trace backend is not a place a `PRIVATE` value may land.

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use axum::http::HeaderMap;

/// One request's trace identity.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TraceContext {
    /// 32 hex characters, lowercase.
    pub trace_id: String,
    /// 16 hex characters: the span the caller was in when it called us.
    pub parent_span_id: String,
    /// The gateway's own request id, when it sent one.
    pub request_id: Option<String>,
}

impl TraceContext {
    /// Parse the inbound headers. `traceparent` is the standard; `X-Request-ID` alone still gives
    /// the logs something to join on, with a fresh trace id.
    pub fn from_headers(headers: &HeaderMap) -> Option<Self> {
        let request_id = headers
            .get("x-request-id")
            .and_then(|value| value.to_str().ok())
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty());

        if let Some(raw) = headers.get("traceparent").and_then(|v| v.to_str().ok()) {
            // version-traceid-parentid-flags
            let parts: Vec<&str> = raw.trim().split('-').collect();
            if parts.len() == 4
                && parts[1].len() == 32
                && parts[2].len() == 16
                && parts[1].chars().all(|c| c.is_ascii_hexdigit())
                && parts[2].chars().all(|c| c.is_ascii_hexdigit())
            {
                return Some(Self {
                    trace_id: parts[1].to_ascii_lowercase(),
                    parent_span_id: parts[2].to_ascii_lowercase(),
                    request_id,
                });
            }
        }

        request_id.map(|request_id| Self {
            trace_id: hex_id(16),
            parent_span_id: hex_id(8),
            request_id: Some(request_id),
        })
    }

    /// The `traceparent` this kernel sends onward: the caller's trace, this kernel's span as parent.
    pub fn traceparent(&self, span_id: &str) -> String {
        format!("00-{}-{}-01", self.trace_id, span_id)
    }
}

/// One finished span, in the shape OTLP/JSON wants.
#[derive(Clone, Debug)]
pub struct Span {
    pub trace_id: String,
    pub span_id: String,
    pub parent_span_id: String,
    pub name: String,
    pub start_ms: u64,
    pub end_ms: u64,
    pub attributes: Vec<(String, String)>,
}

impl Span {
    pub fn new(trace: &TraceContext, name: impl Into<String>, start_ms: u64) -> Self {
        Self {
            trace_id: trace.trace_id.clone(),
            span_id: hex_id(8),
            parent_span_id: trace.parent_span_id.clone(),
            name: name.into(),
            start_ms,
            end_ms: start_ms,
            attributes: Vec::new(),
        }
    }

    pub fn attr(mut self, key: impl Into<String>, value: impl Into<String>) -> Self {
        self.attributes.push((key.into(), value.into()));
        self
    }

    pub fn finish(mut self, end_ms: u64) -> Self {
        self.end_ms = end_ms.max(self.start_ms);
        self
    }

    fn to_otlp(&self) -> serde_json::Value {
        serde_json::json!({
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id,
            "name": self.name,
            "kind": 1,
            "startTimeUnixNano": (self.start_ms * 1_000_000).to_string(),
            "endTimeUnixNano": (self.end_ms * 1_000_000).to_string(),
            "attributes": self.attributes.iter().map(|(key, value)| serde_json::json!({
                "key": key,
                "value": { "stringValue": value },
            })).collect::<Vec<_>>(),
        })
    }
}

/// The exporter. `None` when `OTEL_EXPORTER_OTLP_ENDPOINT` is unset, which is the no-op case.
#[derive(Clone)]
pub struct Telemetry {
    endpoint: String,
    service: String,
    client: reqwest::Client,
}

impl Telemetry {
    pub fn from_env() -> Option<Self> {
        let endpoint = std::env::var("OTEL_EXPORTER_OTLP_ENDPOINT").ok()?;
        let endpoint = endpoint.trim().trim_end_matches('/').to_string();
        if endpoint.is_empty() {
            return None;
        }
        let service = std::env::var("OTEL_SERVICE_NAME")
            .ok()
            .filter(|name| !name.trim().is_empty())
            .unwrap_or_else(|| "kell-kernel".to_string());
        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(2))
            .build()
            .ok()?;
        Some(Self {
            endpoint,
            service,
            client,
        })
    }

    /// Send one span. Detached and best-effort: a collector that is down is not a run failure.
    pub fn record(&self, span: Span) {
        let body = serde_json::json!({
            "resourceSpans": [{
                "resource": { "attributes": [
                    { "key": "service.name", "value": { "stringValue": self.service } },
                ]},
                "scopeSpans": [{
                    "scope": { "name": "kell-kernel" },
                    "spans": [ span.to_otlp() ],
                }],
            }],
        });
        let url = format!("{}/v1/traces", self.endpoint);
        let client = self.client.clone();
        // Not `tokio::spawn`: a span must not keep a room's task alive, and a test may drive this
        // without a runtime. `record` is called from a task that already has one, so spawn is fine;
        // the fallback keeps it usable from a synchronous context too.
        if tokio::runtime::Handle::try_current().is_ok() {
            tokio::spawn(async move {
                let _ = client
                    .post(&url)
                    .header("content-type", "application/json")
                    .json(&body)
                    .send()
                    .await;
            });
        }
    }

    /// Export a scrubbed `RunSpan` as OTLP/JSON (Slice 27).
    /// Respects `strict_zdr`: never exports `strict_zdr` spans externally unless
    /// `KELL_OTEL_ALLOW_ZDR=1` is explicitly configured by the operator.
    pub fn record_run_span(&self, span: &htn_core::telemetry::RunSpan) {
        if span.security.data_class.eq_ignore_ascii_case("strict_zdr")
            && std::env::var("KELL_OTEL_ALLOW_ZDR").ok().as_deref() != Some("1")
        {
            return;
        }
        let body = serde_json::json!({
            "resourceSpans": [{
                "resource": { "attributes": [
                    { "key": "service.name", "value": { "stringValue": self.service } },
                ]},
                "scopeSpans": [{
                    "scope": { "name": "kell-kernel" },
                    "spans": [ span.to_otlp_json() ],
                }],
            }],
        });
        let url = format!("{}/v1/traces", self.endpoint);
        let client = self.client.clone();
        if tokio::runtime::Handle::try_current().is_ok() {
            tokio::spawn(async move {
                let _ = client
                    .post(&url)
                    .header("content-type", "application/json")
                    .json(&body)
                    .send()
                    .await;
            });
        }
    }
}

/// Maximum number of OTLP spans accepted per single sandbox proxy request.
pub const MAX_OTLP_SPANS_PER_REQUEST: usize = 500;

/// Decode an OTLP/JSON `ExportTraceServiceRequest` from a sandbox coding harness
/// (Claude Code, Codex CLI, `pi`, etc.), pin every span's `trace_id` and root `parent_span_id`
/// to the leased step (preventing cross-tenant span spoofing), normalize `gen_ai.*` /
/// `claude_code.*` usage fields, and run the ZDR edge scrubber.
pub fn ingest_otlp_json(
    payload: &serde_json::Value,
    room_id: &str,
    step_coord: Option<&str>,
    leased_trace_id: &str,
    leased_parent_span_id: &str,
    data_class: &str,
    harness: Option<&str>,
) -> Vec<htn_core::telemetry::RunSpan> {
    use htn_core::telemetry::{scrub_span, RunSpan, SpanSecurity, SpanStatus, SpanUsage};

    // Collect all local span_ids first so internal sandbox parent-child edges are preserved,
    // while sandbox root spans get pinned under `leased_parent_span_id`.
    let mut raw_spans: Vec<&serde_json::Value> = Vec::new();
    if let Some(res_spans) = payload.get("resourceSpans").and_then(|v| v.as_array()) {
        for rs in res_spans {
            if let Some(scope_spans) = rs.get("scopeSpans").and_then(|v| v.as_array()) {
                for ss in scope_spans {
                    if let Some(spans) = ss.get("spans").and_then(|v| v.as_array()) {
                        for sp in spans {
                            if raw_spans.len() >= MAX_OTLP_SPANS_PER_REQUEST {
                                break;
                            }
                            raw_spans.push(sp);
                        }
                    }
                }
            }
        }
    }

    let local_ids: std::collections::HashSet<String> = raw_spans
        .iter()
        .filter_map(|sp| sp.get("spanId").and_then(|v| v.as_str()).map(|s| s.to_ascii_lowercase()))
        .collect();

    let mut out = Vec::with_capacity(raw_spans.len());
    for (idx, sp) in raw_spans.into_iter().enumerate() {
        let span_id = sp
            .get("spanId")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_ascii_lowercase())
            .unwrap_or_else(|| {
                htn_core::telemetry::deterministic_span_id(
                    room_id,
                    step_coord.unwrap_or("sandbox"),
                    idx as u32,
                    "otlp",
                )
            });

        let raw_parent = sp
            .get("parentSpanId")
            .and_then(|v| v.as_str())
            .map(|s| s.to_ascii_lowercase())
            .filter(|s| !s.is_empty() && !s.chars().all(|c| c == '0'));

        let parent_span_id = match raw_parent {
            Some(ref p) if local_ids.contains(p) => Some(p.clone()),
            _ => Some(leased_parent_span_id.to_string()),
        };

        let start_ms = parse_unix_nano_to_ms(sp.get("startTimeUnixNano"));
        let end_ms = parse_unix_nano_to_ms(sp.get("endTimeUnixNano")).max(start_ms);
        let name = sp
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("sandbox.span")
            .to_string();

        let mut attrs = serde_json::Map::new();
        let mut usage = SpanUsage::default();
        let mut operation = "invoke_agent".to_string();

        if let Some(attr_arr) = sp.get("attributes").and_then(|v| v.as_array()) {
            for kv in attr_arr {
                let Some(key) = kv.get("key").and_then(|v| v.as_str()) else {
                    continue;
                };
                let val = extract_otlp_any_value(kv.get("value"));
                match key {
                    "gen_ai.operation.name" => {
                        if let Some(s) = val.as_str() {
                            operation = s.to_string();
                        }
                    }
                    "gen_ai.usage.input_tokens" | "gen_ai.usage.prompt_tokens" | "claude_code.token.usage.input" => {
                        usage.input_tokens += val.as_u64().unwrap_or(0);
                    }
                    "gen_ai.usage.output_tokens" | "gen_ai.usage.completion_tokens" | "claude_code.token.usage.output" => {
                        usage.output_tokens += val.as_u64().unwrap_or(0);
                    }
                    "gen_ai.usage.cached_tokens" | "claude_code.token.usage.cacheRead" => {
                        usage.cached_tokens += val.as_u64().unwrap_or(0);
                    }
                    "gen_ai.cost.usd" | "claude_code.cost.usage" => {
                        usage.cost_usd += val.as_f64().unwrap_or(0.0);
                    }
                    _ => {}
                }
                attrs.insert(key.to_string(), val);
            }
        }

        let status = match sp.get("status").and_then(|s| s.get("code")).and_then(|c| c.as_i64()) {
            Some(2) => SpanStatus::Error {
                code: Some("OTLP_ERROR".to_string()),
                message: sp
                    .get("status")
                    .and_then(|s| s.get("message"))
                    .and_then(|m| m.as_str())
                    .unwrap_or("span error")
                    .to_string(),
            },
            _ => SpanStatus::Ok,
        };

        let mut run_span = RunSpan {
            trace_id: leased_trace_id.to_string(),
            span_id,
            parent_span_id,
            links: Vec::new(),
            room_id: room_id.to_string(),
            step_coord: step_coord.map(String::from),
            attempt: 1,
            executor: "model".to_string(),
            harness: harness.map(String::from),
            operation,
            name,
            start_ms,
            end_ms,
            status,
            usage,
            security: SpanSecurity {
                data_class: data_class.to_string(),
                ..SpanSecurity::default()
            },
            attrs,
        };
        scrub_span(&mut run_span);
        out.push(run_span);
    }
    out
}

fn parse_unix_nano_to_ms(val: Option<&serde_json::Value>) -> i64 {
    match val {
        Some(serde_json::Value::String(s)) => s.parse::<u128>().map(|n| (n / 1_000_000) as i64).unwrap_or(0),
        Some(serde_json::Value::Number(n)) => n.as_u64().map(|v| (v / 1_000_000) as i64).unwrap_or(0),
        _ => 0,
    }
}

fn extract_otlp_any_value(val: Option<&serde_json::Value>) -> serde_json::Value {
    let Some(obj) = val.and_then(|v| v.as_object()) else {
        return serde_json::Value::Null;
    };
    if let Some(s) = obj.get("stringValue").and_then(|v| v.as_str()) {
        return serde_json::Value::String(s.to_string());
    }
    if let Some(b) = obj.get("boolValue").and_then(|v| v.as_bool()) {
        return serde_json::Value::Bool(b);
    }
    if let Some(i) = obj.get("intValue") {
        if let Some(n) = i.as_i64() {
            return serde_json::Value::from(n);
        }
        if let Some(s) = i.as_str().and_then(|s| s.parse::<i64>().ok()) {
            return serde_json::Value::from(s);
        }
    }
    if let Some(d) = obj.get("doubleValue").and_then(|v| v.as_f64()) {
        return serde_json::Value::from(d);
    }
    serde_json::Value::Object(obj.clone())
}

/// Where each room's trace lives until the room finishes.
///
/// The worker runs in its own task, so a task-local set by the route cannot reach it. A bounded map
/// on `AppState` can: the route stores the context under the run id, the worker reads it, and a
/// finished room's entry is dropped.
#[derive(Default)]
pub struct TraceTable {
    by_run: Mutex<HashMap<String, TraceContext>>,
}

impl TraceTable {
    /// 1,024 rooms' worth of trace context; past that the oldest entries go.
    const CAP: usize = 1024;

    pub fn insert(&self, run_id: &str, context: TraceContext) {
        let mut table = self.by_run.lock().unwrap_or_else(|p| p.into_inner());
        if table.len() >= Self::CAP && !table.contains_key(run_id) {
            if let Some(oldest) = table.keys().next().cloned() {
                table.remove(&oldest);
            }
        }
        table.insert(run_id.to_string(), context);
    }

    pub fn get(&self, run_id: &str) -> Option<TraceContext> {
        self.by_run
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(run_id)
            .cloned()
    }

    pub fn forget(&self, run_id: &str) {
        self.by_run
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(run_id);
    }
}

fn hex_id(bytes: usize) -> String {
    // A deterministic, dependency-free id: the clock and a counter, not a cryptographic token. A
    // trace id is an identifier, never a secret.
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_nanos())
        .unwrap_or(0);
    let mut value = now;
    value ^= (std::process::id() as u128) << 64;
    let mut out = String::with_capacity(bytes * 2);
    for index in 0..bytes {
        let byte = ((value >> (index * 8)) & 0xff) as u8;
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn headers(pairs: &[(&str, &str)]) -> HeaderMap {
        let mut map = HeaderMap::new();
        for (name, value) in pairs {
            map.insert(
                axum::http::HeaderName::from_bytes(name.as_bytes()).unwrap(),
                value.parse().unwrap(),
            );
        }
        map
    }

    #[test]
    fn a_traceparent_is_parsed_and_re_emitted_with_this_kernels_span() {
        let context = TraceContext::from_headers(&headers(&[(
            "traceparent",
            "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        )]))
        .expect("a valid traceparent");
        assert_eq!(context.trace_id, "4bf92f3577b34da6a3ce929d0e0e4736");
        assert_eq!(context.parent_span_id, "00f067aa0ba902b7");
        let out = context.traceparent("abcdef0123456789");
        assert_eq!(
            out, "00-4bf92f3577b34da6a3ce929d0e0e4736-abcdef0123456789-01",
            "the caller's trace id is preserved and our span becomes the parent"
        );
    }

    #[test]
    fn a_malformed_traceparent_falls_back_to_the_request_id() {
        let context = TraceContext::from_headers(&headers(&[
            ("traceparent", "not-a-traceparent"),
            ("x-request-id", "req-42"),
        ]))
        .expect("the request id is enough");
        assert_eq!(context.request_id.as_deref(), Some("req-42"));
        assert_eq!(context.trace_id.len(), 32);
        assert_eq!(context.parent_span_id.len(), 16);
    }

    #[test]
    fn no_headers_means_no_trace() {
        assert!(TraceContext::from_headers(&headers(&[])).is_none());
    }

    #[test]
    fn an_unset_endpoint_is_a_no_op() {
        // The env var is not set in the test process, so there is no exporter and `record` is never
        // reachable through it. This is the "zero blast radius" contract.
        std::env::remove_var("OTEL_EXPORTER_OTLP_ENDPOINT");
        assert!(Telemetry::from_env().is_none());
    }

    #[test]
    fn otlp_ingest_pins_trace_and_parent_and_scrubs_zdr() {
        let payload = serde_json::json!({
            "resourceSpans": [{
                "scopeSpans": [{
                    "spans": [
                        {
                            "traceId": "ffffffffffffffffffffffffffffffff",
                            "spanId": "1111111111111111",
                            "parentSpanId": "",
                            "name": "claude.turn",
                            "startTimeUnixNano": "1000000000",
                            "endTimeUnixNano": "2000000000",
                            "attributes": [
                                { "key": "gen_ai.operation.name", "value": { "stringValue": "chat" } },
                                { "key": "gen_ai.usage.input_tokens", "value": { "intValue": "420" } },
                                { "key": "gen_ai.prompt", "value": { "stringValue": "private repo code" } }
                            ]
                        },
                        {
                            "traceId": "ffffffffffffffffffffffffffffffff",
                            "spanId": "2222222222222222",
                            "parentSpanId": "1111111111111111",
                            "name": "bash.exec",
                            "startTimeUnixNano": "1200000000",
                            "endTimeUnixNano": "1500000000",
                            "attributes": [
                                { "key": "gen_ai.operation.name", "value": { "stringValue": "execute_tool" } }
                            ]
                        }
                    ]
                }]
            }]
        });

        let spans = ingest_otlp_json(
            &payload,
            "room-99",
            Some("4"),
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "bbbbbbbbbbbbbbbb",
            "strict_zdr",
            Some("claude-code"),
        );
        assert_eq!(spans.len(), 2);
        // Both spans pinned to leased trace_id (spoofed fff... ignored).
        assert_eq!(spans[0].trace_id, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
        assert_eq!(spans[1].trace_id, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
        // Root sandbox span pinned under leased parent_span_id; internal child keeps its local parent!
        assert_eq!(spans[0].parent_span_id.as_deref(), Some("bbbbbbbbbbbbbbbb"));
        assert_eq!(spans[1].parent_span_id.as_deref(), Some("1111111111111111"));
        assert_eq!(spans[0].usage.input_tokens, 420);
        // ZDR dropped raw prompt and kept sha256/bytes.
        assert!(!spans[0].attrs.contains_key("gen_ai.prompt"));
        assert!(spans[0].attrs.contains_key("gen_ai.prompt_sha256"));
    }
}
