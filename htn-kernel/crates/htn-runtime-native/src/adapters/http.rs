//! Plain HTTP: the REST / FastAPI / Modal / VM case, including `202 Accepted`.
//!
//! A step that posts to an arbitrary `https://` URL is the most common case, so this is the
//! adapter everything else is measured against. It sends the projected inputs as JSON with four
//! headers that make the call attributable and idempotent, and it treats `202` as a first-class
//! answer rather than an error: a GPU job or a VM build is allowed to say "later".
//!
//! ## Cost
//!
//! A gateway that meters the call may return `X-HTN-Metered-Cost-INR`. That value is **clamped**
//! to the step's `max_cost_inr` — a gateway can report less than the bid, never more. When the
//! header is absent the step is charged its bid on completion. Either way the host decides, and
//! the number is never taken from the response body.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde_json::Value;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::HalError;

/// How long a standard short HTTP / tool request may take.
pub const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);

/// How long a governed LLM synthesis step (`/v1/chat/completions`) may take.
/// Long LaTeX/HTML synthesis turns routinely take 70–150 s on reasoning models; killing them at
/// 60 s aborts the whole Way right before the provider returns `200 OK`.
pub const MODEL_REQUEST_TIMEOUT: Duration = Duration::from_secs(240);

/// How many requests may be in flight to one *external* host at once.
///
/// One slow external host used to be able to hold every worker and every room behind it. The
/// permit is taken per host, so a stalled `api.slow.example` blocks only itself.
pub const MAX_IN_FLIGHT_PER_HOST: usize = 4;

/// Default concurrency ceiling for trusted internal Kell platform gateways (model / tool / sandbox).
/// Prevents all rooms from bottlenecking behind 4 permits on the single internal gateway host.
pub const DEFAULT_INTERNAL_GATEWAY_CONCURRENCY: usize = 32;

/// Maximum number of distinct host semaphores cached in memory before evicting idle entries.
const MAX_TRACKED_HOSTS: usize = 256;

/// How long a request waits for a host bulkhead permit before failing fast.
const BULKHEAD_ACQUIRE_TIMEOUT: Duration = Duration::from_secs(30);

fn internal_gateway_concurrency() -> usize {
    std::env::var("HTN_GATEWAY_CONCURRENCY")
        .ok()
        .and_then(|s| s.trim().parse::<usize>().ok())
        .map(|n| n.clamp(4, 256))
        .unwrap_or(DEFAULT_INTERNAL_GATEWAY_CONCURRENCY)
}

pub fn is_internal_gateway_host(host: &str) -> bool {
    let low = host.trim().to_ascii_lowercase();
    if low.is_empty() {
        return false;
    }
    if matches!(
        low.as_str(),
        "kell-mcp.railway.internal" | "mcp.kell.org.in" | "api.kell.org.in" | "localhost" | "127.0.0.1" | "::1" | "[::1]"
    ) || low.ends_with(".railway.internal")
    {
        return true;
    }
    for env_key in ["HTN_MODEL_ENDPOINT", "HTN_TOOL_GATEWAY", "HTN_SCRIPT_RUNNER_URL"] {
        if let Ok(raw) = std::env::var(env_key) {
            if let Ok(parsed) = url::Url::parse(raw.trim()) {
                if parsed
                    .host_str()
                    .map(|h| h.eq_ignore_ascii_case(&low))
                    .unwrap_or(false)
                {
                    return true;
                }
            }
        }
    }
    false
}

#[derive(Clone, Debug)]
pub struct HttpOutcome {
    pub status: u16,
    pub location: Option<String>,
    pub metered_cost_inr: Option<f64>,
    pub retry_after_secs: Option<u64>,
    pub body: Value,
}

/// A client for the host's own configured endpoints: it follows redirects and has a long backstop.
pub fn client() -> Result<reqwest::Client, HalError> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(300))
        .connect_timeout(Duration::from_secs(15))
        .user_agent("kell/0.1")
        .build()
        .map_err(|e| HalError::Transport(format!("building the HTTP client: {e}")))
}

