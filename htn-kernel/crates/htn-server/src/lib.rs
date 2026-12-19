//! Cloud Canvas: execution rooms, live `workspace.html`, discovery and settlement.
//!
//! The server is a thin actor around the kernel. A room is created by an HTTP request that only
//! *enqueues* it; a lease-based worker pool executes it in the background. HTTP handlers never
//! touch a running document directly — they read the persisted one, or they wake the pool.
//!
//! ## What a room is
//!
//! `POST /api/rooms` parses and validates the workflow (the information-flow pass runs before
//! anything is queued), creates the initial document, stores it as `QUEUED`, and returns `202` with
//! the room's URL. From then on the document *is* the room: every transition is persisted as a new
//! `workspace.html`, and a restart reloads the last one and continues with
//! [`htn_core::Engine::restore`].
//!
//! ## Two ways to run, one store
//!
//! `POST /api/runs` keeps the original inline actor: it is what a caller that wants a synchronous
//! server uses, and what the earlier milestones' tests exercise. `POST /api/rooms` is the durable
//! path: a queue row, a lease, and a worker. Both write the same `runs` table; `room_id IS NOT
//! NULL` is what marks a row as pool-managed, so the two never claim each other's work.

#![forbid(unsafe_code)]

pub mod blobs;
pub mod clearinghouse;
pub mod db;
pub mod identity;
pub mod knowledge;
pub mod pg_bank;
pub mod pg_rooms;
pub mod problem_bank;
pub mod repo;
pub mod room_worker;
pub mod routes;
pub mod runner;
pub mod settlement;
pub mod telemetry;

use std::collections::{HashMap, HashSet};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use htn_runtime_native::adapters::db::HypertextStore;
use htn_runtime_native::NativeHal;
use serde::Serialize;
use serde_json::Value;
use tokio::sync::{broadcast, Notify};
use tokio::task::JoinHandle;

use db::Db;
use db::RoomStore;
use room_worker::WorkerConfig;

/// One thing that happened to a room. Carried over SSE and stored nowhere: the document is the
/// record, the event is the notification.
#[derive(Clone, Debug, Serialize)]
pub struct RunEvent {
    pub kind: String,
    pub run_id: String,
    pub revision: u32,
    pub status: String,
    pub detail: Value,
}

/// The SSE `id:` of one event. The revision IS the resume token (docs/blinkit/slice02spec.md
/// §3.1): it is monotonic per run because every write bumps it, so "send me what is after 5" needs
/// no second counter and no second table.
pub fn event_id(event: &RunEvent) -> String {
    event.revision.to_string()
}

/// A bounded replay window per run (§3.2): 256 events or 2 MiB, oldest evicted first.
///
/// A reconnect after a closed laptop asks for "what came after revision N"; the ring answers it
/// when N is still here, and the caller falls back to a `snapshot` when it is not. Some replay is
/// what makes a reconnect honest without an unbounded log — replaying an endless history into a
/// React tree is how a reconnect after lunch freezes the tab. A finished run's window is dropped,
/// or the ring is a leak with a nice name.
const RING_MAX_EVENTS: usize = 256;
const RING_MAX_BYTES: usize = 2 * 1024 * 1024;

#[derive(Default)]
pub struct EventRing {
    per_run: HashMap<String, std::collections::VecDeque<RunEvent>>,
    bytes: usize,
}

impl EventRing {
    fn event_bytes(event: &RunEvent) -> usize {
        event.kind.len() + event.detail.to_string().len() + 64
    }

    pub fn record(&mut self, event: RunEvent) {
        let size = Self::event_bytes(&event);
        let run_id = event.run_id.clone();
        let queue = self.per_run.entry(run_id.clone()).or_default();
        queue.push_back(event);
        self.bytes += size;
        while queue.len() > RING_MAX_EVENTS || self.bytes > RING_MAX_BYTES {
            match queue.pop_front() {
                Some(old) => self.bytes = self.bytes.saturating_sub(Self::event_bytes(&old)),
                None => break,
            }
        }
        // A run that has finished is never replayed again: its window would only ever be evicted, and
        // holding it is the leak this bound exists to prevent.
        let terminal = queue
            .back()
            .map(|e| {
                e.kind == "done"
                    || e.kind == "run_completed"
                    || e.kind == "run_failed"
                    // The room worker's own terminal kinds. Without these a verified or failed room kept its
                    // window forever, and once the ring filled, new rooms evicted their own replay buffer.
                    || e.kind == "room_verified"
                    || e.kind == "room_failed"
            })
            .unwrap_or(false);
        if terminal {
            if let Some(dropped) = self.per_run.remove(&run_id) {
                for old in dropped {
                    self.bytes = self.bytes.saturating_sub(Self::event_bytes(&old));
                }
            }
        }
    }

