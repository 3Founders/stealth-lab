//! Entry point: environment, then serve until Ctrl-C.
//!
//! | variable | what it does |
//! |---|---|
//! | `HTN_DATABASE` | this server's own SQLite file (rooms, registry, blobs). Default `htn-server.sqlite`. |
//! | `HTN_DATABASE_URL` | the product's Postgres, for `db://procedures/<id>` and `db://goals/<id>`. Unset = no `db://`. |
//! | `HTN_ROOMS_URL` | the product's Postgres, for execution rooms (`way_runs`). Unset = rooms stay in `HTN_DATABASE`. |
//! | `HTN_CALLBACK_SECRET` | signs `htn://human` callbacks. |
//! | `HTN_BLOB_KEY` | 32 bytes of hex; the key blobs are sealed with. Defaults to a hash of the callback secret. |
//! | `HTN_WORKERS` | how many rooms run at once. `0` runs none — useful when driving `drain_once` by hand. |
//! | `HTN_LEASE_MS` | how long a claim stays valid without a heartbeat. |
//! | `HTN_BIND` | `0.0.0.0:8080`. Falls back to `PORT` on all interfaces, then to a loopback port. |
//! | `HTN_SCRIPT_RUNNER_URL` | where a `python` step's script is run. Unset = a `python` step refuses. |
//! | `HTN_MODEL_ENDPOINT` | the one model URL a bearer token may be sent to. Unset = every `model` step runs unauthenticated. |
//! | `HTN_SSRF_GUARD` | `0` lets a document reach a private address. On by default: a document may name any URL. |
//! | `HTN_SHUTDOWN_GRACE_MS` | how long a `SIGTERM` waits for rooms in flight. Default 10000. |

use std::time::Duration;

use htn_server::{Server, ServerConfig};

/// Where to listen. A host injects `PORT`; `HTN_BIND` overrides it for anything that wants an
/// explicit address. Neither set means the loopback default, which is what a test wants.
fn bind_address() -> Option<std::net::SocketAddr> {
    if let Ok(text) = std::env::var("HTN_BIND") {
        match text.trim().parse() {
            Ok(addr) => return Some(addr),
            Err(_) => eprintln!(
                "HTN_BIND: `{text}` is not an address like 0.0.0.0:8080; falling back to PORT"
            ),
        }
    }
    let port = std::env::var("PORT").ok()?;
    match port.trim().parse::<u16>() {
        Ok(port) => Some(std::net::SocketAddr::from(([0, 0, 0, 0], port))),
        Err(_) => {
            eprintln!("PORT: `{port}` is not a port number; using the loopback default");
            None
        }
    }
}