/// A client for URLs that came out of a document: it does **not** follow redirects.
///
/// A redirect is how an SSRF guard is bypassed without ever resolving a private name in the URL:
/// `https://public.example` answers `302 https://169.254.169.254/`. `check_endpoint` sees a public
/// host, and the client then goes wherever the answer points. With redirects off, the 3xx is the
/// answer and [`read`] refuses it.
pub fn guarded_client() -> Result<reqwest::Client, HalError> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(300))
        .connect_timeout(Duration::from_secs(15))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("kell/0.1")
        .build()
        .map_err(|e| HalError::Transport(format!("building the guarded HTTP client: {e}")))
}

fn bulkheads() -> &'static Mutex<HashMap<String, Arc<Semaphore>>> {
    static BULKHEADS: OnceLock<Mutex<HashMap<String, Arc<Semaphore>>>> = OnceLock::new();
    BULKHEADS.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Take one of a host's permits, waiting up to `BULKHEAD_ACQUIRE_TIMEOUT` before failing fast.
/// Trusted internal Kell gateways get a higher concurrency ceiling than untrusted external hosts,
/// and idle entries are evicted when the host map reaches `MAX_TRACKED_HOSTS`.
async fn enter(host: &str) -> Result<OwnedSemaphorePermit, HalError> {
    let limit = if is_internal_gateway_host(host) {
        internal_gateway_concurrency()
    } else {
        MAX_IN_FLIGHT_PER_HOST
    };
    let semaphore = {
        let mut map = bulkheads().lock().unwrap_or_else(|p| p.into_inner());
        if !map.contains_key(host) && map.len() >= MAX_TRACKED_HOSTS {
            // Evict idle host semaphores (strong_count == 1 means no in-flight requests or waiters).
            map.retain(|_, sem| Arc::strong_count(sem) > 1);
        }
        Arc::clone(
            map.entry(host.to_string())
                .or_insert_with(|| Arc::new(Semaphore::new(limit))),
        )
    };
    match tokio::time::timeout(BULKHEAD_ACQUIRE_TIMEOUT, semaphore.acquire_owned()).await {
        Ok(Ok(permit)) => Ok(permit),
        Ok(Err(_)) => Err(HalError::Transport(format!(
            "the bulkhead for {host} was closed"
        ))),
        Err(_) => Err(HalError::Transport(format!(
            "the bulkhead for {host} timed out after {}s (host saturated)",
            BULKHEAD_ACQUIRE_TIMEOUT.as_secs()
        ))),
    }
}

pub async fn post_json(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
) -> Result<HttpOutcome, HalError> {
    post_json_with_timeout(client, url, body, headers, REQUEST_TIMEOUT).await
}

pub async fn post_json_with_timeout(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
    timeout: Duration,
) -> Result<HttpOutcome, HalError> {
    post_json_inner(client, url, body, headers, timeout, None).await
}

/// Slice 37.12: AWS Builders' Library Full Jitter (`random(0, min(cap, base * 2^attempt))`).
/// Uses a fast atomic-mixed clock hash so we need zero extra PRNG crate dependencies.
fn full_jitter_ms(base_ms: u64, cap_ms: u64, attempt: u64) -> u64 {
    static SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
    let exp_bound = base_ms
        .saturating_mul(1u64 << attempt.min(6))
        .min(cap_ms)
        .max(1);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos() as u64)
        .unwrap_or(0);
    let seq = SEQ.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let mixed = nanos
        .wrapping_mul(6364136223846793005)
        .wrapping_add(seq.wrapping_mul(1442695040888963407));
    (mixed % exp_bound).max(150)
}