    /// Every recorded event for this run whose revision is greater than `after`, oldest first.
    pub fn replay(&self, run_id: &str, after: u32) -> Vec<RunEvent> {
        self.per_run
            .get(run_id)
            .map(|q| q.iter().filter(|e| e.revision > after).cloned().collect())
            .unwrap_or_default()
    }

    /// Whether this run is still being recorded at all (a terminal run is not).
    pub fn holds(&self, run_id: &str) -> bool {
        self.per_run.contains_key(run_id)
    }
}


pub struct AppState {
    /// The kernel's own SQLite file: the registry, the knowledge base, the problem bank and the
    /// goal contracts. It also holds the rooms when no Postgres is configured.
    pub db: Db,
    /// Where rooms live. `db` in the standalone default, the product's Postgres when
    /// `HTN_ROOMS_URL` is set — the same trait either way, so no caller knows which it has.
    pub rooms: Arc<dyn RoomStore>,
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
    /// The key blobs are sealed with. Never stored in the database.
    pub blob_key: [u8; 32],
    /// Wakes an idle worker the moment a room is queued or a person answers.
    pub wake: Arc<Notify>,
    /// The embedder a deployment configured: HTTP when `HTN_EMBEDDING_URL` is set, deterministic
    /// otherwise. Shared because the HTTP client inside it is worth keeping.
    pub knowledge: Arc<dyn crate::knowledge::EmbeddingProvider>,
    /// The shared secret a gateway presents. See [`ServerConfig::internal_token`].
    pub internal_token: Option<String>,
    /// The key the gateway signs `X-HTN-Subject-Token` with. When set, the kernel reads the subject
    /// from a VERIFIED token and ignores the bare header: a signature says who minted the claim, and
    /// the short `exp` bounds how long a leaked one lasts. See [`identity`].
    pub subject_signing_key: Option<String>,
    /// Where `bb://` bytes come from when the product owns them. See [`ServerConfig::blob_gateway`].
    pub blob_gateway: Option<String>,
    /// Trust `X-HTN-Subject` when NO `HTN_INTERNAL_TOKEN` is configured. Off unless `HTN_TRUST_SUBJECT_HEADER=1`: a
    /// kernel with neither a token nor this flag refuses every room request rather than treating an anonymous caller
    /// as the owner (docs/blinkit/slice01spec.md §7).
    pub trust_subject_header: bool,
    /// The bounded replay window each run's events go into (§3.2 of the room slice), so a client that
    /// reconnects with `Last-Event-ID: N` gets what happened after N rather than silence.
    pub ring: Mutex<EventRing>,
    /// Set on `SIGTERM`/`SIGINT`. The pool stops claiming new rooms; the room in flight is allowed
    /// to reach its next park before the process exits.
    pub draining: AtomicBool,
    /// A `[procedure]` step becomes a child room (`HTN_ENABLE_CHILD_ROOMS`, on by default).
    pub child_rooms: bool,
    /// The product's `problem_bank`/`procedure_rollouts` (`db/258`) when Postgres is configured.
    /// `None` keeps both in this server's SQLite file, which is what a standalone kernel does.
    pub bank: Option<Arc<crate::pg_bank::PgBank>>,
    /// Each room's W3C trace context, so the worker can log and propagate it.
    pub traces: crate::telemetry::TraceTable,
    /// The OTLP exporter. `None` when `OTEL_EXPORTER_OTLP_ENDPOINT` is unset.
    pub telemetry: Option<crate::telemetry::Telemetry>,
    /// Slice 31 #5: Bounded, content-addressed Step Action Cache (`- cache: <ttl> | immutable`).
    pub action_cache: Arc<htn_core::StepActionCache>,
}

