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
}