#[tokio::main]
async fn main() {
    let database = std::env::var("HTN_DATABASE").unwrap_or_else(|_| "htn-server.sqlite".to_string());
    let secret = std::env::var("HTN_CALLBACK_SECRET")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            std::env::var("HTN_INTERNAL_TOKEN")
                .ok()
                .filter(|s| !s.trim().is_empty())
        })
        .or_else(|| {
            std::env::var("HTN_BLOB_KEY")
                .ok()
                .filter(|s| !s.trim().is_empty())
        })
        .unwrap_or_else(|| {
            let env_name = std::env::var("AUTH_ENVIRONMENT")
                .or_else(|_| std::env::var("STEALTHLAB_ENV"))
                .or_else(|_| std::env::var("RAILWAY_ENVIRONMENT"))
                .unwrap_or_default()
                .to_lowercase();
            let is_railway = std::env::var("RAILWAY_ENVIRONMENT")
                .map(|v| !v.trim().is_empty())
                .unwrap_or(false);
            let is_explicit_dev = !is_railway
                && matches!(env_name.as_str(), "dev" | "development" | "local" | "test");
            if !is_explicit_dev && (is_railway || matches!(env_name.as_str(), "production" | "prod" | "staging")) {
                eprintln!("FATAL: HTN_CALLBACK_SECRET (or HTN_INTERNAL_TOKEN/HTN_BLOB_KEY) must be set in {env_name}");
                std::process::exit(1);
            }
            // Local dev only: ephemeral per-process random secret (never a hardcoded constant).
            format!("{}{}", uuid::Uuid::new_v4().simple(), uuid::Uuid::new_v4().simple())
        });

    let mut config = ServerConfig::new(database);
    config.callback_secret = secret.into_bytes();
    config.bind = bind_address();

    if let Ok(url) = std::env::var("HTN_DATABASE_URL") {
        if !url.trim().is_empty() {
            config.database_url = Some(url);
        }
    }
    // Rooms move to the product's Postgres when this is set, and stay in the SQLite file when it is
    // not. Separate from `HTN_DATABASE_URL` because they are separate decisions: `db://` steps need
    // the product's tables, while rooms need a durable row the website can read — and a deployment
    // may want the second without the first.
    if let Ok(url) = std::env::var("HTN_ROOMS_URL") {
        if !url.trim().is_empty() {
            config.rooms_url = Some(url);
        }
    }
    if let Ok(workers) = std::env::var("HTN_WORKERS") {
        match workers.trim().parse::<usize>() {
            Ok(count) => config.workers.workers = count,
            Err(_) => eprintln!("HTN_WORKERS: `{workers}` is not a number; using the default"),
        }
    }
    if let Ok(lease) = std::env::var("HTN_LEASE_MS") {
        match lease.trim().parse::<i64>() {
            Ok(ms) => config.workers.lease_ms = ms,
            Err(_) => eprintln!("HTN_LEASE_MS: `{lease}` is not a number; using the default"),
        }
    }
    if let Ok(key) = std::env::var("HTN_BLOB_KEY") {
        match hex::decode(key.trim()) {
            Ok(bytes) if bytes.len() == 32 => {
                let mut parsed = [0u8; 32];
                parsed.copy_from_slice(&bytes);
                config.blob_key = Some(parsed);
            }
            _ => eprintln!("HTN_BLOB_KEY: expected 64 hex characters; deriving the key instead"),
        }
    }
    if let Ok(url) = std::env::var("HTN_SCRIPT_RUNNER_URL") {
        if !url.trim().is_empty() {
            config.script_runner = Some(url);
            config.script_runner_token = std::env::var("HTN_SCRIPT_RUNNER_TOKEN")
                .ok()
                .filter(|token| !token.trim().is_empty());
        }
    }
    // The one model endpoint a bearer token may be sent to. A `model` step to any other URL runs
    // without a credential, because the URL comes from the document.
    if let Ok(url) = std::env::var("HTN_MODEL_ENDPOINT") {
        if !url.trim().is_empty() {
            config.model_endpoint = Some(url);
            config.model_token = std::env::var("HTN_MODEL_TOKEN")
                .ok()
                .filter(|token| !token.trim().is_empty());
        }
    }

    // A document may name any URL. In the binary the guard is ON unless the deployment says it runs
    // against private endpoints on purpose (`HTN_SSRF_GUARD=0`): a test and the desktop companion
    // opt out, a container does not.
    config.ssrf_guard = !matches!(
        std::env::var("HTN_SSRF_GUARD").as_deref(),
        Ok("0") | Ok("false") | Ok("no")
    );
    let shutdown_grace = std::env::var("HTN_SHUTDOWN_GRACE_MS")
        .ok()
        .and_then(|ms| ms.trim().parse::<u64>().ok())
        .map(Duration::from_millis)
        .unwrap_or(Duration::from_secs(10));

    let has_store = config.database_url.is_some();
    let has_runner = config.script_runner.is_some();
    let has_model = config.model_endpoint.is_some();
    let has_tool_gateway = config
        .tool_gateway
        .as_deref()
        .map(|base| !base.trim().is_empty())
        .unwrap_or(false);
    let rooms_in_postgres = config.rooms_url.is_some();
    let workers = config.workers.workers;
    let database_shown = config.database.display().to_string();

    let server = Server::start(config).await.expect("the server starts");

    println!("htn-server listening on {}", server.base_url());
    println!(
        "  db:// store       {}",
        if has_store {
            "the product's Postgres (HTN_DATABASE_URL)"
        } else {
            "none — a db:// step will refuse"
        }
    );
    println!("  room workers      {workers}");
    println!(
        "  python runner     {}",
        if has_runner {
            "configured (HTN_SCRIPT_RUNNER_URL)"
        } else {
            "none — a python step will refuse"
        }
    );
    println!(
        "  model endpoint    {}",
        if has_model {
            "configured (HTN_MODEL_ENDPOINT) — a bearer token goes there and nowhere else"
        } else {
            "none — a model step runs unauthenticated"
        }
    );
    println!(
        "  rooms             {}",
        if rooms_in_postgres {
            "the product's Postgres (HTN_ROOMS_URL) — durable across a restart"
        } else {
            "this server's SQLite file (set HTN_ROOMS_URL for Postgres)"
        }
    );
    // A `tool://` step is only runnable through the product's bridge. Saying which way this kernel is configured
    // is the difference between "the gateway is wired" and "we think it is": the only other symptom is a refusal
    // at the moment a Way first calls a tool.
    println!(
        "  tool bridge       {}",
        if has_tool_gateway {
            "configured (HTN_TOOL_GATEWAY) — a tool:// step is run by the product's bridge"
        } else {
            "none — a tool:// step will refuse"
        }
    );
    println!("  database          {database_shown}");
    println!("  POST /api/rooms              enqueue an execution room (202)");
    println!("  GET  /rooms/{{room_id}}       the live canvas");
    println!("  GET  /rooms/{{room_id}}/events  server-sent events");
    println!("  POST /api/runs               run inline (no queue)");

    // SIGINT is a person at a terminal; SIGTERM is what Railway (and every container runtime) sends
    // before it kills the process. Waiting only for SIGINT meant a redeploy was a SIGKILL: the pool
    // was still claiming rooms and the in-flight lease was left to expire.
    let shutdown = shutdown_signal();
    tokio::pin!(shutdown);
    shutdown.await;
    println!("draining: no new rooms, waiting up to {shutdown_grace:?} for the rooms in flight");
    server.stop_with_grace(shutdown_grace).await;
}

/// Resolve on the first shutdown signal: `SIGINT` anywhere, and `SIGTERM` on Unix.
async fn shutdown_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = match signal(SignalKind::terminate()) {
            Ok(term) => term,
            Err(error) => {
                eprintln!("SIGTERM handler: {error}; waiting for SIGINT only");
                let _ = tokio::signal::ctrl_c().await;
                return;
            }
        };
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {}
            _ = term.recv() => {}
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
