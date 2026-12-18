//! Local `stdio` MCP: `mcp+stdio://server_id#tool_name`.
//!
//! A local tool — a Python script, a Node CLI, `sqlite3` — is reached by spawning a child process
//! and writing one JSON-RPC `tools/call` line to its stdin. The reply is the first line it writes
//! to stdout.
//!
//! ## Why an allowlist and not a command line
//!
//! The URL names a **server id**, never a command. The id is resolved against a table the host
//! was configured with. A workflow file that could name an executable would be a remote code
//! execution primitive with extra steps; a workflow file that can only name `invoice-db` can only
//! reach the tool the operator already decided to expose.
//!
//! ## Honest scope
//!
//! This is the single-shot shape of the protocol: one request, one response line. It does not run
//! the `initialize` handshake, does not multiplex notifications, and kills the child afterwards.
//! That is enough for a local tool and is not a general MCP client.

use std::time::Duration;

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

use crate::HalError;

#[derive(Clone, Debug, PartialEq)]
pub struct StdioServer {
    pub command: String,
    pub args: Vec<String>,
}

impl StdioServer {
    pub fn new(command: impl Into<String>, args: &[&str]) -> Self {
        Self {
            command: command.into(),
            args: args.iter().map(|a| a.to_string()).collect(),
        }
    }
}

/// `mcp+stdio://server#tool`, or a bare `server#tool` when the document declared `[stdio]`.
pub fn parse(url: &str) -> Result<(String, String), HalError> {
    let url = htn_core::urn::legacy(url);
    let url = url.as_ref();
    let rest = url
        .strip_prefix("mcp+stdio://")
        .unwrap_or(url);
    let (server, tool) = rest
        .rsplit_once('#')
        .ok_or_else(|| HalError::Url(format!("an mcp+stdio URL needs a #tool: `{url}`")))?;
    if server.is_empty() || tool.is_empty() {
        return Err(HalError::Url(format!(
            "an mcp+stdio URL needs a server and a #tool: `{url}`"
        )));
    }
    Ok((server.to_string(), tool.to_string()))
}

pub async fn call(
    server: &StdioServer,
    tool: &str,
    arguments: &Value,
    timeout: Duration,
) -> Result<Value, HalError> {
    let mut child = tokio::process::Command::new(&server.command)
        .args(&server.args)
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .spawn()
        .map_err(|e| HalError::Transport(format!("spawning `{}`: {e}", server.command)))?;

    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| HalError::Transport("the child has no stdin".to_string()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| HalError::Transport("the child has no stdout".to_string()))?;
    let mut lines = BufReader::new(stdout).lines();

    let request = json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": { "name": tool, "arguments": arguments },
    });
    let mut line = serde_json::to_string(&request)
        .map_err(|e| HalError::Protocol(format!("encoding the request: {e}")))?;
    line.push('\n');
    stdin
        .write_all(line.as_bytes())
        .await
        .map_err(|e| HalError::Transport(format!("writing to `{}`: {e}", server.command)))?;
    stdin
        .flush()
        .await
        .map_err(|e| HalError::Transport(format!("flushing to `{}`: {e}", server.command)))?;

    let reply = tokio::time::timeout(timeout, lines.next_line())
        .await
        .map_err(|_| {
            HalError::Timeout(format!(
                "`{}` did not answer {tool} within {} ms",
                server.command,
                timeout.as_millis()
            ))
        })?
        .map_err(|e| HalError::Transport(format!("reading from `{}`: {e}", server.command)))?
        .ok_or_else(|| {
            HalError::Protocol(format!("`{}` closed stdout without answering", server.command))
        })?;

    let _ = child.kill().await;

    let body: Value = serde_json::from_str(&reply)
        .map_err(|e| HalError::Protocol(format!("`{}` answered with non-JSON: {e}", server.command)))?;
    if let Some(error) = body.get("error") {
        if !error.is_null() {
            return Err(HalError::Protocol(format!("stdio tool error: {error}")));
        }
    }
    let result = body.get("result").cloned().unwrap_or(Value::Null);
    if result.get("isError").and_then(Value::as_bool) == Some(true) {
        let msg = result
            .get("content")
            .and_then(Value::as_array)
            .and_then(|arr| arr.first())
            .and_then(|block| block.get("text"))
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or_else(|| result.to_string());
        return Err(HalError::Protocol(format!("stdio MCP tool error (isError=true): {msg}")));
    }
    Ok(result)
}
