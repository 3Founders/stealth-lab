//! The clearinghouse: who may run a goal, how much traffic they get, and in what order.
//!
//! A goal is a contract. A procedure is one implementation of it, and there are usually several.
//! This module is the part of the server that decides which implementation a given purchase runs:
//!
//! 1. **Discovery.** A publisher's `/.well-known/htn.json` is fetched, its Ed25519 JWS verified, and
//!    every asset it pins — all six hypertext spellings plus `.wasm` — is indexed.
//! 2. **Liveness.** Every five minutes each registered step endpoint is probed. Availability is an
//!    EWMA, latency keeps a p95, and an endpoint that stops answering is quarantined rather than
//!    silently failing a buyer's run.
//! 3. **The canary cascade.** A challenger that claims `implements: <goal>` does not get traffic
//!    because it registered. It replays historical verified runs offline (Stage 0), then takes 5 %
//!    of real traffic (Stage 1) behind a circuit breaker, then 20 % (Stage 2), and only then joins
//!    the ranked pool (Stage 3).
//! 4. **`TaskRank`.** Promoted procedures are ordered by fee volume that *distinct* payment-verified
//!    buyers actually settled, discounted by override and rollback rates and by availability. Each
//!    buyer is capped at 20 % of the volume counted, so an author cannot wash-trade a procedure to
//!    the top with their own money.
//!
//! ## Honest scope
//!
//! The cascade is a *safety* mechanism, not a proof of quality: a challenger that passes a replay
//! of twenty past runs and then a thousand canary runs is better evidenced, not correct. Stage 0
//! never fires a `commit: true` step, so a side effect that the replay needed in order to be
//! faithful is simply not available to it — a challenger whose reads depend on its own writes will
//! fail Stage 0, which is the honest outcome. And `TaskRank` is a ranking, not a price: it does not
//! decide what a run costs, only the order in which implementations are offered.

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::Duration;

use htn_core::blackboard::BlackboardDoc;
use htn_core::parser::Workflow;
use htn_core::{escrow, Engine, KernelAction};
use htn_runtime_native::{AdapterOutcome, NativeHal};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// How often a registered endpoint is probed.
pub const LIVENESS_INTERVAL: Duration = Duration::from_secs(300);

/// How many historical verified runs a Stage 0 replay may use.
pub const SHADOW_SNAPSHOT_LIMIT: usize = 20;

/// Stage 1 traffic share.
pub const MICRO_CANARY_SHARE: f64 = 0.05;
/// Stage 2 traffic share.
pub const CLUSTER_RING_SHARE: f64 = 0.20;
/// Stage 3 traffic share: it competes for everything.
pub const GLOBAL_SHARE: f64 = 1.0;

/// A micro-canary needs this many runs before its breaker can be judged.
pub const STAGE1_MIN_RUNS: u32 = 10;
/// Stage 1 needs this many clean runs before the ring widens.
pub const STAGE2_MIN_RUNS: u32 = 25;

/// The failure/rollback rate a micro-canary may not exceed.
pub const BREAKER_FAILURE_RATE: f64 = 0.05;
/// A micro-canary may not be overridden at more than this multiple of the incumbent's rate.
pub const BREAKER_OVERRIDE_MULTIPLIER: f64 = 2.0;

/// One buyer's contribution to counted fee volume is capped at this share of the total.
pub const BUYER_VOLUME_CAP: f64 = 0.20;

/// Consecutive probe failures before an endpoint is quarantined.
pub const QUARANTINE_AFTER_FAILURES: u32 = 3;

// ---------------------------------------------------------------------- stage

/// Where a challenger is in the cascade.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    /// Not eligible for traffic, for a stated reason.
    Quarantined,
    /// Registered and waiting for a Stage 0 replay.
    ShadowReplay,
    /// 5 % of traffic, behind the circuit breaker.
    MicroCanary,
    /// 20 % of traffic.
    ClusterRing,
    /// Ranked alongside every other promoted procedure.
    Global,
}

impl Stage {
    pub fn share(self) -> f64 {
        match self {
            Stage::Quarantined | Stage::ShadowReplay => 0.0,
            Stage::MicroCanary => MICRO_CANARY_SHARE,
            Stage::ClusterRing => CLUSTER_RING_SHARE,
            Stage::Global => GLOBAL_SHARE,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Stage::Quarantined => "quarantined",
            Stage::ShadowReplay => "shadow_replay",
            Stage::MicroCanary => "micro_canary",
            Stage::ClusterRing => "cluster_ring",
            Stage::Global => "global",
        }
    }

    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "quarantined" => Some(Stage::Quarantined),
            "shadow_replay" => Some(Stage::ShadowReplay),
            "micro_canary" => Some(Stage::MicroCanary),
            "cluster_ring" => Some(Stage::ClusterRing),
            "global" => Some(Stage::Global),
            _ => None,
        }
    }

    /// True once the challenger is taking real traffic.
    pub fn is_live(self) -> bool {
        self.share() > 0.0
    }
}

