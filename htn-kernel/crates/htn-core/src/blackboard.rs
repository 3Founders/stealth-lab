//! The blackboard: run state that is also a document.
//!
//! A `BlackboardDoc` is serialised as `workspace.html` — a self-contained HTML5 file a person can
//! open in a browser, read, and edit by hand. That is not a debug dump. The HTML *is* the state:
//! the person changes a value in it, hands it back, and [`BlackboardDoc::sync_from_edited_html`]
//! pins that field and marks the steps downstream of it stale, so the run recomputes exactly the
//! part the edit invalidated.
//!
//! ## The three parts of the document
//!
//! * `<meta name="htn-*">` in the head: run id, procedure, goal, revision, status.
//! * `#execution-status`: one `<tr>` per step, with `data-step` / `data-status` and the fields of
//!   that status (a running step's task handle, a suspended step's callback id, and so on).
//! * `#blackboard-fields`: one `<data>` per field, with its JSON type, sensitivity, author and
//!   pinned flag. Scalars are stored raw; arrays and objects are stored as JSON.
//!
//! Everything that does not fit a table — the two-phase commit queue, the escrow ledger and the
//! copy-on-write revision snapshots — rides in `<script type="application/json" id="htn-ledger">`.
//!
//! ## Losslessness
//!
//! `from_html(to_html())` reconstructs the document exactly: same steps in the same order, same
//! `serde_json::Value` types (a `1.0` stays a float, a `1` stays an integer, a string `"1"`
//! stays a string), same ledger. That is asserted by the conformance suite, because a codec that
//! silently rounds is worse than one that refuses.
//!
//! ## A deliberate extension
//!
//! [`StepRecord`] carries `reads` and `writes` on top of the fields the format needs to render.
//! Without them the document cannot answer the one question an edit asks — *which steps consumed
//! this field, and what did they produce?* — and a reload would lose the ability to mark exactly
//! the downstream steps stale. They are rendered as `data-reads` / `data-writes`, comma
//! separated, which assumes a field key has no comma in it. Keys are identifiers; the parser
//! never produces one with a comma.

use std::collections::{BTreeMap, HashSet};

use indexmap::IndexMap;
use quick_xml::events::Event;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::escrow::EscrowEvent;
use crate::parser::{Integrity, Sensitivity, StepCoord};
use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

// ------------------------------------------------------------------- status

/// Where a step is. The tag strings are the wire format in `workspace.html` and in `when:`
/// expressions (`steps.2a.1.status == "FAILED"`).
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum StepStatus {
    Pending,
    Running {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        task_handle: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        poll_url: Option<String>,
        started_at_ms: u64,
    },
    Suspended {
        callback_id: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        expires_at_ms: Option<u64>,
    },
    Done {
        completed_at_ms: u64,
        actual_cost_inr: f64,
    },
    Stale {
        invalidated_by_revision: u32,
    },
    Skipped {
        reason: String,
    },
    Failed {
        error_code: String,
        message: String,
    },
    RolledBack,
}

impl StepStatus {
    pub fn tag(&self) -> &'static str {
        match self {
            StepStatus::Pending => "PENDING",
            StepStatus::Running { .. } => "RUNNING",
            StepStatus::Suspended { .. } => "SUSPENDED",
            StepStatus::Done { .. } => "DONE",
            StepStatus::Stale { .. } => "STALE",
            StepStatus::Skipped { .. } => "SKIPPED",
            StepStatus::Failed { .. } => "FAILED",
            StepStatus::RolledBack => "ROLLED_BACK",
        }
    }

    pub fn is_terminal(&self) -> bool {
        matches!(
            self,
            StepStatus::Done { .. }
                | StepStatus::Skipped { .. }
                | StepStatus::Failed { .. }
                | StepStatus::RolledBack
        )
    }

    pub fn is_settled(&self) -> bool {
        matches!(
            self,
            StepStatus::Done { .. } | StepStatus::Skipped { .. }
        )
    }
}

// -------------------------------------------------------------------- records

fn is_false(b: &bool) -> bool {
    !*b
}

/// One value on the blackboard, with everything a reviewer needs to judge it.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct FieldEntry {
    pub value: Value,
    pub label: String,
    pub section: String,
    pub sensitivity: Sensitivity,
    /// FIDES / CaMeL integrity taint (`TRUSTED` vs `UNTRUSTED` external tool output).
    #[serde(default)]
    pub integrity: Integrity,
    /// `input`, `step:2a.1`, `human:founder`.
    pub author: String,
    /// A pinned field is never overwritten by an automated step write.
    pub pinned: bool,
    /// Slice 31 #4: First-class RFC 9110 MIME media type (`text/markdown`, `application/json`, `application/pdf`, ...).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub media_type: Option<String>,
    /// Slice 31 #8: Structured origin (`kell:local`, `tool:<reg>`, `model:<host>`, `procedure:<id>`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin: Option<String>,
    /// Slice 31 #9: True when output was truncated/repaired or harvested from a timed-out step.
    #[serde(default, skip_serializing_if = "is_false")]
    pub partial: bool,
    /// Slice 31 #5/#7: Content hash of `value` for Action Cache keys, `If-Range` ETag checks, and Salsa short-circuiting.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output_hash: Option<String>,
}

#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct StepRecord {
    pub coord: StepCoord,
    pub label: String,
    pub status: StepStatus,
    pub depends_on: Vec<StepCoord>,
    /// Field keys this step's expressions read. Drives taint and staleness.
    #[serde(default)]
    pub reads: Vec<String>,
    /// Field keys this step writes.
    #[serde(default)]
    pub writes: Vec<String>,
    /// A step rerouted to its fallback must not loop back to the original URL.
    #[serde(default)]
    pub fallback_used: bool,
}

/// A side effect held until the goal's verification passes. This is the two-phase commit.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct PendingCommit {
    pub step_coord: StepCoord,
    pub url: String,
    pub payload: Value,
    pub idempotency_key: String,
}

/// Maximum number of inline historical snapshots kept in `#htn-ledger` to prevent O(N²) HTML bloat.
pub const MAX_INLINE_REVISIONS: usize = 12;

/// Cap individual field payloads inside *historical* snapshots (current `doc.fields` is always lossless).
const MAX_SNAPSHOT_FIELD_BYTES: usize = 16_384;

/// Escape JSON for safe embedding inside an HTML5 RAWTEXT `<script type="application/json">` tag.
/// Keeps the body valid JSON for browser `JSON.parse()` AND valid XML for `quick_xml` while
/// preventing `</script>` or `<!--` breakout.
pub fn escape_json_for_html_script(json: &str) -> String {
    let mut out = String::with_capacity(json.len());
    for ch in json.chars() {
        match ch {
            '<' => out.push_str("\\u003c"),
            '>' => out.push_str("\\u003e"),
            '&' => out.push_str("\\u0026"),
            '\u{2028}' => out.push_str("\\u2028"),
            '\u{2029}' => out.push_str("\\u2029"),
            other => out.push(other),
        }
    }
    out
}

fn bounded_snapshot_field(entry: &FieldEntry) -> FieldEntry {
    let mut cloned = entry.clone();
    match &cloned.value {
        Value::String(s) if s.len() > MAX_SNAPSHOT_FIELD_BYTES => {
            let mut cut = MAX_SNAPSHOT_FIELD_BYTES;
            while cut > 0 && !s.is_char_boundary(cut) {
                cut -= 1;
            }
            cloned.value = Value::String(format!(
                "{}... [snapshot truncated: {} bytes total]",
                &s[..cut],
                s.len()
            ));
        }
        other => {
            if let Ok(raw) = serde_json::to_string(other) {
                if raw.len() > MAX_SNAPSHOT_FIELD_BYTES {
                    cloned.value = serde_json::json!({
                        "_snapshot_truncated": true,
                        "bytes": raw.len()
                    });
                }
            }
        }
    }
    cloned
}