async fn post_json_inner(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
    timeout: Duration,
    bulkhead_host: Option<&str>,
) -> Result<HttpOutcome, HalError> {
    let mut last_err = String::new();
    for attempt in 0..3u64 {
        let permit = match bulkhead_host {
            Some(host) => Some(enter(host).await?),
            None => None,
        };
        let mut request = client.post(url).json(body).timeout(timeout);
        for (name, value) in headers {
            request = request.header(name.as_str(), value.as_str());
        }
        let outcome = request.send().await;
        match outcome {
            Ok(response) => {
                let status = response.status().as_u16();
                if attempt < 2 && matches!(status, 429 | 502 | 503 | 504) {
                    let retry_after_ms = response
                        .headers()
                        .get(reqwest::header::RETRY_AFTER)
                        .and_then(|v| v.to_str().ok())
                        .and_then(|s| s.trim().parse::<u64>().ok())
                        .map(|secs| secs.clamp(1, 8) * 1000)
                        .unwrap_or_else(|| full_jitter_ms(1200, 6000, attempt));
                    // Release the bulkhead permit BEFORE sleeping so retry backoffs never starve slots.
                    drop(response);
                    drop(permit);
                    tokio::time::sleep(Duration::from_millis(retry_after_ms)).await;
                    continue;
                }
                let parsed = read(response, url).await;
                drop(permit);
                return parsed;
            }
            Err(e) => {
                drop(permit);
                let kind = if e.is_timeout() {
                    "timeout"
                } else if e.is_connect() {
                    "connect"
                } else {
                    "network"
                };
                let src = std::error::Error::source(&e)
                    .map(|s| format!(" ({s})"))
                    .unwrap_or_default();
                last_err = format!("POST {url} [{kind}]: {e}{src}");
                // Retry on transient connect/socket drops (e.g. rolling deploy drain), never on full timeout.
                if attempt < 2 && !e.is_timeout() {
                    tokio::time::sleep(Duration::from_millis(full_jitter_ms(1000, 5000, attempt))).await;
                    continue;
                }
                return Err(HalError::Transport(last_err));
            }
        }
    }
    Err(HalError::Transport(last_err))
}

/// A POST to a URL a document named: redirects refused, one host's permits honoured, and — when
/// `resolve` is set — the name resolved and refused if any address is not public.
///
/// `resolve` is off only for a deployment that runs against private endpoints on purpose (a local
/// model gateway, the test mocks). The binary turns it on; see `NativeHal::with_ssrf_guard`.
pub async fn guarded_post_json(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
    resolve: bool,
) -> Result<HttpOutcome, HalError> {
    guarded_post_json_with_timeout(client, url, body, headers, resolve, REQUEST_TIMEOUT).await
}

pub async fn guarded_post_json_with_timeout(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
    resolve: bool,
    timeout: Duration,
) -> Result<HttpOutcome, HalError> {
    let host = outbound_host(url, resolve).await?;
    post_json_inner(client, url, body, headers, timeout, Some(&host)).await
}

/// The host to hold a bulkhead permit for. With `resolve`, the URL is checked as well, so a private
/// address is refused before a socket is opened.
async fn outbound_host(url: &str, resolve: bool) -> Result<String, HalError> {
    if resolve {
        return Ok(crate::native_hal::check_endpoint(url)
            .await?
            .host_str()
            .unwrap_or_default()
            .to_string());
    }
    Ok(url::Url::parse(url)
        .ok()
        .and_then(|parsed| parsed.host_str().map(str::to_string))
        .unwrap_or_default())
}

pub async fn get_json(
    client: &reqwest::Client,
    url: &str,
    headers: &[(String, String)],
) -> Result<HttpOutcome, HalError> {
    let mut request = client.get(url).timeout(REQUEST_TIMEOUT);
    for (name, value) in headers {
        request = request.header(name.as_str(), value.as_str());
    }
    let response = request
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    read(response, url).await
}

pub async fn guarded_get_json(
    client: &reqwest::Client,
    url: &str,
    headers: &[(String, String)],
    resolve: bool,
) -> Result<HttpOutcome, HalError> {
    let _permit = enter(&outbound_host(url, resolve).await?).await?;
    get_json(client, url, headers).await
}