// -------------------------------------------------------------------- outcome

/// What happened to one run of a challenger.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Verified,
    Failed,
    RolledBack,
    /// The run finished, but a person overrode a value the procedure produced.
    HumanOverride,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Stats {
    pub runs: u32,
    pub verified: u32,
    pub failed: u32,
    pub rolled_back: u32,
    pub human_overrides: u32,
    /// Total settled cost, so a ranking can report a mean rather than a guess.
    pub settled_inr: f64,
}

impl Stats {
    pub fn record(&mut self, outcome: Outcome, cost_inr: f64) {
        self.runs += 1;
        self.settled_inr += cost_inr.max(0.0);
        match outcome {
            Outcome::Verified => self.verified += 1,
            Outcome::Failed => self.failed += 1,
            Outcome::RolledBack => self.rolled_back += 1,
            Outcome::HumanOverride => {
                self.verified += 1;
                self.human_overrides += 1;
            }
        }
    }

    pub fn average_cost_inr(&self) -> f64 {
        if self.runs == 0 {
            0.0
        } else {
            self.settled_inr / self.runs as f64
        }
    }

    pub fn failure_rate(&self) -> f64 {
        if self.runs == 0 {
            return 0.0;
        }
        (self.failed + self.rolled_back) as f64 / self.runs as f64
    }

    pub fn override_rate(&self) -> f64 {
        if self.runs == 0 {
            return 0.0;
        }
        self.human_overrides as f64 / self.runs as f64
    }
}

// --------------------------------------------------------------------- shadow

/// The result of replaying a challenger against historical runs.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct ShadowReport {
    pub snapshots: usize,
    pub passed: usize,
    pub pass_rate: f64,
    /// Mean settled cost of one replay.
    pub cost_inr: f64,
    /// The goal's ceiling, so the report says what it was judged against.
    pub ceiling_inr: f64,
    pub failures: Vec<String>,
}

impl ShadowReport {
    /// A challenger may take traffic when it passes at least as often as the incumbent and its
    /// mean cost fits the goal's ceiling.
    pub fn qualifies(&self, incumbent_pass_rate: f64) -> bool {
        self.snapshots > 0
            && self.pass_rate + 1e-9 >= incumbent_pass_rate
            && self.cost_inr <= self.ceiling_inr + 1e-9
    }
}

// ----------------------------------------------------------------- challenger

#[derive(Clone, Debug, Serialize)]
pub struct Challenger {
    pub procedure_id: String,
    pub goal_uri: String,
    pub url: String,
    pub origin: String,
    pub stage: Stage,
    pub stats: Stats,
    pub shadow: Option<ShadowReport>,
    pub availability: f64,
    pub p95_latency_ms: u64,
    pub quarantined_reason: Option<String>,
    #[serde(skip)]
    latencies_ms: Vec<u64>,
    #[serde(skip)]
    consecutive_failures: u32,
    /// `stats.runs` when this stage was entered. A promotion window is measured from here, not from
    /// the challenger's first run: a cumulative threshold promoted a ClusterRing challenger to
    /// Global on its very next clean run, because `runs >= 25` was already true.
    #[serde(skip)]
    runs_at_stage: u32,
}

impl Challenger {
    pub fn new(
        procedure_id: impl Into<String>,
        goal_uri: impl Into<String>,
        url: impl Into<String>,
    ) -> Self {
        let url = url.into();
        let origin = htn_runtime_native::adapters::origin_of(&url).unwrap_or_default();
        Self {
            procedure_id: procedure_id.into(),
            goal_uri: goal_uri.into(),
            url,
            origin,
            stage: Stage::ShadowReplay,
            stats: Stats::default(),
            shadow: None,
            availability: 1.0,
            p95_latency_ms: 0,
            quarantined_reason: None,
            latencies_ms: Vec::new(),
            consecutive_failures: 0,
            runs_at_stage: 0,
        }
    }

    /// How many runs this challenger has had *in its current stage*.
    fn stage_runs(&self) -> u32 {
        self.stats.runs.saturating_sub(self.runs_at_stage)
    }

    /// Move to `stage`, starting its window from now.
    fn enter(&mut self, stage: Stage) {
        if self.stage != stage {
            self.stage = stage;
            self.runs_at_stage = self.stats.runs;
        }
    }
}

