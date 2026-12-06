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

use serde_json::Value;

use crate::HalError;

#[derive(Clone, Debug)]
pub struct HttpOutcome {
    pub status: u16,
    pub location: Option<String>,
    pub metered_cost_inr: Option<f64>,
    pub body: Value,
}

pub fn client() -> Result<reqwest::Client, HalError> {
    reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(120))
        .user_agent("open-polsia/0.1")
        .build()
        .map_err(|e| HalError::Transport(format!("building the HTTP client: {e}")))
}

pub async fn post_json(
    client: &reqwest::Client,
    url: &str,
    body: &Value,
    headers: &[(String, String)],
) -> Result<HttpOutcome, HalError> {
    let mut request = client.post(url).json(body);
    for (name, value) in headers {
        request = request.header(name.as_str(), value.as_str());
    }
    let response = request
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("POST {url}: {e}")))?;
    read(response, url).await
}

pub async fn get_json(
    client: &reqwest::Client,
    url: &str,
    headers: &[(String, String)],
) -> Result<HttpOutcome, HalError> {
    let mut request = client.get(url);
    for (name, value) in headers {
        request = request.header(name.as_str(), value.as_str());
    }
    let response = request
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    read(response, url).await
}

pub async fn get_bytes(client: &reqwest::Client, url: &str) -> Result<Vec<u8>, HalError> {
    let response = client
        .get(url)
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

pub async fn get_text(client: &reqwest::Client, url: &str) -> Result<String, HalError> {
    let response = client
        .get(url)
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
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

async fn read(response: reqwest::Response, url: &str) -> Result<HttpOutcome, HalError> {
    let status = response.status().as_u16();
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