/// Current `BlackboardDoc` schema version for read-time upcasting (Slice 22 §3 A.3).
pub const CURRENT_SCHEMA_VERSION: u32 = 2;

/// Fields whose serialized UTF-8 byte size exceeds this threshold auto-spill to `bb:sha256/<hex>`
/// using a lightweight `$bb_claim` envelope (Slice 22 §3 B.1).
pub const FIELD_CLAIM_CHECK_THRESHOLD_BYTES: usize = 16 * 1024;

/// Maximum operation-log entries retained inline on `BlackboardDoc`.
pub const MAX_WORKSPACE_OPLOG: usize = 64;

fn default_schema_version() -> u32 {
    CURRENT_SCHEMA_VERSION
}

/// If `value` is a Claim-Check pointer (`{"$bb_claim": "bb:sha256/<hex>", ...}`), return its URI.
pub fn claim_check_uri(value: &Value) -> Option<&str> {
    value
        .as_object()?
        .get("$bb_claim")?
        .as_str()
        .map(str::trim)
        .filter(|s| s.starts_with("bb:sha256/") || s.starts_with("bb://sha256/"))
}

/// Construct a lightweight inline Claim-Check pointer for a spilled field value.
pub fn make_claim_check(uri: &str, bytes: usize, mime: &str, preview: &str) -> Value {
    let clipped: String = preview.chars().take(512).collect();
    serde_json::json!({
        "$bb_claim": uri,
        "bytes": bytes,
        "mime": mime,
        "preview": clipped,
    })
}

/// Pure read-time upcaster from any persisted schema version (`v1`, `v2`, ...) to the current
/// `BlackboardDoc` shape (Slice 22 §3 A.3).
pub fn upcast_blackboard(mut raw: Value) -> Result<BlackboardDoc> {
    if let Some(obj) = raw.as_object_mut() {
        let ver = obj
            .get("schema_version")
            .and_then(Value::as_u64)
            .unwrap_or(1) as u32;
        if ver < 2 {
            // v1 -> v2: additive defaults for workspace_tree, workspace_oplog, and schema_version.
            obj.entry("workspace_tree".to_string())
                .or_insert_with(|| Value::Object(serde_json::Map::new()));
            obj.entry("workspace_oplog".to_string())
                .or_insert_with(|| Value::Array(Vec::new()));
            obj.insert(
                "schema_version".to_string(),
                Value::Number(CURRENT_SCHEMA_VERSION.into()),
            );
        }
    }
    serde_json::from_value(raw).map_err(|e| KernelError::InvalidDocument(format!("upcast_blackboard: {e}")))
}

/// Compact per-revision diff recorded on each promoted commit (Slice 22 §3 D.2).
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug, Default)]
pub struct WorkspaceCommitDiff {
    pub step_coord: String,
    pub base_tree_hash: String,
    pub new_tree_hash: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub added: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub modified: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub deleted: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub stats: Vec<String>,
}

/// First-class merge conflict record produced when parallel branches mutate the same path incompatibly.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug)]
pub struct WorkspaceConflict {
    pub path: String,
    pub base_uri: Option<String>,
    pub branches: Vec<(String, Option<String>)>,
    pub reason: String,
}

/// Immutable operation-log entry for workspace tree transitions (Slice 22 §3 D).
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum WorkspaceOp {
    Promote {
        rev: u32,
        step_coord: String,
        tree_hash: String,
        at_ms: u64,
    },
    Discard {
        step_coord: String,
        reason: String,
        at_ms: u64,
    },
    Rollback {
        from_rev: u32,
        to_rev: u32,
        tree_hash: String,
        at_ms: u64,
    },
    Merge {
        rev: u32,
        branches: Vec<String>,
        tree_hash: String,
        at_ms: u64,
    },
}

/// One content-addressed file in the run's kernel-native workspace tree (Slice 21 §3 C.1).
///
/// Only lightweight metadata (normalized relative path -> `bb:sha256/<hex>` + IFC sensitivity)
/// rides in `BlackboardDoc` and `RevisionSnapshot`; encrypted bytes live in the blob store.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug)]
pub struct WorkspaceBlobRef {
    pub uri: String,
    pub size_bytes: u64,
    pub mime: String,
    pub sensitivity: Sensitivity,
    pub author_step: String,
    pub updated_at_ms: u64,
}

/// A copy-on-write snapshot, kept so a rollback and a diff are both possible.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct RevisionSnapshot {
    pub revision: u32,
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    pub at_ms: u64,
    pub reason: String,
    /// A vector, not a map: JSON object keys must be strings and a coordinate is not one.
    pub steps: Vec<StepRecord>,
    pub fields: Vec<(String, FieldEntry)>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub workspace_tree: BTreeMap<String, WorkspaceBlobRef>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub workspace_diff: Option<WorkspaceCommitDiff>,
}

// --------------------------------------------------------------- the document

#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct BlackboardDoc {
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    pub run_id: String,
    pub title: String,
    pub procedure_ref: String,
    pub goal_ref: Option<String>,
    /// The run that spawned this one, when this document is a child workflow's blackboard.
    /// Together with `parent_budget_frame` it is what lets the Clearinghouse walk a multi-hop
    /// royalty tree back to the run a person actually paid for.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_run_id: Option<String>,
    /// The frame the parent recorded the slice under. The child's own ledger is rooted at `"0"`;
    /// this is the *parent's* name for it, and it is the edge in the tree.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_budget_frame: Option<String>,
    /// Nesting depth of this run (`0` for root rooms, incremented per child Way).
    #[serde(default)]
    pub depth: u32,
    pub revision: u32,
    /// `RUNNING` | `SUSPENDED` | `READY_FOR_COMMIT` | `VERIFIED` | `ROLLED_BACK`.
    pub status: String,
    pub steps: IndexMap<StepCoord, StepRecord>,
    pub fields: IndexMap<String, FieldEntry>,
    pub notes_html: IndexMap<String, String>,
    pub pending_commits: Vec<PendingCommit>,
    pub escrow_events: Vec<EscrowEvent>,
    pub revisions: Vec<RevisionSnapshot>,
    /// Authoritative content-addressed workspace file manifest (`rel_path -> bb:sha256/<hex>`).
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub workspace_tree: BTreeMap<String, WorkspaceBlobRef>,
    /// Bounded operation log of workspace promotions, discards, rollbacks, and merges (Slice 22).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub workspace_oplog: Vec<WorkspaceOp>,
}

impl Default for BlackboardDoc {
    fn default() -> Self {
        Self {
            schema_version: CURRENT_SCHEMA_VERSION,
            run_id: String::new(),
            title: String::new(),
            procedure_ref: String::new(),
            goal_ref: None,
            parent_run_id: None,
            parent_budget_frame: None,
            depth: 0,
            revision: 1,
            status: "PENDING".to_string(),
            steps: IndexMap::new(),
            fields: IndexMap::new(),
            notes_html: IndexMap::new(),
            pending_commits: Vec::new(),
            escrow_events: Vec::new(),
            revisions: Vec::new(),
            workspace_tree: BTreeMap::new(),
            workspace_oplog: Vec::new(),
        }
    }
}

impl BlackboardDoc {
    pub fn new(
        run_id: impl Into<String>,
        title: impl Into<String>,
        procedure_ref: impl Into<String>,
        goal_ref: Option<String>,
    ) -> Self {
        Self {
            run_id: run_id.into(),
            title: title.into(),
            procedure_ref: procedure_ref.into(),
            goal_ref,
            ..Self::default()
        }
    }

