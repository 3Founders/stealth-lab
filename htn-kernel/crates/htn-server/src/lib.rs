//! Cloud Canvas: run workflows, serve live `workspace.html`, and settle escrow.
//!
//! The server is a thin actor around the kernel. Each run is a task that owns its `Engine` and its
//! `BlackboardDoc`; HTTP handlers never touch that state directly, they send a command and wait for
//! the reply. That is what makes an inline founder edit and a running step safe to interleave: the
//! runner is the only writer, so the document cannot be edited while a step is completing it.
//!
//! ## What a run is
//!
//! `POST /api/runs` parses and validates the workflow, creates the initial document, stores it, and
//! spawns the runner. From then on the document *is* the run: every transition is persisted as a
//! new `workspace.html`, and a restart reloads the last one and continues with
//! [`htn_core::Engine::restore`].

#![forbid(unsafe_code)]

pub mod clearinghouse;
pub mod db;
pub mod routes;
pub mod runner;
pub mod settlement;

use std::collections::{HashMap, HashSet};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use htn_runtime_native::NativeHal;
use serde::Serialize;
use serde_json::Value;
use tokio::sync::broadcast;
use tokio::task::JoinHandle;

use db::Db;

/// One thing that happened to a run. Carried over SSE and stored nowhere: the document is the
/// record, the event is the notification.
#[derive(Clone, Debug, Serialize)]
pub struct RunEvent {
    pub kind: String,
    pub run_id: String,
    pub revision: u32,
    pub status: String,
    pub detail: Value,
}

pub struct AppState {
    pub db: Db,
    pub hal: Arc<NativeHal>,
    pub events: broadcast::Sender<RunEvent>,
    pub runners: Mutex<HashMap<String, runner::RunnerHandle>>,
    /// `run_id -> coord -> the token issued when that step was suspended`.
    pub issued: Mutex<HashMap<String, HashMap<String, String>>>,
    pub hybrid_runs: Mutex<HashSet<String>>,
    /// Discovery, the canary cascade and `TaskRank`.
    pub clearinghouse: Arc<clearinghouse::Clearinghouse>,
    pub callback_secret: Vec<u8>,
    /// How long a `htn://human` step stays open before its fallback may run.
    pub human_ttl_ms: u64,
}

impl AppState {
    pub fn now(&self) -> u64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }

    pub fn broadcast(&self, event: RunEvent) {
        let _ = self.events.send(event);
    }

    pub fn remember_callback(&self, run_id: &str, coord: &str, token: &str) {
        self.issued
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .entry(run_id.to_string())
            .or_default()
            .insert(coord.to_string(), token.to_string());
    }

    pub fn issued_callback(&self, run_id: &str, coord: &str) -> Option<String> {
        self.issued
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(run_id)
            .and_then(|map| map.get(coord))
            .cloned()
    }

    pub fn forget_callback(&self, run_id: &str, coord: &str) {
        if let Some(map) = self
            .issued
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get_mut(run_id)
        {
            map.remove(coord);
        }
    }

    pub fn is_hybrid(&self, run_id: &str) -> bool {
        self.hybrid_runs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .contains(run_id)
    }

    pub fn sender(&self, run_id: &str) -> Option<tokio::sync::mpsc::Sender<runner::RunCommand>> {
        self.runners
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(run_id)
            .map(|handle| handle.tx.clone())
    }
}

pub struct ServerConfig {
    pub database: PathBuf,
    pub callback_secret: Vec<u8>,
    /// How long a `htn://human` step stays open. 72 hours by default; a test sets it to milliseconds.
    pub human_ttl_ms: u64,
}

impl ServerConfig {
    pub fn new(database: impl Into<PathBuf>) -> Self {
        Self {
            database: database.into(),
            callback_secret: b"open-polsia-dev-secret".to_vec(),
            human_ttl_ms: 72 * 60 * 60 * 1000,
        }
    }
}

pub struct Server {
    pub state: Arc<AppState>,
    pub addr: SocketAddr,
    join: JoinHandle<()>,
    prober: JoinHandle<()>,
}

impl Server {
    /// Open the database, resume unfinished runs, and start serving on `127.0.0.1:0`.
    pub async fn start(config: ServerConfig) -> Result<Server, Box<dyn std::error::Error + Send + Sync>> {
        let db = Db::open(&config.database).await?;
        let hal = Arc::new(
            NativeHal::new()?.with_callback_secret(config.callback_secret.clone()),
        );
        let (events, _) = broadcast::channel(512);
        let state = Arc::new(AppState {
            db,
            hal,
            events,
            runners: Mutex::new(HashMap::new()),
            issued: Mutex::new(HashMap::new()),
            hybrid_runs: Mutex::new(HashSet::new()),
            clearinghouse: Arc::new(clearinghouse::Clearinghouse::new()),
            callback_secret: config.callback_secret,
            human_ttl_ms: config.human_ttl_ms,
        });

        // A restart is not a special case: every run that was unfinished is resumed from its own
        // document. A step that was `Running` is polled, not re-sent.
        for row in state.db.unfinished().await? {
            if row.hybrid {
                state
                    .hybrid_runs
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .insert(row.run_id.clone());
            }
            runner::start(&state, row);
        }

        let router = routes::router(state.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
        let addr = listener.local_addr()?;
        let join = tokio::spawn(async move {
            let _ = axum::serve(listener, router).await;
        });
        let prober = spawn_liveness_prober(state.clone());

        Ok(Server { state, addr, join, prober })
    }

    pub fn base_url(&self) -> String {
        format!("http://{}", self.addr)
    }

    /// Stop serving, abort every runner, and stop probing. The documents are already persisted.
    pub async fn stop(self) {
        let handles: Vec<_> = self
            .state
            .runners
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .drain()
            .map(|(_, handle)| handle)
            .collect();
        for handle in handles {
            handle.join.abort();
        }
        self.prober.abort();
        self.join.abort();
    }
}

/// Probe every registered endpoint on [`clearinghouse::LIVENESS_INTERVAL`].
///
/// The first tick is a full interval away, not immediate: a server that has just started should
/// not open a dozen outbound connections before it has answered a single request.
pub fn spawn_liveness_prober(state: Arc<AppState>) -> JoinHandle<()> {
    tokio::spawn(async move {
        let mut ticker = tokio::time::interval_at(
            tokio::time::Instant::now() + clearinghouse::LIVENESS_INTERVAL,
            clearinghouse::LIVENESS_INTERVAL,
        );
        loop {
            ticker.tick().await;
            for (procedure_id, url) in state.clearinghouse.probe_targets() {
                let (answered, latency_ms) =
                    clearinghouse::probe(state.hal.client(), &url).await;
                state
                    .clearinghouse
                    .observe_probe(&procedure_id, answered, latency_ms);
            }
        }
    })
}

/// Constant-time comparison for the callback token.
pub(crate) fn tokens_match(left: &str, right: &str) -> bool {
    if left.len() != right.len() {
        return false;
    }
    let mut difference = 0u8;
    for (a, b) in left.as_bytes().iter().zip(right.as_bytes().iter()) {
        difference |= a ^ b;
    }
    difference == 0
}