pub async fn get_bytes(client: &reqwest::Client, url: &str) -> Result<Vec<u8>, HalError> {
    let response = client
        .get(url)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    if !response.status().is_success() {
        return Err(HalError::Transport(format!(
            "GET {url} answered {}",
            response.status().as_u16()
        )));
    }
    let bytes = response
        .bytes()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url} body: {e}")))?;
    Ok(bytes.to_vec())
}

/// Fetch a `.wasm` from a URL a document named. The bytes are executable, so a redirect is refused
/// rather than followed to wherever it points.
pub async fn guarded_get_bytes(
    client: &reqwest::Client,
    url: &str,
    resolve: bool,
) -> Result<Vec<u8>, HalError> {
    let _permit = enter(&outbound_host(url, resolve).await?).await?;
    let response = client
        .get(url)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    refuse_redirect(response.status().as_u16(), url)?;
    if !response.status().is_success() {
        return Err(HalError::Transport(format!(
            "GET {url} answered {}",
            response.status().as_u16()
        )));
    }
    let bytes = response
        .bytes()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url} body: {e}")))?;
    Ok(bytes.to_vec())
}

pub async fn get_text(client: &reqwest::Client, url: &str) -> Result<String, HalError> {
    let response = client
        .get(url)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    refuse_redirect(response.status().as_u16(), url)?;
    if !response.status().is_success() {
        return Err(HalError::Transport(format!(
            "GET {url} answered {}",
            response.status().as_u16()
        )));
    }
    response
        .text()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url} body: {e}")))
}

pub async fn guarded_get_text(
    client: &reqwest::Client,
    url: &str,
    resolve: bool,
) -> Result<String, HalError> {
    let _permit = enter(&outbound_host(url, resolve).await?).await?;
    get_text(client, url).await
}

/// Fetched locator artifact with its resolved filename and raw bytes.
#[derive(Clone, Debug)]
pub struct LocatorFetch {
    pub filename: String,
    pub bytes: Vec<u8>,
    pub content_type: String,
    pub final_url: String,
}

/// Extract a Google Drive file ID from `/file/d/<ID>/view`, `/open?id=<ID>`, or `/uc?...id=<ID>`.
pub fn extract_google_drive_file_id(raw_url: &str) -> Option<String> {
    let parsed = url::Url::parse(raw_url.trim()).ok()?;
    let host = parsed.host_str()?.to_ascii_lowercase();
    if host != "drive.google.com" && host != "drive.usercontent.google.com" {
        return None;
    }
    let path = parsed.path();
    // /file/d/<ID>/...
    if let Some(rest) = path.strip_prefix("/file/d/") {
        let id = rest.split('/').next().unwrap_or("").trim();
        if is_valid_gdrive_id(id) {
            return Some(id.to_string());
        }
    }
    // /open?id=<ID> or /uc?id=<ID>&export=download or /download?id=<ID>
    if matches!(path, "/open" | "/uc" | "/download") {
        for (k, v) in parsed.query_pairs() {
            if k == "id" && is_valid_gdrive_id(v.trim()) {
                return Some(v.trim().to_string());
            }
        }
    }
    None
}