    /// `(parent run id, parent budget frame)` when this document is a child workflow's.
    pub fn lineage(&self) -> Option<(&str, &str)> {
        match (&self.parent_run_id, &self.parent_budget_frame) {
            (Some(run), Some(frame)) => Some((run.as_str(), frame.as_str())),
            _ => None,
        }
    }

    /// Deterministic SHA-256 hex digest of a JSON value (Slice 31 #5/#7/#9).
    pub fn value_sha256(value: &Value) -> String {
        let bytes = serde_json::to_vec(value).unwrap_or_default();
        let mut h = Sha256::new();
        h.update(&bytes);
        format!("{:x}", h.finalize())
    }

    /// Return `{ key -> output_hash }` for all `read_keys` currently present on the blackboard.
    /// Used for Action Cache keys (Slice 31 #5) and HTTP `If-Range`-style precondition checks (Slice 31 #9 Layer 2).
    pub fn input_commit_hashes(&self, read_keys: &[String]) -> BTreeMap<String, String> {
        let mut out = BTreeMap::new();
        for k in read_keys {
            if let Some(entry) = self.fields.get(k) {
                let hash = entry
                    .output_hash
                    .clone()
                    .unwrap_or_else(|| Self::value_sha256(&entry.value));
                out.insert(k.clone(), hash);
            }
        }
        out
    }

    /// Slice 31 #7 (Step-Level Replay DevTools): snapshot the current blackboard, reset `target_coord`
    /// to `Pending`, and mark every transitive downstream dependent (via `depends_on` or `reads`/`writes`)
    /// as `StepStatus::Stale { invalidated_by_revision }`. Returns all invalidated step coords.
    pub fn invalidate_from_step(&mut self, target_coord: &str, at_ms: u64) -> Vec<String> {
        let target = target_coord.trim();
        let Some(target_key) = self
            .steps
            .keys()
            .find(|k| k.raw_id == target)
            .cloned()
        else {
            return Vec::new();
        };
        self.push_snapshot(format!("replay from step {target}"), at_ms);
        self.revision = self.revision.saturating_add(1);
        let rev = self.revision;

        let mut affected: HashSet<String> = HashSet::new();
        affected.insert(target_key.raw_id.clone());
        let mut dirty_fields: HashSet<String> = self
            .steps
            .get(&target_key)
            .map(|s| s.writes.iter().cloned().collect())
            .unwrap_or_default();

        // Fixed-point transitive closure over both `depends_on` and `reads`/`writes` lineage.
        loop {
            let mut added = false;
            let keys: Vec<StepCoord> = self.steps.keys().cloned().collect();
            for k in keys {
                if affected.contains(&k.raw_id) {
                    continue;
                }
                if let Some(rec) = self.steps.get(&k) {
                    let dep_hit = rec.depends_on.iter().any(|d| affected.contains(&d.raw_id));
                    let read_hit = rec.reads.iter().any(|r| dirty_fields.contains(r));
                    if dep_hit || read_hit {
                        affected.insert(k.raw_id.clone());
                        for w in &rec.writes {
                            dirty_fields.insert(w.clone());
                        }
                        added = true;
                    }
                }
            }
            if !added {
                break;
            }
        }

        let mut invalidated = Vec::new();
        for (coord_key, rec) in &mut self.steps {
            if coord_key.raw_id == target {
                rec.status = StepStatus::Pending;
                rec.fallback_used = false;
                invalidated.push(coord_key.raw_id.clone());
            } else if affected.contains(&coord_key.raw_id) {
                rec.status = StepStatus::Stale {
                    invalidated_by_revision: rev,
                };
                rec.fallback_used = false;
                invalidated.push(coord_key.raw_id.clone());
            }
        }
        invalidated
    }

    /// Slice 31 #7 (Salsa Short-Circuiting): if re-running `coord` produced identical `output_hash`
    /// values compared to `prior_hashes`, restore downstream `Stale` steps back to their prior `Done`
    /// statuses from the snapshot taken before replay. Returns the number of restored steps.
    pub fn short_circuit_if_unchanged(
        &mut self,
        coord: &str,
        prior_hashes: &BTreeMap<String, String>,
    ) -> usize {
        let Some(rec) = self.steps.values().find(|s| s.coord.raw_id == coord) else {
            return 0;
        };
        if rec.writes.is_empty() || prior_hashes.is_empty() {
            return 0;
        }
        let unchanged = rec.writes.iter().all(|w| {
            let cur = self
                .fields
                .get(w)
                .and_then(|e| e.output_hash.as_deref());
            let prev = prior_hashes.get(w).map(String::as_str);
            cur.is_some() && cur == prev
        });
        if !unchanged {
            return 0;
        }
        let Some(snap) = self.revisions.last() else {
            return 0;
        };
        let prior_status: BTreeMap<String, StepStatus> = snap
            .steps
            .iter()
            .map(|s| (s.coord.raw_id.clone(), s.status.clone()))
            .collect();
        let mut restored = 0usize;
        for (k, step_rec) in &mut self.steps {
            if matches!(step_rec.status, StepStatus::Stale { .. }) {
                if let Some(st @ StepStatus::Done { .. }) = prior_status.get(&k.raw_id) {
                    step_rec.status = st.clone();
                    restored += 1;
                }
            }
        }
        restored
    }

    pub fn push_snapshot(&mut self, reason: impl Into<String>, at_ms: u64) {
        self.push_snapshot_with_diff(reason, at_ms, None);
    }

    pub fn push_snapshot_with_diff(
        &mut self,
        reason: impl Into<String>,
        at_ms: u64,
        workspace_diff: Option<WorkspaceCommitDiff>,
    ) {
        let snapshot = RevisionSnapshot {
            revision: self.revision,
            schema_version: self.schema_version,
            at_ms,
            reason: reason.into(),
            steps: self.steps.values().cloned().collect(),
            fields: self
                .fields
                .iter()
                .map(|(k, v)| (k.clone(), bounded_snapshot_field(v)))
                .collect(),
            workspace_tree: self.workspace_tree.clone(),
            workspace_diff,
        };
        self.revisions.push(snapshot);
        if self.revisions.len() > MAX_INLINE_REVISIONS {
            let excess = self.revisions.len() - MAX_INLINE_REVISIONS;
            self.revisions.drain(0..excess);
        }
    }

    /// Append an entry to the bounded workspace operation log.
    pub fn push_oplog(&mut self, op: WorkspaceOp) {
        self.workspace_oplog.push(op);
        if self.workspace_oplog.len() > MAX_WORKSPACE_OPLOG {
            let excess = self.workspace_oplog.len() - MAX_WORKSPACE_OPLOG;
            self.workspace_oplog.drain(0..excess);
        }
    }

    /// Domain-separated canonical Merkle hash over all `workspace_tree` entries visible at
    /// `max_sensitivity` (Slice 22 §3 D.1). Drives O(1) no-op checkout & optimistic CAS.
    pub fn scoped_tree_hash(&self, max_sensitivity: Sensitivity) -> String {
        let mut hasher = Sha256::new();
        hasher.update(b"kell-tree-v1\0");
        for (path, entry) in &self.workspace_tree {
            if entry.sensitivity <= max_sensitivity {
                hasher.update(path.as_bytes());
                hasher.update(b"\0");
                hasher.update(entry.uri.as_bytes());
                hasher.update(b"\0");
                hasher.update(entry.sensitivity.label().as_bytes());
                hasher.update(b"\n");
            }
        }
        hex::encode(hasher.finalize())
    }

    /// Compact Level-0 commit log of the last `limit` revisions for Progressive Disclosure handoffs.
    pub fn recent_commit_log(&self, limit: usize) -> Vec<Value> {
        self.recent_commit_log_scoped(limit, Sensitivity::Private)
    }