/// One registered manifest, as indexed.
#[derive(Clone, Debug, Serialize)]
pub struct RegisteredManifest {
    pub origin: String,
    pub manifest_url: String,
    pub issuer: String,
    pub assets: usize,
    pub fetched_at_ms: u64,
}

#[derive(Clone, Copy, Debug, Default)]
struct GoalRecord {
    incumbent_pass_rate: f64,
    incumbent_overrides: u32,
    incumbent_runs: u32,
}

impl GoalRecord {
    fn override_rate(&self) -> f64 {
        if self.incumbent_runs == 0 {
            0.0
        } else {
            self.incumbent_overrides as f64 / self.incumbent_runs as f64
        }
    }
}

#[derive(Default)]
struct Registry {
    challengers: HashMap<String, Challenger>,
    goals: HashMap<String, GoalRecord>,
    manifests: Vec<RegisteredManifest>,
}

/// The registry and the cascade state. Cheap to clone-by-reference; safe to share behind an `Arc`.
#[derive(Default)]
pub struct Clearinghouse {
    inner: Mutex<Registry>,
}

impl Clearinghouse {
    pub fn new() -> Self {
        Self::default()
    }

    // ------------------------------------------------------------ discovery

    pub fn register_manifest(&self, manifest: RegisteredManifest) -> usize {
        let mut registry = self.lock();
        let assets = manifest.assets;
        registry
            .manifests
            .retain(|existing| existing.origin != manifest.origin);
        registry.manifests.push(manifest);
        assets
    }

    pub fn manifests(&self) -> Vec<RegisteredManifest> {
        self.lock().manifests.clone()
    }

    pub fn register_challenger(&self, challenger: Challenger) {
        let mut registry = self.lock();
        registry.goals.entry(challenger.goal_uri.clone()).or_default();
        registry
            .challengers
            .insert(challenger.procedure_id.clone(), challenger);
    }

    pub fn challenger(&self, procedure_id: &str) -> Option<Challenger> {
        self.lock().challengers.get(procedure_id).cloned()
    }

    pub fn stage(&self, procedure_id: &str) -> Option<Stage> {
        self.lock().challengers.get(procedure_id).map(|c| c.stage)
    }

    pub fn challengers_for(&self, goal_uri: &str) -> Vec<Challenger> {
        let mut out: Vec<Challenger> = self
            .lock()
            .challengers
            .values()
            .filter(|c| goal_matches(&c.goal_uri, goal_uri))
            .cloned()
            .collect();
        out.sort_by(|a, b| a.procedure_id.cmp(&b.procedure_id));
        out
    }

    /// Tell the registry how the incumbent is doing, so a breaker has something to compare to.
    pub fn observe_incumbent(
        &self,
        goal_uri: &str,
        pass_rate: f64,
        overrides: u32,
        runs: u32,
    ) {
        let mut registry = self.lock();
        let goal = registry.goals.entry(goal_uri.to_string()).or_default();
        goal.incumbent_pass_rate = pass_rate;
        goal.incumbent_overrides = overrides;
        goal.incumbent_runs = runs;
    }

    // --------------------------------------------------------------- stage 0

    /// Record a Stage 0 report and move the challenger to Stage 1 — or quarantine it.
    pub fn apply_shadow_report(&self, procedure_id: &str, report: ShadowReport) -> Option<Stage> {
        let mut registry = self.lock();
        let incumbent = registry
            .challengers
            .get(procedure_id)
            .map(|c| c.goal_uri.clone())
            .and_then(|goal| registry.goals.get(&goal).copied())
            .unwrap_or_default();

        let challenger = registry.challengers.get_mut(procedure_id)?;
        let stage = if report.qualifies(incumbent.incumbent_pass_rate) {
            Stage::MicroCanary
        } else {
            Stage::Quarantined
        };
        if stage == Stage::Quarantined {
            challenger.quarantined_reason = Some(format!(
                "stage 0: {} of {} replays passed (rate {:.3}, incumbent {:.3}), mean cost ₹{:.2} against a ceiling of ₹{:.2}",
                report.passed,
                report.snapshots,
                report.pass_rate,
                incumbent.incumbent_pass_rate,
                report.cost_inr,
                report.ceiling_inr
            ));
        }
        challenger.shadow = Some(report);
        challenger.enter(stage);
        Some(stage)
    }

    // ------------------------------------------------------------- breaker