fn is_valid_gdrive_id(id: &str) -> bool {
    (10..=128).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

/// Rewrite Google Drive share URLs (`/file/d/<ID>/view`, `/open?id=<ID>`, `/uc?id=<ID>`) to
/// direct download `https://drive.google.com/uc?export=download&id=<ID>`.
pub fn rewrite_google_drive_url(raw_url: &str) -> (String, bool) {
    if let Some(id) = extract_google_drive_file_id(raw_url) {
        return (
            format!("https://drive.google.com/uc?export=download&id={id}"),
            true,
        );
    }
    (raw_url.trim().to_string(), false)
}

/// Extract a safe basename from an HTTP `Content-Disposition` header (`filename*=UTF-8''...` or `filename="..."`).
pub fn extract_content_disposition_filename(header_val: &str) -> Option<String> {
    let mut candidate: Option<String> = None;
    for part in header_val.split(';') {
        let trimmed = part.trim();
        if let Some(rest) = trimmed
            .strip_prefix("filename*=")
            .or_else(|| trimmed.strip_prefix("FILENAME*="))
        {
            let val = rest.trim().trim_matches('"');
            let encoded = val
                .split_once("''")
                .map(|(_, r)| r)
                .unwrap_or(val);
            let decoded = percent_decode_utf8(encoded);
            if let Some(safe) = sanitize_locator_filename(&decoded) {
                return Some(safe);
            }
        } else if let Some(rest) = trimmed
            .strip_prefix("filename=")
            .or_else(|| trimmed.strip_prefix("FILENAME="))
        {
            let val = rest.trim().trim_matches('"').trim_matches('\'');
            if let Some(safe) = sanitize_locator_filename(val) {
                candidate = Some(safe);
            }
        }
    }
    candidate
}

fn percent_decode_utf8(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

pub fn sanitize_locator_filename(raw: &str) -> Option<String> {
    let base = raw
        .trim()
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("")
        .trim();
    if base.is_empty() || base == "." || base == ".." {
        return None;
    }
    let cleaned: String = base
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '_'
            }
        })
        .take(120)
        .collect();
    if cleaned.is_empty() || cleaned.chars().all(|c| c == '.' || c == '_') {
        return None;
    }
    Some(cleaned)
}

/// True when `bytes` begins with an HTML document (`<!DOCTYPE html` or `<html`), ignoring BOM/whitespace.
pub fn is_html_payload(bytes: &[u8]) -> bool {
    let trimmed = bytes
        .strip_prefix(&[0xEF, 0xBB, 0xBF])
        .unwrap_or(bytes);
    let prefix = String::from_utf8_lossy(&trimmed[..trimmed.len().min(512)]);
    let low = prefix.trim_start().to_ascii_lowercase();
    low.starts_with("<!doctype html") || low.starts_with("<html")
}

/// Parse Google Drive's virus-scan / large-file confirmation HTML interstitial and return the
/// direct confirmation download URL, if present.
pub fn parse_gdrive_confirm_url(html: &str, current_url: &str) -> Option<String> {
    // 1. Modern Drive confirmation form: <form id="download-form" action="https://drive.usercontent.google.com/download" ...>
    if let Some(action_pos) = html.find("action=\"") {
        let rest = &html[action_pos + 8..];
        if let Some(end_q) = rest.find('"') {
            let action = rest[..end_q].replace("&amp;", "&");
            if action.contains("drive.usercontent.google.com") || action.contains("drive.google.com") {
                if let Ok(mut target) = url::Url::parse(&action) {
                    let mut pairs: Vec<(String, String)> = Vec::new();
                    let mut cursor = html;
                    while let Some(idx) = cursor.find("<input") {
                        cursor = &cursor[idx + 6..];
                        let Some(gt) = cursor.find('>') else {
                            break;
                        };
                        let tag = &cursor[..gt];
                        if let (Some(name), Some(val)) = (
                            extract_html_attr(tag, "name"),
                            extract_html_attr(tag, "value"),
                        ) {
                            if matches!(name.as_str(), "id" | "export" | "confirm" | "uuid" | "at") {
                                pairs.push((name, val));
                            }
                        }
                        cursor = &cursor[gt + 1..];
                    }
                    if !pairs.is_empty() {
                        {
                            let mut qp = target.query_pairs_mut();
                            for (k, v) in pairs {
                                qp.append_pair(&k, &v);
                            }
                        }
                        return Some(target.to_string());
                    }
                }
            }
        }
    }
    // 2. Legacy Drive confirm token link: confirm=<token>
    if let Some(pos) = html.find("confirm=") {
        let rest = &html[pos + 8..];
        let token: String = rest
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_'))
            .collect();
        if !token.is_empty() {
            if let Ok(mut parsed) = url::Url::parse(current_url) {
                parsed.query_pairs_mut().append_pair("confirm", &token);
                return Some(parsed.to_string());
            }
        }
    }
    None
}