    /// IFC-scoped Level-0 commit log: filters `workspace_diff` paths so `Private` paths/stats
    /// never leak into `PublicOnly` steps.
    pub fn recent_commit_log_scoped(
        &self,
        limit: usize,
        max_sensitivity: Sensitivity,
    ) -> Vec<Value> {
        let take = limit.max(1);
        self.revisions
            .iter()
            .rev()
            .take(take)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .map(|snap| {
                let filtered_diff = snap.workspace_diff.as_ref().map(|d| {
                    let is_visible = |p: &String| -> bool {
                        snap.workspace_tree
                            .get(p)
                            .or_else(|| self.workspace_tree.get(p))
                            .map(|e| e.sensitivity <= max_sensitivity)
                            .unwrap_or(max_sensitivity == Sensitivity::Private)
                    };
                    let added: Vec<String> = d.added.iter().filter(|p| is_visible(p)).cloned().collect();
                    let modified: Vec<String> = d.modified.iter().filter(|p| is_visible(p)).cloned().collect();
                    let deleted: Vec<String> = d.deleted.iter().filter(|p| is_visible(p)).cloned().collect();
                    let hid_any = added.len() < d.added.len()
                        || modified.len() < d.modified.len()
                        || deleted.len() < d.deleted.len();
                    WorkspaceCommitDiff {
                        step_coord: d.step_coord.clone(),
                        base_tree_hash: d.base_tree_hash.clone(),
                        new_tree_hash: d.new_tree_hash.clone(),
                        added,
                        modified,
                        deleted,
                        stats: if hid_any { Vec::new() } else { d.stats.clone() },
                    }
                });
                serde_json::json!({
                    "revision": snap.revision,
                    "reason": snap.reason,
                    "diff": filtered_diff,
                })
            })
            .collect()
    }

    /// Return the IFC-scoped `{rel_path -> bb:sha256/<hex>}` manifest visible to a sandbox
    /// whose ceiling is `max_sensitivity` (Slice 21 §3 C.2).
    pub fn scoped_workspace_manifest(&self, max_sensitivity: Sensitivity) -> BTreeMap<String, String> {
        self.workspace_tree
            .iter()
            .filter(|(_, entry)| entry.sensitivity <= max_sensitivity)
            .map(|(path, entry)| (path.clone(), entry.uri.clone()))
            .collect()
    }

    /// Restore the state captured at `revision`. The snapshot itself is kept.
    pub fn rollback_to(&mut self, revision: u32) -> Result<()> {
        let from_rev = self.revision;
        let snapshot = self
            .revisions
            .iter()
            .rev()
            .find(|s| s.revision == revision)
            .cloned()
            .ok_or_else(|| KernelError::InvalidDocument(format!("no snapshot at revision {revision}")))?;
        self.steps = snapshot
            .steps
            .into_iter()
            .map(|record| (record.coord.clone(), record))
            .collect();
        self.fields = snapshot.fields.into_iter().collect();
        self.workspace_tree = snapshot.workspace_tree;
        self.revision = revision;
        self.status = "RUNNING".to_string();
        let tree_hash = self.scoped_tree_hash(Sensitivity::Private);
        self.push_oplog(WorkspaceOp::Rollback {
            from_rev,
            to_rev: revision,
            tree_hash,
            at_ms: 0,
        });
        Ok(())
    }

    /// A human edited `key`: pin it, record who, and invalidate exactly what depended on it.
    pub fn apply_human_edit(&mut self, key: &str, new_value: Value, editor: &str) -> Result<()> {
        self.apply_human_edit_at(key, new_value, editor, 0)
    }

    pub fn apply_human_edit_at(
        &mut self,
        key: &str,
        new_value: Value,
        editor: &str,
        at_ms: u64,
    ) -> Result<()> {
        {
            let entry = self
                .fields
                .get_mut(key)
                .ok_or_else(|| KernelError::UnknownPath(key.to_string()))?;
            entry.value = new_value;
            entry.pinned = true;
            entry.integrity = Integrity::Trusted;
            entry.author = editor.to_string();
        }
        self.revision += 1;
        let revision = self.revision;
        self.push_snapshot(format!("human edit of `{key}` by {editor}"), at_ms);
        self.invalidate_readers(key, revision);
        Ok(())
    }

    /// Apply an edit made against a known revision, refusing it if the run has moved on.
    ///
    /// This is the connection between the document and the blackboard: a canvas shows revision
    /// *n*, a step finishes and the run reaches *n+1*, and the person then saves their edit. The
    /// edit was made against a state that no longer exists — one of its fields may be a value the
    /// run has already replaced — so applying it blind would silently re-pin a stale number. It is
    /// refused instead, and the caller can show the person the current document.
    pub fn apply_human_edit_checked(
        &mut self,
        key: &str,
        new_value: Value,
        editor: &str,
        base_revision: Option<u32>,
        at_ms: u64,
    ) -> Result<()> {
        if let Some(base) = base_revision {
            if base != self.revision {
                return Err(KernelError::StaleEdit {
                    expected: self.revision,
                    actual: base,
                });
            }
        }
        self.apply_human_edit_at(key, new_value, editor, at_ms)
    }

    /// A human edited `key` and said, explicitly, whether it stays pinned.
    ///
    /// Three cases, and the difference between the second and the third is the whole reason this
    /// exists (docs/blinkit/slice02spec.md §3.6):
    ///
    ///   * `None` — the caller did not say, so this is an ordinary edit: pin it, as every edit has
    ///     always pinned, so a step that writes the field next does not overwrite what a person decided;
    ///   * `Some(true)` — pin without changing the value: the value is written back as it already is,
    ///     which re-authors the field to this person and records a revision;
    ///   * `Some(false)` — UNPIN, the value unchanged. After this the next step to write the field
    ///     lands: the person is handing it back to the run.
    ///
    /// An unpin is still an edit, so it still carries `base_revision`, still bumps the revision, and
    /// still invalidates the steps that read the key — they are about to be overwritten by a field
    /// whose value is going to change, and a stale "Done" would claim otherwise.
    pub fn apply_human_edit_pinned(
        &mut self,
        key: &str,
        new_value: Value,
        pinned: Option<bool>,
        editor: &str,
        base_revision: Option<u32>,
        at_ms: u64,
    ) -> Result<()> {
        if let Some(base) = base_revision {
            if base != self.revision {
                return Err(KernelError::StaleEdit {
                    expected: self.revision,
                    actual: base,
                });
            }
        }
        if pinned != Some(false) {
            if pinned == Some(true) {
                // Pinning without an edit: the value the document holds is the value the person means.
                let current = self
                    .fields
                    .get(key)
                    .ok_or_else(|| KernelError::UnknownPath(key.to_string()))?
                    .value
                    .clone();
                return self.apply_human_edit_at(key, current, editor, at_ms);
            }
            return self.apply_human_edit_at(key, new_value, editor, at_ms);
        }
        {
            let entry = self
                .fields
                .get_mut(key)
                .ok_or_else(|| KernelError::UnknownPath(key.to_string()))?;
            // `Value::Null` from the caller means "I am not editing the value, only the flag": an
            // unpin that silently blanked the field would be the worst possible reading of it.
            if !new_value.is_null() {
                entry.value = new_value;
            }
            entry.pinned = false;
            entry.author = editor.to_string();
        }
        self.revision += 1;
        let revision = self.revision;
        self.push_snapshot(format!("{editor} unpinned `{key}`"), at_ms);
        self.invalidate_readers(key, revision);
        Ok(())
    }