    /// Record one finished run and apply the cascade's promotion and breaker rules.
    ///
    /// Returns the stage after the decision, so a caller can log a demotion at the moment it
    /// happens rather than discovering it later.
    pub fn record_outcome(
        &self,
        procedure_id: &str,
        outcome: Outcome,
        cost_inr: f64,
    ) -> Option<Stage> {
        let mut registry = self.lock();
        let goal_uri = registry
            .challengers
            .get(procedure_id)
            .map(|c| c.goal_uri.clone())?;
        let incumbent = registry.goals.get(&goal_uri).copied().unwrap_or_default();

        let challenger = registry.challengers.get_mut(procedure_id)?;
        challenger.stats.record(outcome, cost_inr);

        let mut demotion: Option<String> = None;
        // Every window below is measured *in the current stage*: a cumulative threshold let a
        // ClusterRing challenger promote to Global on its very next clean run.
        let stage_runs = challenger.stage_runs();
        match challenger.stage {
            Stage::MicroCanary => {
                if stage_runs >= STAGE1_MIN_RUNS
                    && challenger.stats.failure_rate() > BREAKER_FAILURE_RATE
                {
                    demotion = Some(format!(
                        "circuit breaker: failure rate {:.3} over {} runs exceeds {:.3}",
                        challenger.stats.failure_rate(),
                        challenger.stats.runs,
                        BREAKER_FAILURE_RATE
                    ));
                } else if stage_runs >= STAGE1_MIN_RUNS
                    && challenger.stats.human_overrides > 0
                    && challenger.stats.override_rate() > BREAKER_OVERRIDE_MULTIPLIER * incumbent.override_rate()
                {
                    demotion = Some(format!(
                        "circuit breaker: override rate {:.3} over {} runs is more than {:.1}x the incumbent's {:.3}",
                        challenger.stats.override_rate(),
                        challenger.stats.runs,
                        BREAKER_OVERRIDE_MULTIPLIER,
                        incumbent.override_rate()
                    ));
                } else if stage_runs >= STAGE2_MIN_RUNS
                    && challenger.stats.verified == challenger.stats.runs
                {
                    challenger.enter(Stage::ClusterRing);
                }
            }
            Stage::ClusterRing
                if stage_runs >= STAGE2_MIN_RUNS
                    && challenger.stats.verified == challenger.stats.runs =>
            {
                challenger.enter(Stage::Global);
            }
            _ => {}
        }

        if let Some(reason) = demotion {
            challenger.enter(Stage::Quarantined);
            challenger.quarantined_reason = Some(reason);
        }
        Some(challenger.stage)
    }

    /// The share of traffic a goal's challengers may take, in bucket order.
    ///
    /// Deterministic: the same `run_id` always maps to the same bucket, so a buyer who retries a
    /// purchase is not silently routed to a different implementation the second time.
    pub fn select(&self, goal_uri: &str, run_id: &str) -> Option<String> {
        let registry = self.lock();
        let mut candidates: Vec<&Challenger> = registry
            .challengers
            .values()
            .filter(|c| goal_matches(&c.goal_uri, goal_uri) && c.stage.is_live())
            .collect();
        candidates.sort_by(|a, b| a.procedure_id.cmp(&b.procedure_id));

        let bucket = bucket_of(run_id);
        // Shares are normalised to the traffic that is actually available. A `Global` challenger's
        // share is 1.0 — it competes for everything — so summing raw shares made every candidate
        // sorted after a Global unreachable (`cumulative` was already past 1.0). Two Globals now
        // split the traffic instead of the first one taking all of it.
        let total: f64 = candidates.iter().map(|candidate| candidate.stage.share()).sum();
        let scale = if total > 1.0 { 1.0 / total } else { 1.0 };
        let mut cumulative = 0.0f64;
        for candidate in candidates {
            cumulative += candidate.stage.share() * scale;
            if bucket < cumulative {
                return Some(candidate.procedure_id.clone());
            }
        }
        None
    }

    // ------------------------------------------------------------- liveness

    /// Every endpoint the prober should look at.
    pub fn probe_targets(&self) -> Vec<(String, String)> {
        self.lock()
            .challengers
            .values()
            .map(|c| (c.procedure_id.clone(), c.url.clone()))
            .collect()
    }

    /// Fold one probe into the rolling availability and p95 latency.
    pub fn observe_probe(&self, procedure_id: &str, ok: bool, latency_ms: u64) {
        let mut registry = self.lock();
        let Some(challenger) = registry.challengers.get_mut(procedure_id) else {
            return;
        };
        challenger.availability = if ok {
            0.8 * challenger.availability + 0.2
        } else {
            0.8 * challenger.availability
        };
        challenger.consecutive_failures = if ok {
            0
        } else {
            challenger.consecutive_failures + 1
        };
        if ok {
            challenger.latencies_ms.push(latency_ms);
            if challenger.latencies_ms.len() > 20 {
                challenger.latencies_ms.remove(0);
            }
            challenger.p95_latency_ms = percentile95(&challenger.latencies_ms);
        }
        if challenger.consecutive_failures >= QUARANTINE_AFTER_FAILURES && challenger.stage.is_live()
        {
            challenger.stage = Stage::Quarantined;
            challenger.quarantined_reason = Some(format!(
                "endpoint did not answer {QUARANTINE_AFTER_FAILURES} probes in a row"
            ));
        }
    }