fn extract_html_attr(tag: &str, attr: &str) -> Option<String> {
    let needle = format!("{attr}=\"");
    let pos = tag.find(&needle)?;
    let rest = &tag[pos + needle.len()..];
    let end = rest.find('"')?;
    Some(rest[..end].replace("&amp;", "&"))
}

fn filename_from_url_fallback(raw_url: &str, content_type: &str) -> String {
    if let Ok(parsed) = url::Url::parse(raw_url) {
        if let Some(seg) = parsed.path_segments().and_then(|s| s.last()) {
            let low = seg.to_ascii_lowercase();
            if !matches!(low.as_str(), "" | "view" | "edit" | "preview" | "uc" | "open" | "download") {
                if let Some(safe) = sanitize_locator_filename(seg) {
                    return safe;
                }
            }
        }
    }
    let ct = content_type.to_ascii_lowercase();
    if ct.contains("python") {
        "locator.py".to_string()
    } else if ct.contains("json") {
        "locator.json".to_string()
    } else if ct.contains("javascript") {
        "locator.js".to_string()
    } else {
        "locator.txt".to_string()
    }
}

fn expects_non_html_artifact(raw_url: &str, resolved_filename: &str, is_gdrive: bool, require_code: bool) -> bool {
    let low_fn = resolved_filename.to_ascii_lowercase();
    if low_fn.ends_with(".html") || low_fn.ends_with(".htm") {
        return false;
    }
    if require_code || is_gdrive {
        return true;
    }
    let path = raw_url.split('?').next().unwrap_or("").to_ascii_lowercase();
    [".py", ".js", ".ts", ".mjs", ".sh", ".bash", ".json", ".yaml", ".yml", ".toml", ".rs", ".go", ".sql"]
        .iter()
        .any(|ext| path.ends_with(ext) || low_fn.ends_with(ext))
}

/// Fetch a `- locator:` HTTP(S) artifact with Google Drive `/view` rewriting, SSRF-checked
/// redirects (up to 5 hops), Drive virus-scan interstitial resolution, real `Content-Disposition`
/// filename extraction, and fail-closed HTML detection for code/script/Drive artifacts.
pub async fn guarded_fetch_locator(
    client: &reqwest::Client,
    raw_url: &str,
    resolve: bool,
    require_code: bool,
) -> Result<LocatorFetch, HalError> {
    let (mut current_url, is_gdrive) = rewrite_google_drive_url(raw_url);
    let mut confirmed_once = false;

    for _hop in 0..=5u8 {
        let host = outbound_host(&current_url, resolve).await?;
        let _permit = enter(&host).await?;
        let response = client
            .get(&current_url)
            .timeout(REQUEST_TIMEOUT)
            .send()
            .await
            .map_err(|e| HalError::Transport(format!("GET {current_url}: {e}")))?;
        let status = response.status().as_u16();
        if matches!(status, 301 | 302 | 303 | 307 | 308) {
            let loc = response
                .headers()
                .get(reqwest::header::LOCATION)
                .and_then(|v| v.to_str().ok())
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| {
                    HalError::Transport(format!("GET {current_url} answered {status} without Location"))
                })?;
            let base = url::Url::parse(&current_url)
                .map_err(|e| HalError::Transport(format!("invalid locator url {current_url}: {e}")))?;
            let next = base
                .join(loc)
                .map_err(|e| HalError::Transport(format!("invalid redirect Location {loc}: {e}")))?;
            current_url = next.to_string();
            continue;
        }
        if !response.status().is_success() {
            return Err(HalError::Transport(format!(
                "GET {current_url} answered {status}"
            )));
        }
        let cd_filename = response
            .headers()
            .get(reqwest::header::CONTENT_DISPOSITION)
            .and_then(|v| v.to_str().ok())
            .and_then(extract_content_disposition_filename);
        let content_type = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        let bytes = response
            .bytes()
            .await
            .map_err(|e| HalError::Transport(format!("GET {current_url} body: {e}")))?
            .to_vec();

        if is_gdrive && !confirmed_once && is_html_payload(&bytes) {
            let html = String::from_utf8_lossy(&bytes);
            if let Some(confirm_url) = parse_gdrive_confirm_url(&html, &current_url) {
                confirmed_once = true;
                current_url = confirm_url;
                continue;
            }
        }

        let filename = cd_filename
            .unwrap_or_else(|| filename_from_url_fallback(&current_url, &content_type));

        if expects_non_html_artifact(raw_url, &filename, is_gdrive, require_code)
            && is_html_payload(&bytes)
        {
            return Err(HalError::Protocol(format!(
                "LOCATOR_HTML_PAYLOAD: locator `{raw_url}` resolved to HTML (`{filename}`) instead of raw source/data \
                 (check file sharing permissions or use a direct download link)"
            )));
        }

        return Ok(LocatorFetch {
            filename,
            bytes,
            content_type,
            final_url: current_url,
        });
    }

    Err(HalError::Transport(format!(
        "GET {raw_url}: exceeded maximum redirect hops (5)"
    )))
}