    /// Mark every `Done` step that read `key` — or read a field such a step wrote — stale.
    ///
    /// Transitive on purpose: editing the invoice id invalidates the totals *and* the summary
    /// built from them, and nothing else.
    fn invalidate_readers(&mut self, key: &str, revision: u32) {
        let mut frontier: Vec<String> = vec![key.to_string()];
        let mut seen: HashSet<String> = HashSet::new();

        while let Some(current) = frontier.pop() {
            if !seen.insert(current.clone()) {
                continue;
            }
            let coords: Vec<StepCoord> = self.steps.keys().cloned().collect();
            for coord in coords {
                let record = match self.steps.get(&coord) {
                    Some(r) => r,
                    None => continue,
                };
                if !record.reads.contains(&current) {
                    continue;
                }
                let already_stale = matches!(record.status, StepStatus::Stale { .. });
                let done = matches!(record.status, StepStatus::Done { .. });
                if !already_stale && !done {
                    continue;
                }
                let writes = record.writes.clone();
                if done {
                    let record = self.steps.get_mut(&coord).expect("checked above");
                    record.status = StepStatus::Stale {
                        invalidated_by_revision: revision,
                    };
                }
                frontier.extend(writes);
            }
        }
    }

    /// Take a person's edited `workspace.html` and fold its changed fields back in.
    ///
    /// Only fields whose value actually changed are applied; everything else in the document is
    /// the run's own record and is not trusted from the paste.
    pub fn sync_from_edited_html(&mut self, edited_html: &str) -> Result<Vec<String>> {
        let edited = Self::from_html(edited_html)?;
        self.apply_edited_document(&edited)
    }

    /// Fold an edited `workspace.html` back in, but only if it is still the same run at the same
    /// revision.
    ///
    /// This is the other half of [`Self::apply_human_edit_checked`], for the case where the whole
    /// document came back rather than one field: the canvas is the blackboard, and a document from
    /// a revision the run has left behind is not an edit — it is a copy of history.
    pub fn sync_from_workspace_html(&mut self, edited_html: &str) -> Result<Vec<String>> {
        let edited = Self::from_html(edited_html)?;
        if edited.run_id != self.run_id {
            return Err(KernelError::InvalidDocument(format!(
                "that document belongs to run `{}`, not `{}`",
                edited.run_id, self.run_id
            )));
        }
        if edited.revision != self.revision {
            return Err(KernelError::StaleEdit {
                expected: self.revision,
                actual: edited.revision,
            });
        }
        self.apply_edited_document(&edited)
    }

    fn apply_edited_document(&mut self, edited: &BlackboardDoc) -> Result<Vec<String>> {
        let mut changed = Vec::new();
        for (key, field) in &edited.fields {
            let differs = self
                .fields
                .get(key)
                .map(|current| current.value != field.value)
                .unwrap_or(true);
            if differs {
                changed.push(key.clone());
            }
        }
        for key in &changed {
            let value = edited.fields[key].value.clone();
            self.apply_human_edit(key, value, "human:html-edit")?;
        }
        Ok(changed)
    }

    /// The blackboard as data, for a client that renders it rather than reloads it.
    ///
    /// `workspace.html` is the document a person edits; this is the same state in the shape a
    /// canvas script can diff. Both come from this struct, so a page that patches its DOM from
    /// here and a page that reloads the HTML cannot disagree.
    pub fn snapshot_json(&self) -> Value {
        let steps: Vec<Value> = self
            .steps
            .values()
            .map(|record| {
                serde_json::json!({
                    "coord": record.coord.raw_id,
                    "label": record.label,
                    "status": record.status.tag(),
                    "depends_on": record.depends_on.iter().map(|c| c.raw_id.clone()).collect::<Vec<_>>(),
                    "reads": record.reads,
                    "writes": record.writes,
                    "fallback_used": record.fallback_used,
                    "detail": step_detail(&record.status),
                })
            })
            .collect();
        let fields: serde_json::Map<String, Value> = self
            .fields
            .iter()
            .map(|(key, field)| {
                (
                    key.clone(),
                    serde_json::json!({
                        "value": field.value,
                        "display": display_value(&field.value),
                        "label": field.label,
                        "section": field.section,
                        "sensitivity": field.sensitivity.label(),
                        "integrity": field.integrity,
                        "author": field.author,
                        "pinned": field.pinned,
                    }),
                )
            })
            .collect();
        let revisions: Vec<Value> = self
            .revisions
            .iter()
            .map(|snap| {
                let snap_fields: serde_json::Map<String, Value> = snap
                    .fields
                    .iter()
                    .map(|(k, f)| {
                        (
                            k.clone(),
                            serde_json::json!({
                                "value": f.value,
                                "display": display_value(&f.value),
                                "label": f.label,
                                "section": f.section,
                                "sensitivity": f.sensitivity.label(),
                                "integrity": f.integrity,
                                "author": f.author,
                                "pinned": f.pinned,
                            }),
                        )
                    })
                    .collect();
                let snap_steps: Vec<Value> = snap
                    .steps
                    .iter()
                    .map(|r| {
                        serde_json::json!({
                            "coord": r.coord.raw_id,
                            "label": r.label,
                            "status": r.status.tag(),
                        })
                    })
                    .collect();
                serde_json::json!({
                    "revision": snap.revision,
                    "at_ms": snap.at_ms,
                    "reason": snap.reason,
                    "workspace_diff": snap.workspace_diff,
                    "workspace_tree": snap.workspace_tree,
                    "fields": Value::Object(snap_fields),
                    "steps": snap_steps,
                })
            })
            .collect();
        serde_json::json!({
            "run_id": self.run_id,
            "title": self.title,
            "procedure_ref": self.procedure_ref,
            "goal_ref": self.goal_ref,
            "parent_run_id": self.parent_run_id,
            "parent_budget_frame": self.parent_budget_frame,
            "revision": self.revision,
            "status": self.status,
            "steps": steps,
            "fields": Value::Object(fields),
            "workspace_tree": self.workspace_tree,
            "revisions": revisions,
            "workspace_oplog": self.workspace_oplog,
            "pending_commits": self.pending_commits.len(),
            "escrow": {
                "locked_inr": crate::escrow::locked_inr(self),
                "settled_inr": crate::escrow::settled_inr(self),
                "refunded_inr": crate::escrow::refunded_inr(self),
                "available_inr": crate::escrow::available_inr(self, crate::escrow::ROOT_FRAME),
            },
        })
    }

    /// The document a reader is allowed to see: an allowlist of keys, with `Private` masked.
    pub fn render_scoped_view(&self, allowlist_keys: &[String], mask_private: bool) -> Self {
        let mut view = self.clone();
        view.fields.retain(|key, _| allowlist_keys.iter().any(|k| k == key));
        if mask_private {
            for field in view.fields.values_mut() {
                if field.sensitivity == Sensitivity::Private {
                    field.value = Value::String("[REDACTED]".to_string());
                }
            }
            view.workspace_tree
                .retain(|_, entry| entry.sensitivity != Sensitivity::Private);
            for snap in view.revisions.iter_mut() {
                snap.fields
                    .retain(|(key, _)| allowlist_keys.iter().any(|k| k == key));
                for (_, field) in snap.fields.iter_mut() {
                    if field.sensitivity == Sensitivity::Private {
                        field.value = Value::String("[REDACTED]".to_string());
                    }
                }
                let private_paths: std::collections::BTreeSet<String> = snap
                    .workspace_tree
                    .iter()
                    .filter(|(_, e)| e.sensitivity == Sensitivity::Private)
                    .map(|(p, _)| p.clone())
                    .collect();
                snap.workspace_tree
                    .retain(|_, entry| entry.sensitivity != Sensitivity::Private);
                if let Some(diff) = snap.workspace_diff.as_mut() {
                    let before = diff.added.len() + diff.modified.len() + diff.deleted.len();
                    diff.added.retain(|p| !private_paths.contains(p));
                    diff.modified.retain(|p| !private_paths.contains(p));
                    diff.deleted.retain(|p| !private_paths.contains(p));
                    if diff.added.len() + diff.modified.len() + diff.deleted.len() < before {
                        diff.stats.clear();
                    }
                }
            }
            view.workspace_oplog.clear();
        }
        view
    }