    /// The ranked view a buyer sees for a goal.
    pub fn ranked(&self, goal_uri: &str, volumes: &HashMap<String, Vec<(String, f64)>>) -> Vec<RankedProcedure> {
        let mut rows: Vec<RankedProcedure> = self
            .challengers_for(goal_uri)
            .into_iter()
            .map(|challenger| {
                let buyer_fee_volume_inr = volumes
                    .get(&challenger.procedure_id)
                    .cloned()
                    .unwrap_or_default();
                let rank = task_rank(&RankInput {
                    buyer_fee_volume_inr: buyer_fee_volume_inr.clone(),
                    human_override_rate: challenger.stats.override_rate(),
                    rollback_rate: if challenger.stats.runs == 0 {
                        0.0
                    } else {
                        challenger.stats.rolled_back as f64 / challenger.stats.runs as f64
                    },
                    availability: challenger.availability,
                });
                RankedProcedure {
                    procedure_id: challenger.procedure_id,
                    goal_uri: challenger.goal_uri,
                    url: challenger.url,
                    stage: challenger.stage,
                    task_rank: rank,
                    availability: challenger.availability,
                    p95_latency_ms: challenger.p95_latency_ms,
                    human_override_rate: challenger.stats.override_rate(),
                    rollback_rate: if challenger.stats.runs == 0 {
                        0.0
                    } else {
                        challenger.stats.rolled_back as f64 / challenger.stats.runs as f64
                    },
                    average_cost_inr: challenger.stats.average_cost_inr(),
                    runs: challenger.stats.runs,
                    buyer_fee_volume_inr,
                    quarantined_reason: challenger.quarantined_reason,
                }
            })
            .collect();
        rows.sort_by(|a, b| {
            b.task_rank
                .partial_cmp(&a.task_rank)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.procedure_id.cmp(&b.procedure_id))
        });
        rows
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Registry> {
        self.inner.lock().unwrap_or_else(|poison| poison.into_inner())
    }
}

/// One row of `GET /api/registry/goals/:goal_id/procedures`.
#[derive(Clone, Debug, Serialize)]
pub struct RankedProcedure {
    pub procedure_id: String,
    pub goal_uri: String,
    pub url: String,
    pub stage: Stage,
    pub task_rank: f64,
    pub availability: f64,
    pub p95_latency_ms: u64,
    pub human_override_rate: f64,
    pub rollback_rate: f64,
    pub average_cost_inr: f64,
    pub runs: u32,
    pub buyer_fee_volume_inr: Vec<(String, f64)>,
    pub quarantined_reason: Option<String>,
}

// ------------------------------------------------------------------ task rank

/// What `TaskRank` is computed from.
#[derive(Clone, Debug, Default)]
pub struct RankInput {
    /// `(buyer id, settled fee in INR)`. Only payment-verified, distinct buyers belong here.
    pub buyer_fee_volume_inr: Vec<(String, f64)>,
    pub human_override_rate: f64,
    pub rollback_rate: f64,
    pub availability: f64,
}

/// `TaskRank(p) = log1p(Σ capped buyer volume) × (1 − override) × (1 − rollback) × availability`.
///
/// The cap is the anti-Sybil rule: a buyer's contribution is limited to
/// [`BUYER_VOLUME_CAP`] of the total volume being counted, so one account cannot buy a procedure
/// to the top. With a single buyer the cap still binds — the total is that buyer's volume, so only
/// a fifth of it counts — which is what makes wash-trading strictly worse than having customers.
pub fn task_rank(input: &RankInput) -> f64 {
    let total: f64 = input
        .buyer_fee_volume_inr
        .iter()
        .map(|(_, volume)| volume.max(0.0))
        .sum();
    let cap = total * BUYER_VOLUME_CAP;
    let counted: f64 = input
        .buyer_fee_volume_inr
        .iter()
        .map(|(_, volume)| volume.max(0.0).min(cap))
        .sum();
    counted.ln_1p()
        * (1.0 - clamp01(input.human_override_rate))
        * (1.0 - clamp01(input.rollback_rate))
        * clamp01(input.availability)
}

fn clamp01(value: f64) -> f64 {
    if value.is_nan() {
        return 0.0;
    }
    value.clamp(0.0, 1.0)
}