impl AppState {
    pub fn now(&self) -> u64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }

    pub fn broadcast(&self, event: RunEvent) {
        // Recorded before it is sent: a subscriber that connects a millisecond later still sees it in the replay.
        if let Ok(mut ring) = self.ring.lock() {
            ring.record(event.clone());
        }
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

    /// Seal bytes into the blob store and return the `bb://sha256/<hex>` name.
    ///
    /// The digest is over the plaintext, so the name is stable across two identical uploads even
    /// though the ciphertext differs (a fresh nonce each time).
    pub async fn store_blob(
        &self,
        room_id: &str,
        bytes: &[u8],
        content_type: &str,
    ) -> Result<String, String> {
        self.store_blob_under(room_id, bytes, content_type).await
    }

    /// Seal bytes that belong to a tenant rather than a room, e.g. a knowledge source or a problem
    /// fixture.
    ///
    /// The row is keyed `knowledge:<tenant>`, never the bare `knowledge`: a shared key with no owner
    /// is readable by every tenant that knows a digest, which is a cross-tenant read with nothing to
    /// authorize against.
    pub async fn store_knowledge_blob(
        &self,
        tenant: &str,
        bytes: &[u8],
        content_type: &str,
    ) -> Result<String, String> {
        self.store_blob_under(&format!("knowledge:{tenant}"), bytes, content_type)
            .await
    }

    async fn store_blob_under(
        &self,
        room_key: &str,
        bytes: &[u8],
        content_type: &str,
    ) -> Result<String, String> {
        let digest = blobs::digest_of(bytes);
        let ciphertext = blobs::encrypt(&self.blob_key, bytes)?;
        self.rooms
            .put_blob(
                &digest,
                room_key,
                &ciphertext,
                content_type,
                self.now() as i64,
            )
            .await
            .map_err(|e| format!("storing the blob: {e}"))?;
        Ok(format!("bb:sha256/{digest}"))
    }

    /// Read a blob back, authorised by tenant. `None` when it does not exist *or* the caller may
    /// not read it — the same answer for both, so a URI is not an enumeration oracle.
    pub async fn read_blob(
        &self,
        tenant: &str,
        uri: &str,
    ) -> Result<Option<(Vec<u8>, String)>, String> {
        let Some(digest) = blobs::digest_from_uri(uri) else {
            return Err(format!("`{uri}` is not a bb:sha256/<hex> URI"));
        };
        let Some((ciphertext, content_type)) = self
            .rooms
            .get_blob_for_tenant(digest, tenant)
            .await
            .map_err(|e| format!("reading the blob: {e}"))?
        else {
            return Ok(None);
        };
        let plaintext = blobs::decrypt(&self.blob_key, &ciphertext)?;
        Ok(Some((plaintext, content_type)))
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

    /// Wake one room now: a person answered, edited a field, or a device posted a result.
    pub async fn wake_room(&self, run_id: &str) -> Result<(), sqlx::Error> {
        self.rooms.wake(run_id, self.now() as i64).await?;
        self.wake.notify_waiters();
        Ok(())
    }
}

pub struct ServerConfig {
    pub database: PathBuf,
    pub callback_secret: Vec<u8>,
    /// How long a `htn://human` step stays open. 72 hours by default; a test sets it to milliseconds.
    pub human_ttl_ms: u64,
    /// The product's Postgres, for `db://` steps. `None` means this host has no `db://` store.
    pub database_url: Option<String>,
    /// The product's Postgres again, this time for rooms. `None` means rooms stay in the SQLite
    /// file above, which is what a standalone kernel does.
    pub rooms_url: Option<String>,
    /// A store injected by a test. Ignored when `database_url` is set.
    pub store: Option<Arc<dyn HypertextStore>>,
    /// The blob key. Derived from the callback secret when unset.
    pub blob_key: Option<[u8; 32]>,
    /// The pool's shape.
    pub workers: WorkerConfig,
    /// Where to listen. `None` binds a random loopback port, which is what a test wants; a host
    /// that has to accept connections from outside its own process sets this.
    pub bind: Option<std::net::SocketAddr>,
    /// The service a `python` step's script is sent to, and the token it requires. `None` means a
    /// `python` step refuses: the kernel does not execute scripts in its own process.
    pub script_runner: Option<String>,
    pub script_runner_token: Option<String>,
    /// The one model endpoint a bearer token may be sent to, and the token. `None` means every
    /// `model` step runs unauthenticated, which is right for a public endpoint.
    pub model_endpoint: Option<String>,
    pub model_token: Option<String>,
    /// The header the model token rides in (`HTN_MODEL_AUTH_HEADER`). Default `Authorization`
    /// (`Bearer`); a gateway that authenticates services with its own header names it here.
    pub model_auth_header: Option<String>,
    /// The shared secret a gateway must present before this server believes the subject a request
    /// names. `None` = no token configured, and the server trusts `X-HTN-Subject` as it always has
    /// (a private network, a single process, a test). Set in any deployment where the kernel is
    /// reachable by anything other than its own gateway.
    pub internal_token: Option<String>,
    /// The key the gateway signs subject tokens with (`HTN_SUBJECT_SIGNING_KEY`). `None` keeps the
    /// older posture: the token proves the caller, the header names the subject.
    pub subject_signing_key: Option<String>,
    /// The product's blob endpoint. When set, `bb://sha256/<hex>` is fetched from
    /// `{base}/internal/blobs/{room}/{digest}` instead of the sealed `way_run_blobs` table, so the
    /// bytes live once, in object storage, and authorization is the product's `room_blobs`.
    pub blob_gateway: Option<String>,
    /// The product's tool bridge (S04 §3.6). When set, a `tool://<registration>/<tool>` step is run by
    /// `POST {base}/v1/internal/tools/{registration}/call`, which holds the credential and the manifest
    /// pins. `None` means a tool step refuses: the kernel never dials a user-supplied host itself.
    /// `HTN_TOOL_GATEWAY` is the deployment's way of setting it.
    pub tool_gateway: Option<String>,
    /// Trust `X-HTN-Subject` with no `HTN_INTERNAL_TOKEN` configured. Off by default: see
    /// [`AppState::trust_subject_header`].
    pub trust_subject_header: bool,
    /// Refuse a document-named endpoint whose name resolves to a private address, and refuse a
    /// redirect from one (`HTN_SSRF_GUARD`). Off in `ServerConfig::new`, because the test mocks and
    /// the desktop companion talk to loopback on purpose; `main.rs` turns it **on** for the binary.
    pub ssrf_guard: bool,
    /// Run a `[procedure]` step as a child *room* rather than inline (`HTN_ENABLE_CHILD_ROOMS`).
    ///
    /// On by default. Off is the kill switch: the step still runs, but inside the parent's worker as
    /// it did before child rooms existed, so turning it off cannot strand a run.
    pub child_rooms: bool,
}

impl ServerConfig {
    pub fn new(database: impl Into<PathBuf>) -> Self {
        Self {
            database: database.into(),
            callback_secret: format!("{}{}", uuid::Uuid::new_v4().simple(), uuid::Uuid::new_v4().simple()).into_bytes(),
            human_ttl_ms: 72 * 60 * 60 * 1000,
            database_url: None,
            rooms_url: None,
            store: None,
            blob_key: None,
            workers: WorkerConfig::default(),
            bind: None,
            script_runner: None,
            script_runner_token: None,
            model_endpoint: None,
            model_token: None,
            model_auth_header: std::env::var("HTN_MODEL_AUTH_HEADER").ok(),
            internal_token: std::env::var("HTN_INTERNAL_TOKEN").ok(),
            subject_signing_key: std::env::var("HTN_SUBJECT_SIGNING_KEY").ok(),
            blob_gateway: std::env::var("HTN_BLOB_GATEWAY").ok(),
            tool_gateway: std::env::var("HTN_TOOL_GATEWAY").ok(),
            trust_subject_header: matches!(
                std::env::var("HTN_TRUST_SUBJECT_HEADER").as_deref(),
                Ok("1") | Ok("true") | Ok("yes")
            ),
            ssrf_guard: false,
            child_rooms: !matches!(
                std::env::var("HTN_ENABLE_CHILD_ROOMS").as_deref(),
                Ok("0") | Ok("false") | Ok("no")
            ),
        }
    }
}

pub struct Server {
    pub state: Arc<AppState>,
    pub addr: SocketAddr,
    join: JoinHandle<()>,
    prober: JoinHandle<()>,
    workers: Vec<JoinHandle<()>>,
}

impl Server {
    /// Open the database, resume unfinished inline runs, start the room pool, and serve.
    pub async fn start(config: ServerConfig) -> Result<Server, Box<dyn std::error::Error + Send + Sync>> {
        let db = Db::open(&config.database).await?;
        // Read before the fields below are moved into the state.
        let bind = config.bind;

        let blob_key = config
            .blob_key
            .unwrap_or_else(|| blobs::key_from_secret(&config.callback_secret));

        // Rooms go to the product's Postgres when one is configured, and to the SQLite file above
        // otherwise. The choice is made once, here, and nothing downstream can tell the difference.
        let rooms: Arc<dyn RoomStore> = match &config.rooms_url {
            Some(url) => Arc::new(
                crate::pg_rooms::PgRooms::connect(url)
                    .await?
                    .with_workspace_key(blob_key),
            ),
            None => Arc::new(db.clone()),
        };

        // The store is what a `db://` step resolves against: the product's own tables when a URL
        // is configured, a test's fixture when one is injected, and nothing otherwise.
        let store: Option<Arc<dyn HypertextStore>> = match (&config.database_url, &config.store) {
            (Some(url), _) => Some(Arc::new(repo::PgStore::connect(url).await?)),
            (None, Some(store)) => Some(Arc::clone(store)),
            (None, None) => None,
        };

        let (events, _) = broadcast::channel(512);
        let stream_events_tx = events.clone();

        let mut hal = NativeHal::new()?
            .with_callback_secret(config.callback_secret.clone())
            .with_blob_reader(Arc::new(RoomBlobReader {
                rooms: Arc::clone(&rooms),
                blob_key,
            }))
            .with_stream_sink(Arc::new(move |run_id, kind, detail| {
                let _ = stream_events_tx.send(RunEvent {
                    kind: kind.to_string(),
                    run_id: run_id.to_string(),
                    revision: 0,
                    status: "RUNNING".to_string(),
                    detail,
                });
            }))
            // A document may name any URL, so a name that resolves inside the network is refused
            // before a socket is opened. A deployment that runs against a private endpoint (a local
            // model gateway, a mock in a test) turns this off with `HTN_SSRF_GUARD=0`.
            .with_ssrf_guard(config.ssrf_guard);
        if let Some(runner) = config.script_runner.clone() {
            hal = hal.with_script_runner(runner, config.script_runner_token.clone());
        }
        if let Some(endpoint) = config.model_endpoint.clone() {
            hal = hal.with_model_endpoint(endpoint, config.model_token.clone());
        if let Some(header) = config.model_auth_header.clone() {
            hal = hal.with_model_auth_header(header);
        }
        }
        // A `tool://` step is executed by the product's bridge, which holds the credential and the pins (S04 §3.6).
        if let Some(base) = config
            .tool_gateway
            .clone()
            .filter(|b| !b.trim().is_empty())
        {
            hal = hal.with_tool_gateway(base, config.internal_token.clone());
        }
        if let Some(store) = store {
            hal = hal.with_store(store);
        }
        let hal = Arc::new(hal);

        // `problem_bank` and `procedure_rollouts` live in the product's Postgres when there is one
        // (`db/258`), so a container redeploy does not drop the fixtures and canary weights.
        let bank = match config.database_url.as_deref() {
            Some(url) if !url.trim().is_empty() => match crate::pg_bank::PgBank::connect(url).await {
                Ok(bank) => Some(Arc::new(bank)),
                Err(error) => {
                    eprintln!(
                        "problem bank: Postgres at HTN_DATABASE_URL is not reachable ({error}); \
                         keeping the bank in this server's SQLite file"
                    );
                    None
                }
            },
            _ => None,
        };

        let state = Arc::new(AppState {
            db,
            rooms,
            hal,
            events,
            runners: Mutex::new(HashMap::new()),
            issued: Mutex::new(HashMap::new()),
            hybrid_runs: Mutex::new(HashSet::new()),
            clearinghouse: Arc::new(clearinghouse::Clearinghouse::new()),
            callback_secret: config.callback_secret,
            human_ttl_ms: config.human_ttl_ms,
            blob_key,
            wake: Arc::new(Notify::new()),
            knowledge: Arc::from(crate::knowledge::provider_from_env()),
            internal_token: config.internal_token,
            subject_signing_key: config.subject_signing_key,
            blob_gateway: config.blob_gateway,
            trust_subject_header: config.trust_subject_header,
            ring: Mutex::new(EventRing::default()),
            draining: AtomicBool::new(false),
            child_rooms: config.child_rooms,
            bank,
            traces: crate::telemetry::TraceTable::default(),
            telemetry: crate::telemetry::Telemetry::from_env(),
            action_cache: Arc::new(htn_core::StepActionCache::default()),
        });

        // An inline run (created by `POST /api/runs`) has no `room_id`; those are the rows the
        // actor loop owns. Rooms are claimed by the pool from their lease, so they are not started
        // here — a restart simply lets a worker pick them up.
        for row in state.rooms.unfinished().await? {
            if row.room_id.is_some() {
                continue;
            }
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
        // A test leaves `bind` unset and gets a random loopback port, so two tests never collide.
        // A host sets it, because a container has to accept connections from outside its process.
        let listener = match bind {
            Some(addr) => tokio::net::TcpListener::bind(addr).await?,
            None => tokio::net::TcpListener::bind("127.0.0.1:0").await?,
        };
        let addr = listener.local_addr()?;
        let join = tokio::spawn(async move {
            let _ = axum::serve(listener, router).await;
        });
        let prober = spawn_liveness_prober(state.clone());
        let workers = room_worker::spawn_pool(state.clone(), config.workers);

        Ok(Server {
            state,
            addr,
            join,
            prober,
            workers,
        })
    }

    pub fn base_url(&self) -> String {
        format!("http://{}", self.addr)
    }

    /// Stop serving, abort every runner, worker and prober. The documents are already persisted.
    pub async fn stop(self) {
        self.stop_with_grace(Duration::ZERO).await;
    }

    /// Stop, giving each worker up to `grace` to reach its next park.
    ///
    /// A worker checks the drain flag before each claim, so no new room is taken. A room in flight
    /// is not aborted mid-step: `run_room` returns at every park, so waiting a moment is usually
    /// enough, and a room that does not finish in time is aborted — its lease then expires and the
    /// next worker resumes from the last checkpoint, which is the same recovery path a crash takes.
    pub async fn stop_with_grace(mut self, grace: Duration) {
        self.state.draining.store(true, Ordering::SeqCst);
        // Wake idle workers so they see the flag instead of sleeping out the grace window.
        self.state.wake.notify_waiters();
        if !grace.is_zero() {
            let deadline = tokio::time::Instant::now() + grace;
            for worker in &mut self.workers {
                let _ = tokio::time::timeout_at(deadline, &mut *worker).await;
            }
        }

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
        for worker in self.workers {
            worker.abort();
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

/// Bridges the server's room blob store into `NativeHal` so `[model]` steps can resolve
/// `bb:sha256/...` image inputs locally without an extra network hop.
struct RoomBlobReader {
    rooms: Arc<dyn RoomStore>,
    blob_key: [u8; 32],
}

#[async_trait::async_trait]
impl htn_runtime_native::BlobReader for RoomBlobReader {
    async fn read_blob(&self, room_id: &str, digest: &str) -> Result<Option<(Vec<u8>, String)>, String> {
        let Some((sealed, content_type)) = self
            .rooms
            .get_blob(digest, room_id)
            .await
            .map_err(|e| e.to_string())?
        else {
            return Ok(None);
        };
        let bytes = blobs::decrypt(&self.blob_key, &sealed)?;
        Ok(Some((bytes, content_type)))
    }
}

/// Constant-time comparison for a single token.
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

/// Slice 37.7: constant-time verification against a comma-separated `current,previous` token list
/// for zero-downtime secret rotation (matching Python `internal_auth.py`).
pub(crate) fn tokens_match_any(configured: &str, presented: &str) -> bool {
    if presented.is_empty() {
        return false;
    }
    let mut matched = false;
    for candidate in configured.split(',').map(str::trim).filter(|s| !s.is_empty()) {
        if tokens_match(candidate, presented) {
            matched = true;
        }
    }
    matched
}

/// Primary (first) token from a comma-separated `current,previous` secret list for outbound calls.
pub(crate) fn primary_token(configured: &str) -> &str {
    configured
        .split(',')
        .map(str::trim)
        .find(|s| !s.is_empty())
        .unwrap_or(configured)
}