    /// A copy that is safe to attach to a bug report, a fixture or a shadow-replay suite.
    ///
    /// Three things leak a private value out of a `workspace.html`, and all three are handled here:
    ///
    /// * the `<data>` fields themselves — replaced with a placeholder of the same JSON type, so the
    ///   document still parses and still shows that the field was `PRIVATE`;
    /// * the revision snapshots in the ledger, which hold whole copies of the field table;
    /// * the pending-commit queue, whose payloads are the projected step outputs — the exact bytes a
    ///   commit was about to send. It is cleared rather than redacted, because a half-redacted
    ///   commit is not something a host should ever replay.
    ///
    /// Operator notes are cleared too: they are free text, so there is no way to know whether one
    /// quotes an invoice. The pin flag is dropped from a redacted field so a repro cannot silently
    /// pin a placeholder over a real value.
    pub fn redacted_for_repro(&self) -> Self {
        let mut out = self.clone();
        for field in out.fields.values_mut() {
            redact_field(field);
        }
        out.workspace_tree
            .retain(|_, entry| entry.sensitivity != Sensitivity::Private);
        for snapshot in out.revisions.iter_mut() {
            for (_, field) in snapshot.fields.iter_mut() {
                redact_field(field);
            }
            let private_paths: std::collections::BTreeSet<String> = snapshot
                .workspace_tree
                .iter()
                .filter(|(_, e)| e.sensitivity == Sensitivity::Private)
                .map(|(p, _)| p.clone())
                .collect();
            snapshot
                .workspace_tree
                .retain(|_, entry| entry.sensitivity != Sensitivity::Private);
            if let Some(diff) = snapshot.workspace_diff.as_mut() {
                let before = diff.added.len() + diff.modified.len() + diff.deleted.len();
                diff.added.retain(|p| !private_paths.contains(p));
                diff.modified.retain(|p| !private_paths.contains(p));
                diff.deleted.retain(|p| !private_paths.contains(p));
                if diff.added.len() + diff.modified.len() + diff.deleted.len() < before {
                    diff.stats.clear();
                }
            }
        }
        out.workspace_oplog.clear();
        out.pending_commits.clear();
        out.notes_html.clear();
        out
    }

    // ------------------------------------------------------------------ codec

    pub fn to_html(&self) -> String {
        let mut out = String::with_capacity(4096);
        out.push_str("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\" />\n");
        out.push_str(&format!("<title>{}</title>\n", escape(&self.title)));
        out.push_str(&meta("htn-run-id", &self.run_id));
        out.push_str(&meta("htn-procedure", &self.procedure_ref));
        if let Some(goal) = &self.goal_ref {
            out.push_str(&meta("htn-goal", goal));
        }
        out.push_str(&meta("htn-title", &self.title));
        out.push_str(&meta("htn-revision", &self.revision.to_string()));
        out.push_str(&meta("htn-status", &self.status));
        if let Some(parent) = &self.parent_run_id {
            out.push_str(&meta("htn-parent-run-id", parent));
        }
        if let Some(frame) = &self.parent_budget_frame {
            out.push_str(&meta("htn-parent-budget-frame", frame));
        }
        if self.depth > 0 {
            out.push_str(&meta("htn-depth", &self.depth.to_string()));
        }
        out.push_str("</head>\n<body>\n<main id=\"workspace\">\n");

        out.push_str("<section id=\"execution-status\">\n<table>\n");
        out.push_str("<thead><tr><th>Step</th><th>Label</th><th>Status</th></tr></thead>\n<tbody>\n");
        for record in self.steps.values() {
            out.push_str(&render_step_row(record));
        }
        out.push_str("</tbody>\n</table>\n</section>\n");

        out.push_str("<section id=\"blackboard-fields\">\n<dl>\n");
        for (key, field) in &self.fields {
            out.push_str(&render_field(key, field));
        }
        out.push_str("</dl>\n</section>\n");

        #[derive(Serialize)]
        struct Ledger<'a> {
            pending_commits: &'a [PendingCommit],
            escrow_events: &'a [EscrowEvent],
            revisions: &'a [RevisionSnapshot],
            notes_html: &'a IndexMap<String, String>,
            #[serde(skip_serializing_if = "BTreeMap::is_empty")]
            workspace_tree: &'a BTreeMap<String, WorkspaceBlobRef>,
            #[serde(skip_serializing_if = "slice_is_empty")]
            workspace_oplog: &'a [WorkspaceOp],
        }
        fn slice_is_empty<T>(s: &&[T]) -> bool {
            s.is_empty()
        }
        let ledger = Ledger {
            pending_commits: &self.pending_commits,
            escrow_events: &self.escrow_events,
            revisions: &self.revisions,
            notes_html: &self.notes_html,
            workspace_tree: &self.workspace_tree,
            workspace_oplog: &self.workspace_oplog,
        };
        let json = serde_json::to_string(&ledger).unwrap_or_else(|_| {
            serde_json::json!({
                "pending_commits": self.pending_commits,
                "escrow_events": self.escrow_events,
                "revisions": [],
                "notes_html": {},
            })
            .to_string()
        });
        out.push_str(&format!(
            "<script type=\"application/json\" id=\"htn-ledger\">{}</script>\n",
            escape_json_for_html_script(&json)
        ));

        out.push_str("</main>\n</body>\n</html>\n");
        out
    }

    pub fn from_html(html: &str) -> Result<Self> {
        let mut reader = quick_xml::Reader::from_str(html);
        reader.config_mut().trim_text(false);

        let mut doc = BlackboardDoc::default();
        let mut have_run_id = false;
        let mut in_ledger = false;
        let mut ledger_text = String::new();
        let mut open_field: Option<(String, FieldEntry)> = None;

        loop {
            match reader.read_event() {
                Ok(Event::Eof) => break,
                Ok(ev @ Event::Start(_)) | Ok(ev @ Event::Empty(_)) => {
                    let is_empty = matches!(&ev, Event::Empty(_));
                    let event = match ev {
                        Event::Start(e) | Event::Empty(e) => e,
                        _ => unreachable!(),
                    };
                    match event.name().as_ref() {
                        b"meta" => {
                            let attrs = attributes(&event)?;
                            if let (Some(name), Some(content)) = (attr(&attrs, "name"), attr(&attrs, "content")) {
                                match name.as_str() {
                                    "htn-run-id" => {
                                        doc.run_id = content;
                                        have_run_id = true;
                                    }
                                    "htn-procedure" => doc.procedure_ref = content,
                                    "htn-goal" => doc.goal_ref = Some(content),
                                    "htn-title" => doc.title = content,
                                    "htn-revision" => {
                                        doc.revision = content.parse().unwrap_or(1);
                                    }
                                    "htn-status" => doc.status = content,
                                    "htn-parent-run-id" => doc.parent_run_id = Some(content),
                                    "htn-parent-budget-frame" => {
                                        doc.parent_budget_frame = Some(content)
                                    }
                                    "htn-depth" => {
                                        doc.depth = content.parse::<u32>().unwrap_or(0);
                                    }
                                    _ => {}
                                }
                            }
                        }
                        b"tr" => {
                            let attrs = attributes(&event)?;
                            // The header row has no step; only rows with a coordinate are state.
                            if attr(&attrs, "data-step").is_some() {
                                let record = record_from_row(&attrs)?;
                                doc.steps.insert(record.coord.clone(), record);
                            }
                        }
                        b"data" => {
                            let attrs = attributes(&event)?;
                            let (key, field) = field_from_attrs(&attrs)?;
                            if is_empty {
                                doc.fields.insert(key, field);
                            } else {
                                open_field = Some((key, field));
                            }
                        }
                        b"script" => {
                            let attrs = attributes(&event)?;
                            if attr(&attrs, "id").as_deref() == Some("htn-ledger") {
                                in_ledger = true;
                                ledger_text.clear();
                            }
                        }
                        _ => {}
                    }
                }
                Ok(Event::Text(text)) => {
                    let value = text
                        .unescape()
                        .map_err(|e| KernelError::Html(e.to_string()))?
                        .into_owned();
                    if in_ledger {
                        ledger_text.push_str(&value);
                    }
                }
                Ok(Event::End(event)) => match event.name().as_ref() {
                    b"data" => {
                        if let Some((key, field)) = open_field.take() {
                            doc.fields.insert(key, field);
                        }
                    }
                    b"script" => in_ledger = false,
                    _ => {}
                },
                Ok(_) => {}
                Err(e) => return Err(KernelError::Html(e.to_string())),
            }
        }

        if !have_run_id {
            return Err(KernelError::Html(
                "no `<meta name=\"htn-run-id\">`: this is not a workspace.html".into(),
            ));
        }

        if !ledger_text.trim().is_empty() {
            #[derive(Deserialize)]
            #[serde(default)]
            struct Ledger {
                pending_commits: Vec<PendingCommit>,
                escrow_events: Vec<EscrowEvent>,
                revisions: Vec<RevisionSnapshot>,
                notes_html: IndexMap<String, String>,
                #[serde(default)]
                workspace_tree: BTreeMap<String, WorkspaceBlobRef>,
                #[serde(default)]
                workspace_oplog: Vec<WorkspaceOp>,
            }
            impl Default for Ledger {
                fn default() -> Self {
                    Self {
                        pending_commits: Vec::new(),
                        escrow_events: Vec::new(),
                        revisions: Vec::new(),
                        notes_html: IndexMap::new(),
                        workspace_tree: BTreeMap::new(),
                        workspace_oplog: Vec::new(),
                    }
                }
            }
            let ledger: Ledger = serde_json::from_str(&ledger_text)
                .map_err(|e| KernelError::Html(format!("htn-ledger: {e}")))?;
            doc.pending_commits = ledger.pending_commits;
            doc.escrow_events = ledger.escrow_events;
            doc.revisions = ledger.revisions;
            doc.notes_html = ledger.notes_html;
            doc.workspace_tree = ledger.workspace_tree;
            doc.workspace_oplog = ledger.workspace_oplog;
        }

        Ok(doc)
    }
}