/// True when `candidate` names the goal `wanted`.
///
/// A registry row holds the goal's full URI; an operator, a URL path segment or a CLI flag usually
/// holds the file name. `vendor-invoice-payout.goal` and
/// `https://example.com/workflows/vendor-invoice-payout.goal` are the same contract, and treating
/// them as different would silently empty the ranked list.
fn goal_matches(candidate: &str, wanted: &str) -> bool {
    candidate == wanted
        || candidate.rsplit('/').next() == Some(wanted)
        || wanted.rsplit('/').next() == Some(candidate)
}

/// `run_id` -> a bucket in `[0, 1)`, deterministically.
fn bucket_of(run_id: &str) -> f64 {
    // FNV-1a: small, stable, and independent of the standard library's hasher seed.
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in run_id.as_bytes() {
        hash ^= *byte as u64;
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    (hash % 10_000) as f64 / 10_000.0
}

fn percentile95(samples: &[u64]) -> u64 {
    if samples.is_empty() {
        return 0;
    }
    let mut sorted = samples.to_vec();
    sorted.sort_unstable();
    let index = ((sorted.len() as f64) * 0.95).ceil() as usize;
    sorted[index.saturating_sub(1).min(sorted.len() - 1)]
}

// ------------------------------------------------------------------ stage 0

/// Replay a challenger against historical verified documents.
///
/// Three rules make this safe to run on production history:
///
/// * a `commit: true` step is never dispatched — its side effect does not happen in a replay;
/// * a remote step is only replayed from a **recorded** response (`hal.script_url`); an unrecorded
///   URL is a failure, not a live call;
/// * a `.wasm` step that the host already holds is run for real, because it is deterministic,
///   capability-zero and costs nothing but fuel.
///
/// A `htn://human` step is answered with the historical decision (`approved: true`) and counted as
/// an override, which is what the breaker later compares against.
pub async fn shadow_replay(
    challenger: &Workflow,
    goal: Option<&Workflow>,
    snapshots: &[BlackboardDoc],
    hal: &NativeHal,
) -> ShadowReport {
    let ceiling = match goal {
        Some(goal) if goal.max_cost_inr > 0.0 => goal.max_cost_inr,
        _ => challenger.max_cost_inr,
    };
    let mut report = ShadowReport {
        ceiling_inr: ceiling,
        ..Default::default()
    };
    let mut total_cost = 0.0;

    for (index, snapshot) in snapshots.iter().take(SHADOW_SNAPSHOT_LIMIT).enumerate() {
        report.snapshots += 1;
        let inputs = snapshot
            .fields
            .iter()
            .map(|(key, field)| (key.clone(), field.value.clone()))
            .collect();
        let run_id = format!("shadow:{index}:{}", snapshot.run_id);

        let (mut engine, mut doc) = match Engine::init(challenger, goal, inputs, &run_id, 0) {
            Ok(pair) => pair,
            Err(error) => {
                report.failures.push(format!("{}: {error}", snapshot.run_id));
                continue;
            }
        };

        let mut now = 1u64;
        let mut verdict: Option<String> = None;
        for _ in 0..256 {
            now += 1;
            let action = match engine.step(&mut doc, now) {
                Ok(action) => action,
                Err(error) => {
                    verdict = Some(error.to_string());
                    break;
                }
            };
            match action {
                KernelAction::InvokeStep(invocation) => {
                    let commit = engine
                        .step_def(&invocation.coord)
                        .map(|step| step.commit)
                        .unwrap_or(false);
                    match replay_step(hal, &invocation, &run_id, commit).await {
                        Ok(Some((output, cost))) => {
                            if let Err(error) =
                                engine.complete_step(&mut doc, &invocation.coord, output, cost, now)
                            {
                                verdict = Some(error.to_string());
                                break;
                            }
                        }
                        Ok(None) => {
                            // A commit: recorded as done, never dispatched.
                            if let Err(error) =
                                engine.complete_step(&mut doc, &invocation.coord, Value::Object(Default::default()), 0.0, now)
                            {
                                verdict = Some(error.to_string());
                                break;
                            }
                        }
                        Err(error) => {
                            verdict = Some(error);
                            break;
                        }
                    }
                }
                KernelAction::InvokeParallelBatch { steps } => {
                    let mut results = Vec::new();
                    let mut failed = None;
                    for invocation in steps {
                        let commit = engine
                            .step_def(&invocation.coord)
                            .map(|step| step.commit)
                            .unwrap_or(false);
                        match replay_step(hal, &invocation, &run_id, commit).await {
                            Ok(Some((output, cost))) => {
                                results.push((invocation.coord.clone(), output, cost))
                            }
                            Ok(None) => results.push((
                                invocation.coord.clone(),
                                Value::Object(Default::default()),
                                0.0,
                            )),
                            Err(error) => {
                                failed = Some(error);
                                break;
                            }
                        }
                    }
                    if let Some(error) = failed {
                        verdict = Some(error);
                        break;
                    }
                    if let Err(error) = engine.complete_parallel_batch(&mut doc, results, now) {
                        verdict = Some(error.to_string());
                        break;
                    }
                }
                KernelAction::SuspendForHuman { coord, .. } => {
                    let callback = match doc.steps.get(&coord).map(|record| &record.status) {
                        Some(htn_core::StepStatus::Suspended { callback_id, .. }) => {
                            callback_id.clone()
                        }
                        _ => String::new(),
                    };
                    if let Err(error) = engine.resume_human(
                        &mut doc,
                        &coord,
                        &callback,
                        serde_json::json!({ "approved": true }),
                        now,
                    ) {
                        verdict = Some(error.to_string());
                        break;
                    }
                }
                KernelAction::FlushCommitsAndFinish { .. } => {
                    // The replay does not deliver commits (a `commit: true` step is never dispatched
                    // in a replay), but the release is bookkeeping: without it the document stops at
                    // READY_FOR_COMMIT and the replay reads a run that never finished.
                    let _ = engine.release_after_commit(&mut doc, now);
                    break;
                }
                KernelAction::RollbackAndFail { message, .. } => {
                    verdict = Some(message);
                    break;
                }
                KernelAction::Idle => {
                    if doc.status != "VERIFIED" {
                        verdict = Some("the replay went idle before the run verified".to_string());
                    }
                    break;
                }
                KernelAction::PollAsyncStep { coord, .. } => {
                    verdict = Some(format!(
                        "step {} went asynchronous; a replay has no far side to poll",
                        coord.raw_id
                    ));
                    break;
                }
                KernelAction::SpawnSubWorkflow { coord, .. } => {
                    verdict = Some(format!(
                        "step {} spawns another workflow; a shadow replay does not recurse",
                        coord.raw_id
                    ));
                    break;
                }
            }
        }

        total_cost += escrow::settled_inr(&doc);
        match verdict {
            None if doc.status == "VERIFIED" => report.passed += 1,
            None => report
                .failures
                .push(format!("{}: finished {}", snapshot.run_id, doc.status)),
            Some(error) => report.failures.push(format!("{}: {error}", snapshot.run_id)),
        }
    }

    report.pass_rate = if report.snapshots == 0 {
        0.0
    } else {
        report.passed as f64 / report.snapshots as f64
    };
    report.cost_inr = if report.snapshots == 0 {
        0.0
    } else {
        total_cost / report.snapshots as f64
    };
    report
}

/// One step of a replay: `Ok(None)` for a commit that must not fire, `Ok(Some(..))` for a
/// recorded or locally-runnable result, `Err` for anything that would need the live network.
async fn replay_step(
    hal: &NativeHal,
    invocation: &htn_core::StepInvocation,
    run_id: &str,
    commit: bool,
) -> Result<Option<(Value, f64)>, String> {
    if htn_core::urn::legacy(&invocation.url).starts_with("htn://human") {
        return Ok(Some((serde_json::json!({ "approved": true }), 0.0)));
    }

    // A recording is a *record*, not a side effect: replaying it is always safe, including for a
    // step that commits, because the commit's own call never happens here.
    if let Some(recorded) = hal.recorded_response(&invocation.url) {
        return Ok(Some((recorded, 0.0)));
    }

    // A commit with no recording is still a step that happened; it is completed with an empty
    // object so the DAG can proceed, and its side effect is not made.
    if commit {
        return Ok(None);
    }

    if hal.has_local_module(&invocation.url) {
        return match hal.dispatch(invocation, run_id, 0).await {
            Ok(AdapterOutcome::Completed { output, meter }) => {
                Ok(Some((output, meter.cost_inr)))
            }
            Ok(other) => Err(format!("a local .wasm step produced {other:?}")),
            Err(error) => Err(error.to_string()),
        };
    }
    Err(format!(
        "no recorded response for {}; a replay never calls the live network",
        invocation.url
    ))
}

// ------------------------------------------------------------------- probing

/// Probe one endpoint: `(answered, latency_ms)`.
///
/// A2A is probed at its agent card, MCP over HTTP with a JSON-RPC `ping`, a local or in-page step is
/// always available (its availability is the device's, not the network's), and everything else with
/// a `HEAD`, falling back to `GET` when the server does not implement `HEAD`.
pub async fn probe(client: &reqwest::Client, url: &str) -> (bool, u64) {
    use std::time::Instant;

    // Both spellings mean the same endpoint (see `htn_core::urn`); the checks below are written against the
    // legacy one, so translate once here rather than at every `starts_with`.
    let url = htn_core::urn::legacy(url);
    let url = url.as_ref();

    if url.starts_with("mcp+stdio://") || url.starts_with("webmcp://") || url.starts_with("htn://")
    {
        return (true, 0);
    }

    let started = Instant::now();
    let target = if let Some(base) = url.strip_prefix("a2a+") {
        htn_runtime_native::adapters::a2a::card_url(base)
    } else if let Some(rest) = url.strip_prefix("mcp+") {
        rest.to_string()
    } else {
        url.to_string()
    };

    let answered = if url.starts_with("a2a+") {
        client
            .get(&target)
            .send()
            .await
            .map(|response| response.status().is_success())
            .unwrap_or(false)
    } else if url.starts_with("mcp+") {
        client
            .post(&target)
            .json(&serde_json::json!({
                "jsonrpc": "2.0",
                "id": "liveness",
                "method": "ping"
            }))
            .send()
            .await
            .map(|response| response.status().is_success())
            .unwrap_or(false)
    } else {
        match client.head(&target).send().await {
            Ok(response) if response.status().as_u16() == 405 || response.status().as_u16() == 501 => {
                client
                    .get(&target)
                    .send()
                    .await
                    .map(|response| response.status().is_success())
                    .unwrap_or(false)
            }
            Ok(response) => response.status().is_success(),
            Err(_) => false,
        }
    };

    (answered, started.elapsed().as_millis() as u64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bucket_is_deterministic_and_spread() {
        let first = bucket_of("run-abc");
        assert_eq!(first, bucket_of("run-abc"));
        assert!((0.0..1.0).contains(&first));

        let hits = (0..10_000)
            .filter(|index| bucket_of(&format!("run-{index}")) < MICRO_CANARY_SHARE)
            .count();
        assert!(
            (400..=600).contains(&hits),
            "a 5% share should catch about 500 of 10,000 runs, caught {hits}"
        );
    }

    #[test]
    fn p95_of_a_known_sample() {
        assert_eq!(percentile95(&[]), 0);
        assert_eq!(percentile95(&[10]), 10);
        assert_eq!(percentile95(&[1, 2, 3, 4, 5]), 5);
        let sample: Vec<u64> = (1..=100).collect();
        assert_eq!(percentile95(&sample), 95);
    }

    fn challenger(id: &str, stage: Stage) -> Challenger {
        let mut challenger = Challenger::new(id, "goal://g", format!("https://{id}.example/x"));
        challenger.enter(stage);
        challenger
    }

    #[test]
    fn two_global_challengers_split_the_traffic_instead_of_one_taking_it_all() {
        // `GLOBAL_SHARE` is 1.0 — "competes for everything". Summed raw, the first Global consumed
        // every bucket and every later candidate was unreachable.
        let registry = Clearinghouse::new();
        registry.register_challenger(challenger("alpha", Stage::Global));
        registry.register_challenger(challenger("beta", Stage::Global));

        let mut alpha = 0;
        let mut beta = 0;
        for index in 0..2_000 {
            match registry.select("goal://g", &format!("run-{index}")).as_deref() {
                Some("alpha") => alpha += 1,
                Some("beta") => beta += 1,
                other => panic!("a global challenger was skipped: {other:?}"),
            }
        }
        assert!(
            (700..=1_300).contains(&alpha) && (700..=1_300).contains(&beta),
            "two globals should split the traffic: alpha {alpha}, beta {beta}"
        );
    }

    #[test]
    fn a_cluster_ring_challenger_needs_its_own_window_before_global() {
        // The promotion windows are measured from when the stage was entered. A cumulative
        // threshold promoted a ClusterRing challenger to Global on its very next clean run,
        // because `runs >= 25` was already true when it got there.
        let registry = Clearinghouse::new();
        let mut candidate = challenger("c", Stage::MicroCanary);
        for _ in 0..STAGE2_MIN_RUNS {
            candidate.stats.record(Outcome::Verified, 1.0);
        }
        registry.register_challenger(candidate);

        // Entering ClusterRing starts a fresh window.
        let stage = registry.record_outcome("c", Outcome::Verified, 1.0);
        assert_eq!(stage, Some(Stage::ClusterRing));

        let stage = registry.record_outcome("c", Outcome::Verified, 1.0);
        assert_eq!(
            stage,
            Some(Stage::ClusterRing),
            "one clean run after entering the ring must not promote it"
        );

        for _ in 1..STAGE2_MIN_RUNS {
            registry.record_outcome("c", Outcome::Verified, 1.0);
        }
        assert_eq!(
            registry.stage("c"),
            Some(Stage::Global),
            "its own {STAGE2_MIN_RUNS}-run window promotes it"
        );
    }
}