/// A 3xx from a guarded request is a refusal, not a hop.
fn refuse_redirect(status: u16, url: &str) -> Result<(), HalError> {
    if (300..400).contains(&status) {
        return Err(HalError::Transport(format!(
            "{url} answered {status}: a document-named endpoint must answer directly, not redirect"
        )));
    }
    Ok(())
}

async fn read(response: reqwest::Response, url: &str) -> Result<HttpOutcome, HalError> {
    let status = response.status().as_u16();
    refuse_redirect(status, url)?;
    let location = response
        .headers()
        .get(reqwest::header::LOCATION)
        .and_then(|value| value.to_str().ok())
        .map(|value| value.to_string());
    let metered_cost_inr = response
        .headers()
        .get("x-htn-metered-cost-inr")
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.trim().parse::<f64>().ok())
        .filter(|value| value.is_finite() && *value >= 0.0);
    let retry_after_secs = response
        .headers()
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.trim().parse::<u64>().ok())
        .map(|secs| secs.clamp(1, 15));
    let text = response
        .text()
        .await
        .map_err(|e| HalError::Transport(format!("{url} body: {e}")))?;
    let body = if text.trim().is_empty() {
        Value::Null
    } else {
        serde_json::from_str(&text).unwrap_or(Value::String(text))
    };
    Ok(HttpOutcome {
        status,
        location,
        metered_cost_inr,
        retry_after_secs,
        body,
    })
}

/// The id a `202` names, under any of the spellings we have seen in the wild.
pub fn task_handle(body: &Value) -> Option<String> {
    for key in ["task_id", "taskId", "call_id", "callId", "id", "job_id"] {
        match body.get(key) {
            Some(Value::String(text)) if !text.is_empty() => return Some(text.clone()),
            Some(Value::Number(number)) => return Some(number.to_string()),
            _ => {}
        }
    }
    None
}

/// Where to poll: the `Location` header first, then a `poll_url` in the body.
pub fn poll_url(location: Option<String>, body: &Value) -> Option<String> {
    location.or_else(|| {
        body.get("poll_url")
            .or_else(|| body.get("pollUrl"))
            .and_then(Value::as_str)
            .map(|value| value.to_string())
    })
}

/// The host's charge for a remote step: what the gateway metered, clamped to the bid.
pub fn metered_or_bid(metered: Option<f64>, max_cost_inr: f64) -> f64 {
    match metered {
        Some(value) => value.min(max_cost_inr).max(0.0),
        None => max_cost_inr.max(0.0),
    }
}