// ---------------------------------------------------------------- html pieces

fn meta(name: &str, content: &str) -> String {
    // Self-closing: quick-xml is an XML parser, and `<meta>` without a close is an error there.
    format!(
        "<meta name=\"{}\" content=\"{}\" />\n",
        escape(name),
        escape(content)
    )
}

fn render_step_row(record: &StepRecord) -> String {
    let mut row = format!(
        "<tr data-step=\"{}\" data-label=\"{}\" data-status=\"{}\"",
        escape(&record.coord.raw_id),
        escape(&record.label),
        record.status.tag()
    );
    if !record.depends_on.is_empty() {
        row.push_str(&format!(
            " data-depends-on=\"{}\"",
            escape(&join_coords(&record.depends_on))
        ));
    }
    if !record.reads.is_empty() {
        row.push_str(&format!(" data-reads=\"{}\"", escape(&record.reads.join(","))));
    }
    if !record.writes.is_empty() {
        row.push_str(&format!(" data-writes=\"{}\"", escape(&record.writes.join(","))));
    }
    if record.fallback_used {
        row.push_str(" data-fallback-used=\"true\"");
    }
    match &record.status {
        StepStatus::Running {
            task_handle,
            poll_url,
            started_at_ms,
        } => {
            if let Some(handle) = task_handle {
                row.push_str(&format!(" data-task-handle=\"{}\"", escape(handle)));
            }
            if let Some(url) = poll_url {
                row.push_str(&format!(" data-poll-url=\"{}\"", escape(url)));
            }
            row.push_str(&format!(" data-started-at=\"{started_at_ms}\""));
        }
        StepStatus::Suspended {
            callback_id,
            expires_at_ms,
        } => {
            row.push_str(&format!(" data-callback-id=\"{}\"", escape(callback_id)));
            if let Some(expires) = expires_at_ms {
                row.push_str(&format!(" data-expires-at=\"{expires}\""));
            }
        }
        StepStatus::Done {
            completed_at_ms,
            actual_cost_inr,
        } => {
            row.push_str(&format!(" data-completed-at=\"{completed_at_ms}\""));
            row.push_str(&format!(
                " data-actual-cost=\"{}\"",
                serde_json::Number::from_f64(*actual_cost_inr)
                    .map(|n| n.to_string())
                    .unwrap_or_else(|| "0".to_string())
            ));
        }
        StepStatus::Stale {
            invalidated_by_revision,
        } => {
            row.push_str(&format!(
                " data-invalidated-by=\"{invalidated_by_revision}\""
            ));
        }
        StepStatus::Skipped { reason } => {
            row.push_str(&format!(" data-reason=\"{}\"", escape(reason)));
        }
        StepStatus::Failed {
            error_code,
            message,
        } => {
            row.push_str(&format!(" data-error-code=\"{}\"", escape(error_code)));
            row.push_str(&format!(" data-message=\"{}\"", escape(message)));
        }
        StepStatus::Pending | StepStatus::RolledBack => {}
    }
    row.push_str("></tr>\n");
    row
}

fn render_field(key: &str, field: &FieldEntry) -> String {
    let (raw, type_name) = encode_value(&field.value);
    let integrity = match field.integrity {
        Integrity::Trusted => "TRUSTED",
        Integrity::Untrusted => "UNTRUSTED",
    };
    let mut extra = String::new();
    if let Some(mt) = &field.media_type {
        extra.push_str(&format!(" data-media-type=\"{}\"", escape(mt)));
    }
    if let Some(orig) = &field.origin {
        extra.push_str(&format!(" data-origin=\"{}\"", escape(orig)));
    }
    if field.partial {
        extra.push_str(" data-partial=\"true\"");
    }
    if let Some(oh) = &field.output_hash {
        extra.push_str(&format!(" data-output-hash=\"{}\"", escape(oh)));
    }
    format!(
        "<data value=\"{}\" data-key=\"{}\" data-label=\"{}\" data-section=\"{}\" data-type=\"{}\" data-sensitivity=\"{}\" data-integrity=\"{}\" data-author=\"{}\" data-pinned=\"{}\"{}>{}</data>\n",
        escape(&raw),
        escape(key),
        escape(&field.label),
        escape(&field.section),
        type_name,
        field.sensitivity.label(),
        integrity,
        escape(&field.author),
        if field.pinned { "true" } else { "false" },
        extra,
        escape(&display_value(&field.value))
    )
}

/// Scalars keep their literal text; containers become JSON. `data-type` makes it unambiguous.
fn encode_value(value: &Value) -> (String, &'static str) {
    match value {
        Value::String(s) => (s.clone(), "string"),
        Value::Bool(b) => (b.to_string(), "boolean"),
        Value::Number(n) => (n.to_string(), "number"),
        Value::Null => ("null".to_string(), "json"),
        other => (
            serde_json::to_string(other).unwrap_or_else(|_| "null".to_string()),
            "json",
        ),
    }
}

fn decode_value(raw: &str, type_name: &str) -> Value {
    match type_name {
        "string" => Value::String(raw.to_string()),
        "boolean" => Value::Bool(raw == "true"),
        "number" => serde_json::from_str(raw).unwrap_or(Value::Null),
        _ => serde_json::from_str(raw).unwrap_or_else(|_| Value::String(raw.to_string())),
    }
}

fn display_value(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        Value::Bool(b) => b.to_string(),
        Value::Number(n) => n.to_string(),
        other => serde_json::to_string(other).unwrap_or_default(),
    }
}

fn join_coords(coords: &[StepCoord]) -> String {
    coords
        .iter()
        .map(|c| c.raw_id.clone())
        .collect::<Vec<_>>()
        .join(",")
}

/// The fields of a status that are worth showing next to it, as data.
fn step_detail(status: &StepStatus) -> Value {
    match status {
        StepStatus::Pending | StepStatus::RolledBack => Value::Object(Default::default()),
        StepStatus::Running {
            task_handle,
            poll_url,
            started_at_ms,
        } => serde_json::json!({
            "task_handle": task_handle,
            "poll_url": poll_url,
            "started_at_ms": started_at_ms,
        }),
        StepStatus::Suspended {
            callback_id,
            expires_at_ms,
        } => serde_json::json!({
            "callback_id": callback_id,
            "expires_at_ms": expires_at_ms,
        }),
        StepStatus::Done {
            completed_at_ms,
            actual_cost_inr,
        } => serde_json::json!({
            "completed_at_ms": completed_at_ms,
            "actual_cost_inr": actual_cost_inr,
        }),
        StepStatus::Stale {
            invalidated_by_revision,
        } => serde_json::json!({ "invalidated_by_revision": invalidated_by_revision }),
        StepStatus::Skipped { reason } => serde_json::json!({ "reason": reason }),
        StepStatus::Failed {
            error_code,
            message,
        } => serde_json::json!({ "error_code": error_code, "message": message }),
    }
}

fn attributes(event: &quick_xml::events::BytesStart<'_>) -> Result<Vec<(String, String)>> {
    let mut out = Vec::new();
    for attribute in event.attributes() {
        let attribute = attribute.map_err(|e| KernelError::Html(e.to_string()))?;
        let key = String::from_utf8_lossy(attribute.key.as_ref()).to_string();
        let value = attribute
            .unescape_value()
            .map_err(|e| KernelError::Html(e.to_string()))?
            .into_owned();
        out.push((key, value));
    }
    Ok(out)
}

fn attr(attrs: &[(String, String)], key: &str) -> Option<String> {
    attrs
        .iter()
        .find(|(k, _)| k == key)
        .map(|(_, v)| v.clone())
        .filter(|v| !v.is_empty())
}

fn record_from_row(attrs: &[(String, String)]) -> Result<StepRecord> {
    let raw = attr(attrs, "data-step")
        .ok_or_else(|| KernelError::Html("a <tr> has no data-step".into()))?;
    let coord = StepCoord::parse(&raw)?;
    let label = attr(attrs, "data-label").unwrap_or_default();
    let tag = attr(attrs, "data-status").unwrap_or_else(|| "PENDING".to_string());

    let status = match tag.as_str() {
        "RUNNING" => StepStatus::Running {
            task_handle: attr(attrs, "data-task-handle"),
            poll_url: attr(attrs, "data-poll-url"),
            started_at_ms: attr(attrs, "data-started-at")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0),
        },
        "SUSPENDED" => StepStatus::Suspended {
            callback_id: attr(attrs, "data-callback-id").unwrap_or_default(),
            expires_at_ms: attr(attrs, "data-expires-at").and_then(|s| s.parse().ok()),
        },
        "DONE" => StepStatus::Done {
            completed_at_ms: attr(attrs, "data-completed-at")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0),
            actual_cost_inr: attr(attrs, "data-actual-cost")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0.0),
        },
        "STALE" => StepStatus::Stale {
            invalidated_by_revision: attr(attrs, "data-invalidated-by")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0),
        },
        "SKIPPED" => StepStatus::Skipped {
            reason: attr(attrs, "data-reason").unwrap_or_default(),
        },
        "FAILED" => StepStatus::Failed {
            error_code: attr(attrs, "data-error-code").unwrap_or_default(),
            message: attr(attrs, "data-message").unwrap_or_default(),
        },
        "ROLLED_BACK" => StepStatus::RolledBack,
        _ => StepStatus::Pending,
    };

    let depends_on = attr(attrs, "data-depends-on")
        .map(|text| {
            text.split(',')
                .filter(|part| !part.trim().is_empty())
                .map(|part| StepCoord::parse(part.trim()))
                .collect::<Result<Vec<_>>>()
        })
        .transpose()?
        .unwrap_or_default();

    let reads = attr(attrs, "data-reads")
        .map(|text| text.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect())
        .unwrap_or_default();
    let writes = attr(attrs, "data-writes")
        .map(|text| text.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect())
        .unwrap_or_default();

    Ok(StepRecord {
        coord,
        label,
        status,
        depends_on,
        reads,
        writes,
        fallback_used: attr(attrs, "data-fallback-used").as_deref() == Some("true"),
    })
}

fn field_from_attrs(attrs: &[(String, String)]) -> Result<(String, FieldEntry)> {
    let key = attr(attrs, "data-key")
        .ok_or_else(|| KernelError::Html("a <data> has no data-key".into()))?;
    let type_name = attr(attrs, "data-type").unwrap_or_else(|| "json".to_string());
    // The format calls this attribute `value` (not `data-value`); an empty string is a real value,
    // so it is read raw rather than through `attr`, which filters empties.
    let raw = attrs
        .iter()
        .find(|(k, _)| k == "value")
        .map(|(_, v)| v.clone())
        .unwrap_or_default();
    let sensitivity = attr(attrs, "data-sensitivity")
        .as_deref()
        .and_then(Sensitivity::parse)
        .unwrap_or_default();
    let integrity = match attr(attrs, "data-integrity").as_deref() {
        Some(v) if v.eq_ignore_ascii_case("UNTRUSTED") => Integrity::Untrusted,
        _ => Integrity::Trusted,
    };
    let field = FieldEntry {
        value: decode_value(&raw, &type_name),
        label: attr(attrs, "data-label").unwrap_or_default(),
        section: attr(attrs, "data-section").unwrap_or_default(),
        sensitivity,
        integrity,
        author: attr(attrs, "data-author").unwrap_or_default(),
        pinned: attr(attrs, "data-pinned").as_deref() == Some("true"),
        media_type: attr(attrs, "data-media-type"),
        origin: attr(attrs, "data-origin"),
        partial: attr(attrs, "data-partial").as_deref() == Some("true"),
        output_hash: attr(attrs, "data-output-hash"),
    };
    Ok((key, field))
}

fn escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            // XML normalises a literal newline or tab inside an attribute to a space, which
            // would make the codec lossy for a multi-line value. Numeric references survive.
            '\n' => out.push_str("&#10;"),
            '\r' => out.push_str("&#13;"),
            '\t' => out.push_str("&#9;"),
            other => out.push(other),
        }
    }
    out
}

/// `vendor_gstin` -> `Vendor gstin`. The one label rule used everywhere a key is shown.
pub fn humanise_key(key: &str) -> String {
    let spaced = key.replace(['_', '-'], " ");
    let mut chars = spaced.chars();
    match chars.next() {
        Some(first) => format!("{}{}", first.to_uppercase(), chars.as_str().to_lowercase()),
        None => String::new(),
    }
}

/// Replace a `Private` field's value with a placeholder that keeps its JSON type.
///
/// A type-preserving placeholder matters: the exported document has to survive `from_html`, and a
/// string where the workflow expects a number would turn a repro into a parse error instead of a
/// reproduction.
fn redact_field(field: &mut FieldEntry) {
    if field.sensitivity != Sensitivity::Private {
        return;
    }
    field.value = match &field.value {
        Value::Null => Value::Null,
        Value::Bool(_) => Value::Bool(false),
        Value::Number(_) => Value::Number(serde_json::Number::from(0)),
        Value::String(_) => Value::String("[REDACTED]".to_string()),
        Value::Array(_) => Value::Array(Vec::new()),
        Value::Object(_) => Value::Object(serde_json::Map::new()),
    };
    field.pinned = false;
    field.author = "redacted".to_string();
}
