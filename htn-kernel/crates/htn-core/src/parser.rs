//! Unified hypertext parser for `.procedure.md` and `.goal.md`.
//!
//! The two document kinds share one shape — YAML frontmatter, `## Inputs`, `## Sanitizers`, and a
//! list of steps — and they share one [`Step`] struct and one parser. There is deliberately no
//! `Done when:` sub-language: a verification step is an ordinary step whose `assert:` must hold,
//! or whose URL is a `.wasm` sanitizer or `htn://human`. A `.goal.md` keeps its verification
//! steps under `## Verify`; a standalone `.procedure.md` keeps them at the end of `## Steps`.
//!
//! ## Six filenames, two kinds
//!
//! A procedure may be published as `x.procedure.md`, as the bare `procedure.md`, or as `x.proce`;
//! a goal as `x.goal.md`, `goal.md`, or `x.goal`. [`classify_path`] is the one function that
//! decides, and [`parse_for_path`] is the entry point that uses it. The grammar is identical, so
//! the only thing a filename can change is which list of steps the document must have — and a
//! filename that contradicts `htn_type:` is refused rather than silently preferred.
//!
//! ## Coordinates and the fork-join DAG
//!
//! Steps are numbered hierarchically: `1.`, `1.1.`, `2a.`, `2a.1.`, `2b.`. Listing order is the
//! execution order; the coordinate is what turns that order into a graph:
//!
//! 1. A child depends on its nearest existing ancestor (`1.1` depends on `1`; `2a.1` on `2a`).
//! 2. A step depends on the previous step in its own branch chain (`1.2` on `1.1`, `2a.2` on `2a.1`).
//! 3. Sibling lettered branches (`2a`, `2b`) have no edge between them: they run concurrently.
//! 4. The next step after a branched group joins on every *terminal leaf* of the group — the
//!    members nothing else in the group depends on — so `3.` waits for `2a.2` and `2b`, not `2a.1`.
//!
//! An explicit `after: [2a.1, 2b]` replaces the derived edges; it is the author's override, and
//! being explicit is the whole point of writing it.
//!
//! ## Security in the parser
//!
//! A URL containing `{{`, `}}` or `$.` is refused. A templated URL is a covert exfiltration
//! channel — it can smuggle a field into a request line without any step declaring that it read
//! it — so the parser will not accept one, and there is no runtime option to turn that off.

use std::collections::HashSet;
use std::fmt;

use indexmap::IndexMap;
use serde::{Deserialize, Serialize};

use crate::projection;
use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

// ---------------------------------------------------------------- coordinates

/// One dot-separated part of a step coordinate: a number, optionally followed by a branch letter.
#[derive(Clone, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, PartialOrd, Ord)]
pub struct CoordSegment {
    pub index: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub branch: Option<char>,
}

impl CoordSegment {
    pub fn new(index: u32, branch: Option<char>) -> Self {
        Self { index, branch }
    }

    fn render(&self) -> String {
        match self.branch {
            Some(b) => format!("{}{}", self.index, b),
            None => self.index.to_string(),
        }
    }
}

impl fmt::Display for CoordSegment {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.render())
    }
}

/// A step's place in the document, e.g. `1`, `1.1`, `2a`, `2a.1`, `2b`, or `verify.1`.
///
/// `namespace` exists for the one case the numeric grammar cannot express: verification steps
/// appended from a goal are renumbered `verify.1`, `verify.2`, and they must not collide with a
/// procedure step numbered `1`. The segments stay numeric so depth and prefix logic keep working.
#[derive(Clone, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, PartialOrd, Ord)]
pub struct StepCoord {
    pub raw_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub namespace: Option<String>,
    pub segments: Vec<CoordSegment>,
}

impl StepCoord {
    /// Parse `2a.1` (or `verify.1`) into segments.
    pub fn parse(raw: &str) -> Result<Self> {
        let raw = raw.trim().trim_end_matches('.');
        if raw.is_empty() {
            return Err(KernelError::InvalidCoord("<empty>".into()));
        }
        let parts: Vec<&str> = raw.split('.').collect();
        let mut namespace = None;
        let mut start = 0;
        if !parts[0]
            .chars()
            .next()
            .map(|c| c.is_ascii_digit())
            .unwrap_or(false)
        {
            namespace = Some(parts[0].to_ascii_lowercase());
            start = 1;
        }
        if start >= parts.len() {
            return Err(KernelError::InvalidCoord(raw.to_string()));
        }
        let mut segments = Vec::with_capacity(parts.len() - start);
        for part in &parts[start..] {
            segments.push(parse_segment(part).map_err(|_| KernelError::InvalidCoord(raw.to_string()))?);
        }
        Ok(Self {
            raw_id: Self::render(&namespace, &segments),
            namespace,
            segments,
        })
    }

    pub fn from_segments(namespace: Option<String>, segments: Vec<CoordSegment>) -> Self {
        Self {
            raw_id: Self::render(&namespace, &segments),
            namespace,
            segments,
        }
    }

    fn render(namespace: &Option<String>, segments: &[CoordSegment]) -> String {
        let mut parts: Vec<String> = Vec::with_capacity(segments.len() + 1);
        if let Some(ns) = namespace {
            parts.push(ns.clone());
        }
        parts.extend(segments.iter().map(|s| s.render()));
        parts.join(".")
    }

    /// The coordinate `len` segments long that prefixes this one.
    pub fn ancestor(&self, len: usize) -> Self {
        Self::from_segments(self.namespace.clone(), self.segments[..len].to_vec())
    }

    pub fn is_prefix_of(&self, other: &Self) -> bool {
        self.namespace == other.namespace
            && self.segments.len() <= other.segments.len()
            && self
                .segments
                .iter()
                .zip(other.segments.iter())
                .all(|(a, b)| a == b)
    }

    pub fn depth(&self) -> usize {
        self.segments.len()
    }

    pub fn first_index(&self) -> u32 {
        self.segments.first().map(|s| s.index).unwrap_or(0)
    }
}

impl fmt::Display for StepCoord {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.raw_id)
    }
}

fn parse_segment(part: &str) -> std::result::Result<CoordSegment, ()> {
    let mut digits = String::new();
    let mut branch: Option<char> = None;
    for c in part.chars() {
        if c.is_ascii_digit() {
            if branch.is_some() {
                return Err(());
            }
            digits.push(c);
        } else if c.is_ascii_alphabetic() {
            if branch.is_some() {
                return Err(());
            }
            branch = Some(c.to_ascii_lowercase());
        } else {
            return Err(());
        }
    }
    if digits.is_empty() {
        return Err(());
    }
    let index: u32 = digits.parse().map_err(|_| ())?;
    if index == 0 {
        return Err(());
    }
    Ok(CoordSegment { index, branch })
}

// ---------------------------------------------------------------------- enums

/// How confidential a blackboard field is. Ordered: `Public < Internal < Private`.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize, Debug)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum Sensitivity {
    Public,
    Internal,
    Private,
}

/// FIDES / CaMeL integrity taint level for blackboard fields:
/// `Trusted` (user inputs, human approvals, declared sanitizers, internal computation)
/// vs. `Untrusted` (third-party MCP/web tool outputs and anything derived from them).
///
/// Ordered `Trusted < Untrusted` so `.max()` propagates untrusted taint conservatively.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum Integrity {
    #[default]
    Trusted,
    Untrusted,
}

/// The default is the middle variant (`Internal`), which is why this is written rather than derived: a derived
/// default would pick `Public`, and a field would be published by accident.
#[allow(clippy::derivable_impls)]
impl Default for Sensitivity {
    fn default() -> Self {
        Sensitivity::Internal
    }
}

impl Sensitivity {
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "PUBLIC" => Some(Sensitivity::Public),
            "INTERNAL" => Some(Sensitivity::Internal),
            "PRIVATE" => Some(Sensitivity::Private),
            _ => None,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Sensitivity::Public => "PUBLIC",
            Sensitivity::Internal => "INTERNAL",
            Sensitivity::Private => "PRIVATE",
        }
    }
}

/// How much a step's execution environment is trusted. Ordered: sandbox < pinned domain < market.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum TrustLevel {
    /// Our own sandbox. The only place a `Private` value may be read by default.
    #[default]
    SessionSandbox,
    /// A named, pinned third-party endpoint.
    PinnedDomain,
    /// An arbitrary endpoint discovered at run time.
    OpenMarket,
}

impl TrustLevel {
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "SESSIONSANDBOX" | "SANDBOX" => Some(TrustLevel::SessionSandbox),
            "PINNEDDOMAIN" | "PINNED" => Some(TrustLevel::PinnedDomain),
            "OPENMARKET" | "MARKET" => Some(TrustLevel::OpenMarket),
            _ => None,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            TrustLevel::SessionSandbox => "SESSION_SANDBOX",
            TrustLevel::PinnedDomain => "PINNED_DOMAIN",
            TrustLevel::OpenMarket => "OPEN_MARKET",
        }
    }

    /// True for anything that is not our own sandbox: a place data leaves the trust boundary.
    pub fn is_external(self) -> bool {
        self != TrustLevel::SessionSandbox
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub enum HtnType {
    #[default]
    Procedure,
    Goal,
}

impl HtnType {
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "PROCEDURE" => Some(HtnType::Procedure),
            "GOAL" => Some(HtnType::Goal),
            _ => None,
        }
    }

    pub fn kind(self) -> HypertextKind {
        match self {
            HtnType::Procedure => HypertextKind::Procedure,
            HtnType::Goal => HypertextKind::Goal,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            HtnType::Procedure => "procedure",
            HtnType::Goal => "goal",
        }
    }
}

/// What a step runs — declared by the document, not sniffed from the URL.
///
/// The header is `[label][executor][url]`. The executor says *what will run* and the URL says
/// *where it lives*, so `[Extract][wasm][https://cdn/x]` is a sandboxed module and
/// `[Extract][http][https://cdn/x]` is an HTTP call to the same address. Before this, the host
/// decided by looking for a scheme or a `.wasm` suffix: a step's intent was inferred from its
/// string, and a document could not say "this is a model call" at all.
///
/// The old `[label](url)` form still parses and is read through [`Executor::infer`], so a Way
/// published before this change keeps running. A declared executor and a contradicting URL are
/// refused rather than silently resolved in either direction.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum Executor {
    /// POST the projected inputs as JSON. The default, and what a bare URL means.
    #[default]
    Http,
    /// Fetch the module and run it in the capability-zero sandbox.
    Wasm,
    /// POST an OpenAI-compatible chat body to the URL; the reply is the step's output.
    Model,
    /// Fetch the script and run it in the host's script runner — never in the host's own process.
    Python,
    /// Streamable HTTP MCP: `#tool` on the URL.
    Mcp,
    /// A local MCP server by allowlisted id: `server#tool`.
    Stdio,
    /// An A2A agent, by its agent-card URL.
    A2a,
    /// A LangServe `/invoke`.
    Langserve,
    /// A tool a page or a device has (`navigator.modelContext`).
    Webmcp,
    /// A person. The URL is a prompt id, not an address.
    Human,
    /// A stored procedure or goal: `db://procedures/<id>` or `db://goals/<id>`.
    Db,
    /// Another procedure document, run as a child.
    Procedure,
    /// Another goal document, run as a child.
    Goal,
}

impl Executor {
    /// Every name a document may write, in the order the documentation lists them.
    pub const ALL: [&'static str; 13] = [
        "http", "wasm", "model", "python", "mcp", "stdio", "a2a", "langserve", "webmcp", "human",
        "db", "procedure", "goal",
    ];

    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "HTTP" | "REST" => Some(Executor::Http),
            "WASM" => Some(Executor::Wasm),
            "MODEL" | "LLM" => Some(Executor::Model),
            "PYTHON" | "PY" => Some(Executor::Python),
            "MCP" => Some(Executor::Mcp),
            "STDIO" => Some(Executor::Stdio),
            "A2A" | "AGENT" => Some(Executor::A2a),
            "LANGSERVE" => Some(Executor::Langserve),
            "WEBMCP" => Some(Executor::Webmcp),
            "HUMAN" | "CODING_AGENT" | "CODING-AGENT" => Some(Executor::Human),
            "DB" | "DATABASE" => Some(Executor::Db),
            "PROCEDURE" | "PROCE" => Some(Executor::Procedure),
            "GOAL" => Some(Executor::Goal),
            _ => None,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Executor::Http => "http",
            Executor::Wasm => "wasm",
            Executor::Model => "model",
            Executor::Python => "python",
            Executor::Mcp => "mcp",
            Executor::Stdio => "stdio",
            Executor::A2a => "a2a",
            Executor::Langserve => "langserve",
            Executor::Webmcp => "webmcp",
            Executor::Human => "human",
            Executor::Db => "db",
            Executor::Procedure => "procedure",
            Executor::Goal => "goal",
        }
    }

    /// The executor a URL implies. Used only for the old `[label](url)` form, so a document
    /// written before the executor existed keeps the meaning it had.
    pub fn infer(url: &str) -> Self {
        // Both spellings mean the same step: `human:approve` is what a published document holds, and
        // `htn://human/approve` is what a hand-written one (and the kernel itself) still says.
        let url = crate::urn::legacy(url);
        let url = url.as_ref();
        if url.starts_with("htn://human") {
            return Executor::Human;
        }
        if url.starts_with("webmcp://") {
            return Executor::Webmcp;
        }
        if url.starts_with("db://") {
            return Executor::Db;
        }
        if url.starts_with("goal://") {
            return Executor::Goal;
        }
        if url.starts_with("procedure://") {
            return Executor::Procedure;
        }
        match classify_path(url) {
            Some(HypertextKind::Procedure) => return Executor::Procedure,
            Some(HypertextKind::Goal) => return Executor::Goal,
            None => {}
        }
        let path = url.split(['?', '#']).next().unwrap_or("");
        if path.ends_with(".wasm") {
            return Executor::Wasm;
        }
        if url.starts_with("langserve+") {
            return Executor::Langserve;
        }
        if url.starts_with("mcp+stdio://") {
            return Executor::Stdio;
        }
        // A registered tool (S04 §3.6): accepts both canonical `tool:<reg>/<tool>` and legacy `tool://<reg>/<tool>`.
        // Without this arm the step fell through to `Http` and the kernel tried to dial `tool:`.
        if url.starts_with("tool:") {
            return Executor::Mcp;
        }
        if url.starts_with("mcp+") {
            return Executor::Mcp;
        }
        if url.starts_with("a2a+") || url.starts_with("a2a://") {
            return Executor::A2a;
        }
        Executor::Http
    }

    /// True when this executor runs another document, so the engine must spawn a child rather
    /// than invoke a step.
    pub fn is_sub_workflow(self) -> bool {
        matches!(self, Executor::Procedure | Executor::Goal | Executor::Db)
    }
}

/// Which of the two hypertext documents a path names.
///
/// The same two document kinds have two spellings. The explicit form — `x.procedure.md`,
/// `x.goal.md`, and the bare `procedure.md` / `goal.md` a directory index can serve — is what a
/// repository publishes. The shorthand — `x.proce`, `x.goal` — is what fits a static host that
/// would rather not have a double extension. Both spellings are the *same* grammar and the same
/// [`Workflow`]; only the filename differs.
///
/// This enum is the single place that decides which spelling is which, because four consumers have
/// to agree: the parser, the recursive step router in [`crate::engine`], the manifest asset scanner
/// and the publisher CLI. A disagreement between them would mean a step the engine calls a child
/// run and the host treats as a REST call.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HypertextKind {
    Procedure,
    Goal,
}

impl HypertextKind {
    /// The word a publisher writes in `htn_type:`.
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "PROCEDURE" | "PROCE" => Some(HypertextKind::Procedure),
            "GOAL" => Some(HypertextKind::Goal),
            _ => None,
        }
    }

    pub fn htn_type(self) -> HtnType {
        match self {
            HypertextKind::Procedure => HtnType::Procedure,
            HypertextKind::Goal => HtnType::Goal,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            HypertextKind::Procedure => "procedure",
            HypertextKind::Goal => "goal",
        }
    }
}

/// The kind a path or URL names, or `None` when it names neither.
///
/// `?query` and `#fragment` are ignored, matching is case-insensitive, and only the last path
/// segment matters — so `https://cdn.example/Audit.PROCE?v=3#x`, `./procedure.md` and
/// `vendor-invoice-payout.goal` all classify. A URL whose *query* happens to contain a workflow
/// filename does not: the extension has to be the path's.
///
/// A `db://` URL names a document stored in the host's own database, and its kind is the first
/// segment: `db://procedures/<id>` is a procedure, `db://goals/<id>` is a goal. That is the same
/// rule the extension carries, expressed where a database has no filename.
pub fn classify_path(path: &str) -> Option<HypertextKind> {
    let legacy = crate::urn::legacy(path);
    let trimmed = legacy.trim();
    if trimmed.is_empty() {
        return None;
    }
    let path = trimmed.split(['?', '#']).next().unwrap_or("");
    let lower = path.to_ascii_lowercase();

    if let Some(rest) = lower.strip_prefix("db://") {
        return match rest.split('/').next() {
            Some("procedures") | Some("procedure") => Some(HypertextKind::Procedure),
            Some("goals") | Some("goal") => Some(HypertextKind::Goal),
            _ => None,
        };
    }

    // A `goal:`/`procedure:` address names the document by id, so the id itself carries the kind: there is no
    // filename to read it from.
    if lower.starts_with("goal://") {
        return Some(HypertextKind::Goal);
    }
    if lower.starts_with("procedure://") {
        return Some(HypertextKind::Procedure);
    }

    // A Kell procedure/Way URL (`https://kell.org.in/proc/<id>` or `/way/<id>`) names a stored
    // procedure resolved over the host's authenticated internal bridge, never fetched as public HTML.
    if let Some(after_host) = lower
        .strip_prefix("https://kell.org.in/proc/")
        .or_else(|| lower.strip_prefix("https://www.kell.org.in/proc/"))
        .or_else(|| lower.strip_prefix("http://kell.org.in/proc/"))
        .or_else(|| lower.strip_prefix("http://www.kell.org.in/proc/"))
        .or_else(|| lower.strip_prefix("https://kell.org.in/way/"))
        .or_else(|| lower.strip_prefix("https://www.kell.org.in/way/"))
        .or_else(|| lower.strip_prefix("http://kell.org.in/way/"))
        .or_else(|| lower.strip_prefix("http://www.kell.org.in/way/"))
    {
        let id = after_host.trim_end_matches('/');
        if !id.is_empty() && !id.contains('/') {
            return Some(HypertextKind::Procedure);
        }
    }

    let basename = lower.rsplit('/').next().unwrap_or(lower.as_str());
    if basename.is_empty() {
        return None;
    }

    if basename == "procedure.md"
        || basename.ends_with(".procedure.md")
        || basename.ends_with(".proce")
    {
        return Some(HypertextKind::Procedure);
    }
    if basename == "goal.md" || basename.ends_with(".goal.md") || basename.ends_with(".goal") {
        return Some(HypertextKind::Goal);
    }
    None
}

/// A basename that is *nearly* one of the six spellings.
///
/// The classifier is exact on purpose — a filename is the kind — but exactness has a cost: a typo
/// does not fail, it falls through to the REST adapter, so the document is `POST`ed and its body
/// becomes the step's output. The run still reports `VERIFIED`. Since the intended spelling is
/// always one of six, the near miss can be named, and naming it is what turns a silent wrong answer
/// into a parse error.
///
/// Only near misses are reported. `https://api.example/notes.md` is not one: this is a spell-check,
/// not a ban on file extensions.
pub fn near_miss(path: &str) -> Option<&'static str> {
    let trimmed = path.trim();
    if trimmed.is_empty() || classify_path(trimmed).is_some() {
        return None;
    }
    let path = trimmed.split(['?', '#']).next().unwrap_or("");
    let lower = path.to_ascii_lowercase();
    let basename = lower.rsplit('/').next().unwrap_or(lower.as_str());

    if basename.ends_with(".proc.md") || basename.ends_with(".proced.md") {
        return Some("`.procedure.md`");
    }
    if basename.ends_with(".proc") || basename.ends_with(".proced") {
        return Some("`.proce`");
    }
    if basename.ends_with(".procedure") {
        return Some("`.procedure.md` (or `.proce`)");
    }
    if basename.ends_with(".goals.md") {
        return Some("`.goal.md`");
    }
    if basename.ends_with(".goals") || basename.ends_with(".gol") {
        return Some("`.goal`");
    }
    None
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub enum ExecutionMode {
    #[default]
    CloudCanvas,
    LocalPinned,
    Hybrid,
}

impl ExecutionMode {
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "CLOUDCANVAS" | "CLOUD" => Some(ExecutionMode::CloudCanvas),
            "LOCALPINNED" | "LOCAL" => Some(ExecutionMode::LocalPinned),
            "HYBRID" => Some(ExecutionMode::Hybrid),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub enum Settlement {
    #[default]
    Escrow,
    InternalLedger,
}

impl Settlement {
    pub fn parse(text: &str) -> Option<Self> {
        match normalize(text).as_str() {
            "ESCROW" => Some(Settlement::Escrow),
            "INTERNALLEDGER" | "LEDGER" => Some(Settlement::InternalLedger),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub enum OnError {
    #[default]
    Fail,
    Continue,
}

fn normalize(text: &str) -> String {
    text.trim()
        .to_ascii_uppercase()
        .replace(['_', '-', ' ', '.'], "")
}

// ------------------------------------------------------------------ documents

/// A declared input, with the confidentiality the author assigned it.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct InputDecl {
    pub key: String,
    pub type_name: String,
    pub sensitivity: Sensitivity,
}

/// A declared declassifier: the one kind of step allowed to take `Private` data out of the sandbox.
#[derive(Clone, PartialEq, Serialize, Deserialize, Debug)]
pub struct Sanitizer {
    pub name: String,
    pub url: String,
    /// `(from, to)` — what this sanitizer is allowed to downgrade.
    pub downgrades: (Sensitivity, Sensitivity),
    /// The exact keys and JSON types it may emit. Anything else is refused at run time.
    pub allowed_output_schema: serde_json::Value,
}

/// One step. Procedure steps and goal verification steps are the same type.
#[derive(Clone, PartialEq, Debug)]
pub struct Step {
    pub coord: StepCoord,
    pub label: String,
    pub url: String,
    /// What runs this step. Declared in the header (`[label][executor][url]`), or inferred from
    /// the URL for a document written before the executor existed.
    pub executor: Executor,
    pub trust: TrustLevel,
    pub max_cost_inr: f64,
    pub when: Option<String>,
    pub assert: Option<String>,
    pub commit: bool,
    pub on_error: OnError,
    pub fallback: Option<String>,
    /// Parameter name -> projection expression, evaluated against the blackboard.
    pub inputs: IndexMap<String, String>,
    /// Field key -> projection expression, evaluated against the step's raw output.
    pub outputs: IndexMap<String, String>,
    /// For a `model` step: the user message. `{{name}}` interpolates a declared input.
    pub prompt: Option<String>,
    /// The resource this step is about — a URL, a `tool:` name, a `bb:sha256/...` blob. Carried to
    /// the model as context and to the canvas so a person can open the exact thing the step names.
    pub locator: Option<String>,
    /// Who answers a `human:` step: `buyer` parks it for the person who bought the run; anything
    /// else (or absent) is an external reviewer and goes to the paid queue.
    pub assignee: Option<String>,
    /// For a `model` step: the system message, if the document wants one.
    pub system: Option<String>,
    /// For a `model` step: the body's `model` field. Absent = the endpoint's own default.
    pub model_name: Option<String>,
    /// Opt-in shared thread (`docs/blinkit/slice03spec.md` 3.7). Sequential model steps in the same
    /// group see each other's turns; without it every step is one isolated prompt, which is the
    /// default and the reason a step can be re-run on its own.
    pub context_group: Option<String>,
    /// Declarative fan-out sweep expression (e.g. `$.queries` or `$.step_2`). When set, the step
    /// dynamically decomposes into parallel child invocations (one per item) and aggregates results.
    pub sweep: Option<String>,
    /// Optional headless coding-agent harness (e.g. `auto`, `pi`, `opencode`, `dsh`, `kell-loop`).
    /// When set on a `model` step, `native_hal` executes the step inside a sandboxed harness with
    /// shell, git, and full-internet tools instead of a single stateless chat completion.
    pub harness: Option<String>,
    /// Slice 16: Model-only context budgeting hint (`auto` | `compact` | `full`). Never applies to
    /// deterministic executors (`python`, `http`, `mcp`, `a2a`), which always receive lossless inputs.
    pub context_mode: Option<String>,
    /// Slice 16: Optional per-step wire byte cap in KiB (`1..=4096`) for a `model` step.
    pub max_input_kb: Option<usize>,
    /// Slice 31 #3: Declarative fallback target chain (`[model][A | B]` or `[tool][A | B]`).
    pub fallback_urls: Vec<String>,
    /// Slice 31 #5: Content-addressed Action Cache policy (`- cache: 24h | immutable | no-store`).
    pub cache_policy: crate::normalize::CachePolicy,
    /// Slice 31 #4: Optional RFC 9110 `Accept` media-type range declared by downstream step.
    pub accepts: Option<String>,
    /// Slice 31 #1: First-class sandbox environment template (promoted from `# kell-template:`).
    pub env: Option<String>,
    /// Slice 31 #8: Structured origin (`kell:local`, `tool:<reg>`, `model:<host>`, `procedure:<id>`).
    pub origin: String,
    /// The author's explicit override of the derived edges.
    pub after: Vec<StepCoord>,
    /// Derived by [`build_dag`] (or taken from `after`).
    pub depends_on: Vec<StepCoord>,
    /// Prose under the step header that was not an attribute list.
    pub description: String,
}

impl Step {
    fn new(coord: StepCoord, label: String, url: String) -> Self {
        Self {
            coord,
            label,
            url,
            executor: Executor::Http,
            trust: TrustLevel::SessionSandbox,
            max_cost_inr: 0.0,
            when: None,
            assert: None,
            commit: false,
            on_error: OnError::Fail,
            fallback: None,
            inputs: IndexMap::new(),
            outputs: IndexMap::new(),
            prompt: None,
            locator: None,
            assignee: None,
            system: None,
            model_name: None,
            context_group: None,
            sweep: None,
            harness: None,
            context_mode: None,
            max_input_kb: None,
            fallback_urls: Vec::new(),
            cache_policy: crate::normalize::CachePolicy::NoStore,
            accepts: None,
            env: None,
            origin: "kell:local".to_string(),
            after: Vec::new(),
            depends_on: Vec::new(),
            description: String::new(),
        }
    }

    /// True when this step is a person, not a service.
    pub fn is_human(&self) -> bool {
        self.executor == Executor::Human
    }

    /// Compute a canonical origin string for cross-origin isolation (Slice 31 #8).
    pub fn compute_origin(executor: Executor, url: &str) -> String {
        let u = url.trim();
        if matches!(executor, Executor::Human | Executor::Python | Executor::Wasm) {
            return "kell:local".to_string();
        }
        if let Some(after_scheme) = u.split("://").nth(1) {
            let host = after_scheme
                .split(['/', '?', '#', ':'])
                .next()
                .unwrap_or("")
                .trim()
                .to_ascii_lowercase();
            if !host.is_empty() {
                return format!("{}:{host}", executor.label());
            }
        }
        if let Some(prefix) = u.split('/').next().map(str::trim).filter(|s| !s.is_empty()) {
            return format!("{}:{prefix}", executor.label());
        }
        format!("{}:local", executor.label())
    }

    /// True when this suspended step may be answered by an attached external coding agent
    /// (Slice 26 CAitL). Human-only steps (`buyer`, `reviewer`, or unset) return `false`.
    pub fn allows_coding_agent(&self) -> bool {
        if !self.is_human() {
            return false;
        }
        if let Some(a) = self.assignee.as_deref() {
            let norm = a.trim().to_ascii_lowercase().replace('-', "_");
            if matches!(norm.as_str(), "coding_agent" | "human_or_agent") {
                return true;
            }
            return false;
        }
        let u = self.url.trim().to_ascii_lowercase();
        u.starts_with("human:coding_agent")
            || u.starts_with("htn://human/coding_agent")
            || u.starts_with("room:agent")
    }

    /// True when this step runs another workflow rather than calling a tool.
    ///
    /// The executor decides it. A procedure, a goal and a `db://` document are child runs; every
    /// other executor is a call. A URL that happens to end in `.proce` under `[http]` is an HTTP
    /// call, and that is the point of declaring the executor.
    pub fn is_sub_workflow(&self) -> bool {
        self.executor.is_sub_workflow()
    }

    /// Which kind of hypertext this step runs, when it runs one.
    pub fn sub_workflow_kind(&self) -> Option<HypertextKind> {
        match self.executor {
            Executor::Procedure => Some(HypertextKind::Procedure),
            Executor::Goal => Some(HypertextKind::Goal),
            Executor::Db => classify_path(&self.url),
            _ => None,
        }
    }

    /// Every blackboard field key this step's expressions read. Used for taint and staleness.
    pub fn read_keys(&self) -> Result<Vec<String>> {
        let mut out: Vec<String> = Vec::new();
        for expr in self.inputs.values() {
            out.extend(projection::reads_of(expr)?);
        }
        if let Some(when) = &self.when {
            out.extend(projection::reads_of(when)?);
        }
        // `assert` evaluates against the step's own raw output, not blackboard fields,
        // so it must not be recorded as a blackboard read for staleness or IFC taint.
        if let Some(sweep) = &self.sweep {
            out.extend(projection::reads_of(sweep)?);
        }
        // `prompt` and `system` are deliberately not scanned: a placeholder may only name a
        // declared input (see `check_prompt`), so every field a prompt can carry is already in
        // `out` through that input's expression. Scanning the text too would be harmless and
        // misleading — it would suggest a prompt can read a field it cannot.
        out.sort();
        out.dedup();
        Ok(out)
    }
}

/// A parsed workflow: either a procedure or a goal. Same fields, same parser.
#[derive(Clone, PartialEq, Debug)]
pub struct Workflow {
    pub htn_type: HtnType,
    pub version: String,
    pub implements: Option<String>,
    pub execution_mode: ExecutionMode,
    pub trust_ceiling: TrustLevel,
    pub max_cost_inr: f64,
    pub settlement: Settlement,
    pub title: String,
    pub source_ref: String,
    pub inputs: IndexMap<String, InputDecl>,
    pub sanitizers: Vec<Sanitizer>,
    pub steps: Vec<Step>,
}

impl Workflow {
    pub fn step(&self, coord: &StepCoord) -> Option<&Step> {
        self.steps.iter().find(|s| &s.coord == coord)
    }

    /// Which spelling of the two document kinds this is.
    pub fn kind(&self) -> HypertextKind {
        self.htn_type.kind()
    }

    pub fn total_step_cost(&self) -> f64 {
        self.steps.iter().map(|s| s.max_cost_inr).sum()
    }

    /// Steps nothing else depends on: where a run of this document finishes.
    pub fn terminal_steps(&self) -> Vec<StepCoord> {
        self.steps
            .iter()
            .filter(|s| !self.steps.iter().any(|o| o.depends_on.contains(&s.coord)))
            .map(|s| s.coord.clone())
            .collect()
    }

    /// The sanitizer a URL names, if it is one.
    pub fn sanitizer_for(&self, url: &str) -> Option<&Sanitizer> {
        self.sanitizers
            .iter()
            .find(|s| s.url == url || s.name == url)
    }
}

// ---------------------------------------------------------------------- entry

pub fn parse_procedure(src: &str) -> Result<Workflow> {
    parse(src, Some(HtnType::Procedure), None)
}

pub fn parse_goal(src: &str) -> Result<Workflow> {
    parse(src, Some(HtnType::Goal), None)
}

/// Parse without being told which kind it is: `htn_type` in the frontmatter decides, and a
/// document with `## Verify` but no `## Steps` is a goal.
pub fn parse_document(src: &str) -> Result<Workflow> {
    parse(src, None, None)
}

/// Parse a document whose path is known, so the filename decides the kind.
///
/// A path that names neither spelling falls back to `htn_type`, which is what a caller with an
/// in-memory document needs. When the path *does* name a kind and the frontmatter says otherwise,
/// that is a `Parse` error rather than a silent preference: a `vendor-invoice.goal` that claims
/// `htn_type: procedure` is a publishing mistake, and guessing which half to believe is how a
/// verification step ends up in the wrong list.
pub fn parse_for_path(src: &str, path: &str) -> Result<Workflow> {
    let declared = classify_path(path).map(|kind| (path, kind));
    parse(
        src,
        declared.map(|(_, kind)| kind.htn_type()),
        declared,
    )
}

fn parse(
    src: &str,
    forced: Option<HtnType>,
    declared: Option<(&str, HypertextKind)>,
) -> Result<Workflow> {
    let (frontmatter, body) = split_frontmatter(src);
    let meta = match &frontmatter {
        Some(text) if !text.trim().is_empty() => serde_yaml::from_str::<serde_yaml::Value>(text)
            .map_err(|e| KernelError::Parse(format!("frontmatter: {e}")))?,
        _ => serde_yaml::Value::Mapping(Default::default()),
    };

    let (title, sections) = split_sections(&body);

    let stated = fm_str(&meta, "htn_type").as_deref().and_then(HtnType::parse);
    if let (Some((path, declared)), Some(stated)) = (declared, stated) {
        if declared.htn_type() != stated {
            return Err(KernelError::Parse(format!(
                "`{path}` is a {} path but its frontmatter says `htn_type: {}`",
                declared.label(),
                stated.label()
            )));
        }
    }

    let htn_type = match forced.or(stated) {
        Some(kind) => kind,
        None => {
            if sections.contains_key("verify") && !sections.contains_key("steps") {
                HtnType::Goal
            } else {
                HtnType::Procedure
            }
        }
    };

    let step_lines = match htn_type {
        HtnType::Procedure => sections
            .get("steps")
            .ok_or_else(|| KernelError::InvalidDocument("a procedure needs a `## Steps` section".into()))?,
        HtnType::Goal => sections
            .get("verify")
            .or_else(|| sections.get("steps"))
            .ok_or_else(|| KernelError::InvalidDocument("a goal needs a `## Verify` section".into()))?,
    };

    let mut steps = parse_steps(step_lines)?;
    build_dag(&mut steps)?;

    for step in &steps {
        check_url(&step.coord, &step.url)?;
        if let Some(fallback) = &step.fallback {
            check_url(&step.coord, fallback)?;
        }
    }

    let trust_ceiling = fm_str(&meta, "trust_ceiling")
        .as_deref()
        .and_then(TrustLevel::parse)
        .unwrap_or_default();
    let max_cost_inr = fm_f64(&meta, "max_cost_inr").unwrap_or(0.0);
    if !max_cost_inr.is_finite() || max_cost_inr < 0.0 {
        return Err(KernelError::Parse(format!(
            "frontmatter max_cost_inr must be a finite non-negative number (got {max_cost_inr})"
        )));
    }
    let total: f64 = steps.iter().map(|s| s.max_cost_inr).sum();
    if !total.is_finite() || total > max_cost_inr + 1e-9 {
        return Err(KernelError::BudgetOverflow {
            total,
            ceiling: max_cost_inr,
        });
    }

    Ok(Workflow {
        htn_type,
        version: fm_str(&meta, "version").unwrap_or_else(|| "0.1".to_string()),
        implements: fm_str(&meta, "implements"),
        execution_mode: fm_str(&meta, "execution_mode")
            .as_deref()
            .and_then(ExecutionMode::parse)
            .unwrap_or_default(),
        trust_ceiling,
        max_cost_inr,
        settlement: fm_str(&meta, "settlement")
            .as_deref()
            .and_then(Settlement::parse)
            .unwrap_or_default(),
        title,
        source_ref: fm_str(&meta, "source").unwrap_or_default(),
        inputs: parse_inputs(sections.get("inputs").map(|v| v.as_slice()).unwrap_or(&[])),
        sanitizers: parse_sanitizers(sections.get("sanitizers").map(|v| v.as_slice()).unwrap_or(&[])),
        steps,
    })
}

/// A declared executor and the URL it acts on must agree about the one thing the host cannot guess:
/// whether this step runs another document. Everything else — an `http` call to something ending
/// `.wasm`, a `wasm` module at a URL with no suffix — is the executor's business, because the
/// document said so.
fn check_executor(coord: &StepCoord, executor: Executor, url: &str) -> Result<()> {
    match executor {
        Executor::Procedure | Executor::Goal => {
            let want = if executor == Executor::Procedure {
                HypertextKind::Procedure
            } else {
                HypertextKind::Goal
            };
            match classify_path(url) {
                Some(kind) if kind == want => Ok(()),
                Some(kind) => Err(KernelError::Parse(format!(
                    "step {}: executor `{}` but `{url}` is a {} document",
                    coord.raw_id,
                    executor.label(),
                    kind.label()
                ))),
                None => Err(KernelError::Parse(format!(
                    "step {}: executor `{}` runs a workflow document, and `{url}` is not one of the six spellings",
                    coord.raw_id,
                    executor.label()
                ))),
            }
        }
        Executor::Db => {
            if url.trim().starts_with("db://") {
                Ok(())
            } else {
                Err(KernelError::Parse(format!(
                    "step {}: executor `db` needs a `db://procedures/<id>` or `db://goals/<id>` URL, and `{url}` is not one",
                    coord.raw_id
                )))
            }
        }
        _ => Ok(()),
    }
}

/// The prompt form, and the one rule that makes it safe: a placeholder may only name a declared
/// input.
///
/// That is what keeps the static taint pass honest. `{{invoice}}` is not a new read — it is the
/// value of `inputs.invoice`, whose expression is already in [`Step::read_keys`]. A prompt that
/// could reach the blackboard directly would be an unanalysed egress of a `PRIVATE` field; this
/// cannot be one, because a placeholder that is not an input is refused here rather than at run
/// time, when the field would already have left the machine.
fn check_prompt(step: &Step) -> Result<()> {
    if (step.context_mode.is_some() || step.max_input_kb.is_some())
        && step.executor != Executor::Model
    {
        return Err(KernelError::Parse(format!(
            "step {}: `context` and `max_input_kb` only apply to `model` steps (deterministic `{}` steps always receive lossless inputs)",
            step.coord.raw_id,
            step.executor.label()
        )));
    }
    if step.sweep.is_some()
        && !matches!(
            step.executor,
            Executor::Mcp | Executor::Model | Executor::Http | Executor::Python
        )
    {
        return Err(KernelError::Parse(format!(
            "step {}: `sweep` is only supported on `mcp`, `model`, `http`, or `python` steps (not `{}`)",
            step.coord.raw_id,
            step.executor.label()
        )));
    }
    if step.prompt.is_none() {
        // No `prompt:` is not an error any more: the step's goal (its label) is the instruction, so
        // a `model` step may carry `system`, `model_name` and `context_group` without repeating
        // itself in a `prompt:`. What must still hold is that a *declared* prompt is on a model step,
        // and any placeholders in `system:` must still name declared inputs.
        if step.context_group.is_some() && step.executor != Executor::Model {
            return Err(KernelError::Parse(format!(
                "step {}: `context_group` only means something on a `model` step",
                step.coord.raw_id
            )));
        }
        if let Some(sys) = step.system.as_deref() {
            for name in placeholders(sys)? {
                if name == "item" && step.sweep.is_some() {
                    continue;
                }
                if !step.inputs.contains_key(&name) {
                    let declared = if step.inputs.is_empty() {
                        "it declares none".to_string()
                    } else {
                        step.inputs.keys().cloned().collect::<Vec<_>>().join(", ")
                    };
                    return Err(KernelError::Parse(format!(
                        "step {}: `{{{{{name}}}}}` in `system` is not one of this step's inputs ({declared})",
                        step.coord.raw_id
                    )));
                }
            }
        }
        return Ok(());
    }
    if step.executor != Executor::Model {
        return Err(KernelError::Parse(format!(
            "step {}: `prompt` is for a `model` step, and this one is `{}`; a `{}` step takes its \
             body from `inputs`",
            step.coord.raw_id,
            step.executor.label(),
            step.executor.label()
        )));
    }
    let prompt = step.prompt.as_deref().unwrap_or_default();
    if prompt.trim().is_empty() {
        return Err(KernelError::Parse(format!(
            "step {}: `prompt` is empty",
            step.coord.raw_id
        )));
    }
    for text in std::iter::once(prompt).chain(step.system.as_deref()) {
        for name in placeholders(text)? {
            if name == "item" && step.sweep.is_some() {
                continue;
            }
            if !step.inputs.contains_key(&name) {
                let declared = if step.inputs.is_empty() {
                    "it declares none".to_string()
                } else {
                    step.inputs.keys().cloned().collect::<Vec<_>>().join(", ")
                };
                return Err(KernelError::Parse(format!(
                    "step {}: `{{{{{name}}}}}` is not one of this step's inputs ({declared}); a \
                     prompt may only interpolate what the step declares",
                    step.coord.raw_id
                )));
            }
        }
    }
    Ok(())
}

/// Every `{{name}}` in a piece of text, in order.
///
/// An unclosed `{{` is an error rather than a literal: a prompt that half-interpolates would send
/// the placeholder text to the model and only show up in the bill.
pub fn placeholders(text: &str) -> Result<Vec<String>> {
    let mut out = Vec::new();
    let mut rest = text;
    while let Some(start) = rest.find("{{") {
        let after = &rest[start + 2..];
        let Some(end) = after.find("}}") else {
            return Err(KernelError::Parse(format!(
                "unclosed `{{{{` in prompt text: {text}"
            )));
        };
        let name = after[..end].trim();
        if name.is_empty() {
            return Err(KernelError::Parse(format!(
                "empty `{{{{}}}}` in prompt text: {text}"
            )));
        }
        out.push(name.to_string());
        rest = &after[end + 2..];
    }
    Ok(out)
}

fn check_url(coord: &StepCoord, url: &str) -> Result<()> {    if url.contains("{{") || url.contains("}}") || url.contains("$.") {
        return Err(KernelError::UrlInterpolation {
            coord: coord.raw_id.clone(),
            url: url.to_string(),
        });
    }
    Ok(())
}

// ------------------------------------------------------------- markdown shape

/// Split `--- ... ---` frontmatter from the body. A file with no frontmatter is all body.
fn split_frontmatter(src: &str) -> (Option<String>, String) {
    let src = src.strip_prefix('\u{feff}').unwrap_or(src);
    let lines: Vec<&str> = src.lines().collect();
    let mut i = 0;
    while i < lines.len() && lines[i].trim().is_empty() {
        i += 1;
    }
    if i < lines.len() && lines[i].trim() == "---" {
        let start = i + 1;
        let mut j = start;
        while j < lines.len() && lines[j].trim() != "---" {
            j += 1;
        }
        if j < lines.len() {
            let front = lines[start..j].join("\n");
            let body = lines[j + 1..].join("\n");
            return (Some(front), body);
        }
    }
    (None, src.to_string())
}

/// The first `# Title`, plus `## Section` -> its lines.
fn split_sections(body: &str) -> (String, IndexMap<String, Vec<String>>) {
    let mut title = String::new();
    let mut sections: IndexMap<String, Vec<String>> = IndexMap::new();
    let mut current: Option<String> = None;

    for line in body.lines() {
        let trimmed = line.trim_end();
        if let Some(heading) = trimmed.strip_prefix("## ") {
            let name = heading.trim().to_ascii_lowercase();
            sections.entry(name.clone()).or_default();
            current = Some(name);
            continue;
        }
        if let Some(heading) = trimmed.strip_prefix("# ") {
            if title.is_empty() {
                title = heading.trim().to_string();
            }
            current = None;
            continue;
        }
        if let Some(name) = &current {
            if let Some(lines) = sections.get_mut(name) {
                lines.push(line.to_string());
            }
        }
    }
    (title, sections)
}

struct StepHeader {
    coord: Option<String>,
    label: String,
    /// `Some` when the document wrote `[label][executor][url]`; `None` for the old
    /// `[label](url)`, whose executor is inferred from the URL.
    executor: Option<Executor>,
    url: String,
}

/// `<coord>. [Label][executor][url]`, `* [Label][executor][url]`, or the older `[Label](url)`, at
/// column zero.
fn parse_step_header(line: &str) -> Option<StepHeader> {
    if line.starts_with(char::is_whitespace) {
        return None;
    }
    let trimmed = line.trim_end();
    if trimmed.is_empty() {
        return None;
    }
    if let Some(rest) = trimmed.strip_prefix("* ") {
        let (label, executor, url) = parse_target(rest.trim())?;
        return Some(StepHeader {
            coord: None,
            label,
            executor,
            url,
        });
    }
    let mut parts = trimmed.splitn(2, ' ');
    let token = parts.next()?;
    let rest = parts.next()?.trim();
    let coord = token.trim_end_matches('.');
    if coord.is_empty() || !coord.chars().next()?.is_ascii_alphanumeric() {
        return None;
    }
    let (label, executor, url) = parse_target(rest)?;
    Some(StepHeader {
        coord: Some(coord.to_string()),
        label,
        executor,
        url,
    })
}

/// `[label][executor][url]` first, then the older `[label](url)`.
fn parse_target(text: &str) -> Option<(String, Option<Executor>, String)> {
    let text = text.trim();
    let rest = text.strip_prefix('[')?;

    // The new form: three brackets, the last holding the URL.
    if let Some(after_label) = rest.find("][") {
        let label = rest[..after_label].trim().to_string();
        let tail = &rest[after_label + 2..];
        if let Some(after_executor) = tail.find("][") {
            let name = tail[..after_executor].trim();
            let url = tail[after_executor + 2..].trim();
            let url = url.strip_suffix(']')?;
            // A URL may itself contain `][`; the executor name cannot, so the first split is the
            // executor and everything up to the final `]` is the URL.
            if !name.is_empty() && !name.contains(']') {
                if let Some(executor) = Executor::parse(name) {
                    return Some((label, Some(executor), url.trim().to_string()));
                }
                // Three brackets with an unknown middle word is a typo, not an old-form link: say
                // so rather than reading the whole thing as a URL.
                return None;
            }
        }
    }

    // The old form: `[label](url)`, executor inferred by the caller.
    let close = rest.find("](")?;
    let label = rest[..close].trim().to_string();
    let after = &rest[close + 2..];
    let end = after.rfind(')')?;
    if !after[end + 1..].trim().is_empty() {
        return None;
    }
    Some((label, None, after[..end].trim().to_string()))
}

/// `true` when a line is shaped like a step header, whether or not it parsed.
fn looks_like_step(line: &str) -> bool {
    if line.starts_with(char::is_whitespace) {
        return false;
    }
    let trimmed = line.trim_end();
    if trimmed.is_empty() {
        return false;
    }
    if let Some(rest) = trimmed.strip_prefix("* ") {
        return rest.trim_start().starts_with('[');
    }
    let mut parts = trimmed.splitn(2, ' ');
    let Some(token) = parts.next() else {
        return false;
    };
    let Some(rest) = parts.next() else {
        return false;
    };
    let coord = token.trim_end_matches('.');
    !coord.is_empty()
        && coord.chars().next().is_some_and(|c| c.is_ascii_alphanumeric())
        && rest.trim_start().starts_with('[')
}

fn parse_steps(lines: &[String]) -> Result<Vec<Step>> {
    let mut steps: Vec<Step> = Vec::new();
    let mut current_top: Option<u32> = None;
    let mut i = 0;

    while i < lines.len() {
        let header = match parse_step_header(&lines[i]) {
            Some(h) => h,
            None => {
                // A line shaped like a step that did not parse is a typo in the header — an
                // unknown executor name, a missing bracket — not prose. Saying so beats silently
                // dropping the step and failing later with "the step section has no steps".
                if looks_like_step(&lines[i]) {
                    return Err(KernelError::Parse(format!(
                        "`{}` is not a step header; write `[label][executor][url]` with executor one of: {}",
                        lines[i].trim(),
                        Executor::ALL.join(", ")
                    )));
                }
                i += 1;
                continue;
            }
        };

        let coord = match header.coord {
            Some(raw) => {
                let coord = StepCoord::parse(&raw)?;
                if coord.depth() == 1 {
                    current_top = Some(coord.first_index());
                }
                coord
            }
            None => {
                let top = current_top.ok_or_else(|| {
                    KernelError::InvalidCoord("a `*` step appears before any numbered step".into())
                })?;
                let used = steps
                    .iter()
                    .filter(|s| {
                        s.coord.namespace.is_none()
                            && s.coord.depth() == 1
                            && s.coord.first_index() == top
                            && s.coord.segments[0].branch.is_some()
                    })
                    .count();
                if used >= 26 {
                    return Err(KernelError::InvalidCoord(format!(
                        "more than 26 `*` branches under step {top}"
                    )));
                }
                let letter = (b'a' + used as u8) as char;
                StepCoord::from_segments(None, vec![CoordSegment::new(top, Some(letter))])
            }
        };

        let mut body: Vec<String> = Vec::new();
        let mut j = i + 1;
        while j < lines.len() {
            let line = &lines[j];
            if parse_step_header(line).is_some() {
                break;
            }
            if line.starts_with("## ") {
                break;
            }
            body.push(line.clone());
            j += 1;
        }

        steps.push(build_step(
            coord,
            header.label,
            header.executor,
            header.url,
            &body,
        )?);
        i = j;
    }

    if steps.is_empty() {
        return Err(KernelError::InvalidDocument("the step section has no steps".into()));
    }
    Ok(steps)
}

fn build_step(
    coord: StepCoord,
    label: String,
    executor: Option<Executor>,
    url: String,
    body: &[String],
) -> Result<Step> {
    // A filename that is *nearly* a workflow spelling is a typo, not an endpoint. Without this,
    // `child.proc.md` does not classify, so the step is POSTed as an API and its body becomes the
    // step's output - the run still reports VERIFIED, and nothing anywhere says the document was
    // never run. Only near misses are refused; an ordinary REST step is untouched.
    if let Some(correct) = near_miss(&url) {
        return Err(KernelError::Parse(format!(
            "step {}: `{url}` is not a workflow document; the spelling is {correct}",
            coord.raw_id
        )));
    }
    // Slice 31 #3: Support declarative pipe-separated fallback chains (`A | B | C`).
    let mut target_chain: Vec<String> = url
        .split('|')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let primary_url = if target_chain.is_empty() {
        url.clone()
    } else {
        target_chain.remove(0)
    };
    let mut step = Step::new(coord, label, primary_url);
    step.fallback_urls = target_chain;
    step.executor = match executor {
        Some(declared) => {
            check_executor(&step.coord, declared, &step.url)?;
            declared
        }
        None => Executor::infer(&step.url),
    };
    step.origin = Step::compute_origin(step.executor, &step.url);
    let block = dedent(body);
    if block.trim().is_empty() {
        return Ok(step);
    }

    let first = block.trim_start();
    let parsed: serde_yaml::Value = if first.starts_with("- ") || first == "-" {
        serde_yaml::from_str(&block)
            .map_err(|e| KernelError::Parse(format!("step {}: {e}", step.coord.raw_id)))?
    } else if looks_like_mapping(first) {
        serde_yaml::from_str(&block)
            .map_err(|e| KernelError::Parse(format!("step {}: {e}", step.coord.raw_id)))?
    } else {
        step.description = block.trim().to_string();
        return Ok(step);
    };

    let map = merge_into_mapping(parsed).ok_or_else(|| {
        KernelError::Parse(format!("step {}: attributes must be a mapping", step.coord.raw_id))
    })?;
    apply_attributes(&mut step, &map)?;
    check_prompt(&step)?;
    Ok(step)
}

fn looks_like_mapping(text: &str) -> bool {
    text.lines().next().map(|line| {
        line.split(':')
            .next()
            .map(|key| !key.is_empty() && key.chars().all(|c| c.is_ascii_alphanumeric() || c == '_'))
            .unwrap_or(false)
    }) == Some(true)
}

fn merge_into_mapping(value: serde_yaml::Value) -> Option<serde_yaml::Mapping> {
    match value {
        serde_yaml::Value::Mapping(map) => Some(map),
        serde_yaml::Value::Sequence(items) => {
            let mut merged = serde_yaml::Mapping::new();
            for item in items {
                match item {
                    serde_yaml::Value::Mapping(map) => {
                        for (k, v) in map {
                            merged.insert(k, v);
                        }
                    }
                    other => {
                        merged.insert(serde_yaml::Value::String(scalar(&other)), serde_yaml::Value::Null);
                    }
                }
            }
            Some(merged)
        }
        _ => None,
    }
}

fn apply_attributes(step: &mut Step, map: &serde_yaml::Mapping) -> Result<()> {
    for (key, value) in map {
        let key = match key.as_str() {
            Some(k) => k,
            None => continue,
        };
        match key {
            "trust" => {
                step.trust = TrustLevel::parse(&scalar(value)).ok_or_else(|| {
                    KernelError::Parse(format!(
                        "step {}: unknown trust `{}`",
                        step.coord.raw_id,
                        scalar(value)
                    ))
                })?
            }
            "max_cost_inr" => {
                let cost = value.as_f64().ok_or_else(|| {
                    KernelError::Parse(format!("step {}: max_cost_inr is not a number", step.coord.raw_id))
                })?;
                if !cost.is_finite() || cost < 0.0 {
                    return Err(KernelError::Parse(format!(
                        "step {}: max_cost_inr must be a finite non-negative number (got {cost})",
                        step.coord.raw_id
                    )));
                }
                step.max_cost_inr = cost;
            }
            "when" => step.when = Some(scalar(value)),
            "assert" | "check" => step.assert = Some(scalar(value)),
            "commit" => step.commit = as_bool(value),
            "on_error" => {
                step.on_error = match normalize(&scalar(value)).as_str() {
                    "CONTINUE" => OnError::Continue,
                    "FAIL" | "STOP" => OnError::Fail,
                    other => {
                        return Err(KernelError::Parse(format!(
                            "step {}: unknown on_error `{other}`",
                            step.coord.raw_id
                        )))
                    }
                }
            }
            "fallback" => step.fallback = Some(scalar(value)),
            "after" => step.after = parse_coord_list(value)?,
            "inputs" => step.inputs = string_map(value, &step.coord, "inputs")?,
            "outputs" => step.outputs = string_map(value, &step.coord, "outputs")?,
            // The prompt form. Deliberately three keys and no more: a template with conditionals or
            // loops is a chain, and a chain belongs behind a URL, not inside the document.
            "prompt" => step.prompt = Some(scalar(value)),
            // A `[model]` step's resource. It is not a URL the kernel dials: it is context for the
            // prompt and a pointer the canvas can render.
            "locator" => step.locator = Some(scalar(value)),
            // `buyer` parks the step for the person who paid; `coding_agent` / `human_or_agent`
            // allows an attached external coding agent to answer project Q&A (Slice 26).
            "assignee" => {
                let raw = scalar(value);
                let norm = raw.trim().to_ascii_lowercase().replace('-', "_");
                let normalized = match norm.as_str() {
                    "coding_agent" => "coding_agent".to_string(),
                    "human_or_agent" => "human_or_agent".to_string(),
                    _ => raw,
                };
                step.assignee = Some(normalized);
            }
            "system" => step.system = Some(scalar(value)),
            "model_name" => step.model_name = Some(scalar(value)),
            "context_group" => step.context_group = Some(scalar(value)),
            "sweep" | "each" | "for_each" => {
                let expr = scalar(value);
                if !expr.trim().is_empty() {
                    step.sweep = Some(expr.trim().to_string());
                }
            }
            "harness" | "agent_harness" => {
                let val = scalar(value);
                let trimmed = val.trim().to_ascii_lowercase();
                if !trimmed.is_empty() && trimmed != "none" {
                    step.harness = Some(trimmed);
                }
            }
            "context" | "context_mode" => {
                let val = scalar(value).trim().to_ascii_lowercase();
                if !val.is_empty() {
                    if !matches!(val.as_str(), "auto" | "compact" | "full") {
                        return Err(KernelError::Parse(format!(
                            "step {}: `context` must be one of `auto`, `compact`, or `full` (got `{val}`)",
                            step.coord.raw_id
                        )));
                    }
                    step.context_mode = Some(val);
                }
            }
            "max_input_kb" => {
                let raw = scalar(value);
                let kb: usize = raw.trim().parse().map_err(|_| {
                    KernelError::Parse(format!(
                        "step {}: `max_input_kb` must be a positive integer between 1 and 4096 (got `{raw}`)",
                        step.coord.raw_id
                    ))
                })?;
                if kb == 0 || kb > 4096 {
                    return Err(KernelError::Parse(format!(
                        "step {}: `max_input_kb` must be between 1 and 4096 (got `{kb}`)",
                        step.coord.raw_id
                    )));
                }
                step.max_input_kb = Some(kb);
            }
            "cache" | "cache_policy" => {
                step.cache_policy = crate::normalize::CachePolicy::parse(&scalar(value));
            }
            "accepts" | "accept" => {
                let val = scalar(value);
                if !val.trim().is_empty() {
                    step.accepts = Some(val.trim().to_string());
                }
            }
            "env" | "template" => {
                let val = scalar(value);
                if !val.trim().is_empty() {
                    step.env = Some(val.trim().to_string());
                }
            }
            // Unknown attributes are ignored so a newer document still parses here.
            _ => {}
        }
    }
    Ok(())
}

fn string_map(
    value: &serde_yaml::Value,
    coord: &StepCoord,
    what: &str,
) -> Result<IndexMap<String, String>> {
    let map = value.as_mapping().ok_or_else(|| {
        KernelError::Parse(format!("step {}: `{what}` must be a mapping", coord.raw_id))
    })?;
    let mut out = IndexMap::new();
    for (k, v) in map {
        let key = k
            .as_str()
            .ok_or_else(|| KernelError::Parse(format!("step {}: `{what}` has a non-string key", coord.raw_id)))?;
        out.insert(key.to_string(), scalar(v));
    }
    Ok(out)
}

fn parse_coord_list(value: &serde_yaml::Value) -> Result<Vec<StepCoord>> {
    match value {
        serde_yaml::Value::Sequence(items) => items
            .iter()
            .map(|item| StepCoord::parse(&scalar(item)))
            .collect(),
        serde_yaml::Value::String(text) => text
            .split(',')
            .map(|part| StepCoord::parse(part.trim()))
            .collect(),
        other => Ok(vec![StepCoord::parse(&scalar(other))?]),
    }
}

fn scalar(value: &serde_yaml::Value) -> String {
    match value {
        serde_yaml::Value::String(s) => s.clone(),
        serde_yaml::Value::Bool(b) => b.to_string(),
        serde_yaml::Value::Number(n) => n.to_string(),
        serde_yaml::Value::Null => String::new(),
        other => serde_yaml::to_string(other)
            .unwrap_or_default()
            .trim()
            .to_string(),
    }
}

fn as_bool(value: &serde_yaml::Value) -> bool {
    match value {
        serde_yaml::Value::Bool(b) => *b,
        serde_yaml::Value::String(s) => matches!(s.trim(), "true" | "yes" | "1"),
        serde_yaml::Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        _ => false,
    }
}

fn dedent(lines: &[String]) -> String {
    let indent = lines
        .iter()
        .filter(|l| !l.trim().is_empty())
        .map(|l| l.len() - l.trim_start().len())
        .min()
        .unwrap_or(0);
    lines
        .iter()
        .map(|l| {
            if l.trim().is_empty() {
                String::new()
            } else {
                l.get(indent..).unwrap_or("").to_string()
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

// ------------------------------------------------------------------ sections

fn parse_inputs(lines: &[String]) -> IndexMap<String, InputDecl> {
    let mut out = IndexMap::new();
    for line in lines {
        let trimmed = line.trim();
        let rest = match trimmed.strip_prefix("- ") {
            Some(r) => r.trim(),
            None => continue,
        };

        // `key` in backticks, or the first bare token.
        let (key, after) = match rest.strip_prefix('`') {
            Some(r) => match r.find('`') {
                Some(close) => (
                    r[..close].trim().to_string(),
                    r[close + 1..].trim().to_string(),
                ),
                None => continue,
            },
            None => {
                let mut parts = rest.splitn(2, ':');
                let key = parts.next().unwrap_or("").trim().to_string();
                let after = parts.next().unwrap_or("").trim().to_string();
                (key, after)
            }
        };
        if key.is_empty() {
            continue;
        }

        let after = after.trim_start_matches(':').trim();
        let type_name = after
            .split([' ', '('])
            .next()
            .unwrap_or("")
            .trim()
            .to_string();
        let sensitivity = marker_token(after, "sensitivity:")
            .and_then(|value| Sensitivity::parse(&value))
            .unwrap_or_default();

        out.insert(
            key.clone(),
            InputDecl {
                key,
                type_name,
                sensitivity,
            },
        );
    }
    out
}

fn parse_sanitizers(lines: &[String]) -> Vec<Sanitizer> {
    let mut out = Vec::new();
    for line in lines {
        let trimmed = line.trim();
        let rest = match trimmed.strip_prefix("- ") {
            Some(r) => r.trim(),
            None => continue,
        };
        if rest.is_empty() {
            continue;
        }

        let (name, body) = match rest.strip_prefix('`') {
            Some(r) => match r.find('`') {
                Some(close) => (
                    r[..close].trim().to_string(),
                    r[close + 1..].trim_start_matches(':').trim().to_string(),
                ),
                None => continue,
            },
            None => {
                let mut parts = rest.splitn(2, ':');
                let name = parts.next().unwrap_or("").trim().to_string();
                let body = parts.next().unwrap_or("").trim().to_string();
                (name, body)
            }
        };
        if name.is_empty() {
            continue;
        }

        let url = marker_token(&body, "url").unwrap_or_default();
        let (from, to) = marker_value(&body, "downgrades")
            .and_then(|text| {
                let mut halves = text.split("->");
                let from = halves.next().and_then(Sensitivity::parse)?;
                let to = halves.next().and_then(Sensitivity::parse)?;
                Some((from, to))
            })
            .unwrap_or((Sensitivity::Private, Sensitivity::Internal));

        let schema = match body.find("allowed_output_schema") {
            Some(at) => {
                let tail = body[at + "allowed_output_schema".len()..]
                    .trim_start_matches(':')
                    .trim();
                serde_json::from_str(tail)
                    .or_else(|_| serde_yaml::from_str::<serde_json::Value>(tail))
                    .unwrap_or_else(|_| serde_json::json!({}))
            }
            None => serde_json::json!({}),
        };

        out.push(Sanitizer {
            name,
            url,
            downgrades: (from, to),
            allowed_output_schema: schema,
        });
    }
    out
}

/// The value after `marker`, up to a comma or the end of the line.
fn marker_value(text: &str, marker: &str) -> Option<String> {
    let at = text.find(marker)?;
    let tail = text[at + marker.len()..].trim();
    let tail = tail.strip_prefix(':').unwrap_or(tail).trim();
    let end = tail.find(',').unwrap_or(tail.len());
    let value = tail[..end].trim().trim_end_matches([')', ';', '.']).trim();
    if value.is_empty() {
        None
    } else {
        Some(value.to_string())
    }
}

/// The single token after `marker`.
///
/// `marker_value` is right for a list (`downgrades PRIVATE -> INTERNAL`), but an input declaration
/// is prose: `- `invoice_text`: string (sensitivity: PRIVATE) — the invoice as text`. A value read
/// up to the next comma would swallow the em-dash and the explanation, so a single-valued marker
/// stops at the first space instead. That is what makes a documented declaration parse.
fn marker_token(text: &str, marker: &str) -> Option<String> {
    let at = text.find(marker)?;
    let tail = text[at + marker.len()..].trim_start();
    let tail = tail.strip_prefix(':').unwrap_or(tail).trim_start();
    let token = tail
        .split_whitespace()
        .next()?
        .trim_end_matches([',', ')', ';', '.']);
    if token.is_empty() {
        None
    } else {
        Some(token.to_string())
    }
}

fn fm_str(meta: &serde_yaml::Value, key: &str) -> Option<String> {
    let value = meta.as_mapping()?.get(key)?;
    match value {
        serde_yaml::Value::Null => None,
        other => Some(scalar(other)),
    }
}

fn fm_f64(meta: &serde_yaml::Value, key: &str) -> Option<f64> {
    let value = meta.as_mapping()?.get(key)?;
    match value {
        serde_yaml::Value::Number(n) => n.as_f64(),
        serde_yaml::Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

// ----------------------------------------------------------------------- DAG

/// Turn listing order plus coordinates into dependency edges.
fn build_dag(steps: &mut [Step]) -> Result<()> {
    let mut seen: HashSet<StepCoord> = HashSet::new();

    for i in 0..steps.len() {
        let coord = steps[i].coord.clone();
        if !seen.insert(coord.clone()) {
            return Err(KernelError::DuplicateCoord(coord.raw_id));
        }

        let prior: Vec<Step> = steps[..i].to_vec();
        let group = coord.first_index();
        let mut deps: Vec<StepCoord> = Vec::new();

        // 1. the nearest existing ancestor
        let ancestor = (1..coord.depth())
            .rev()
            .map(|len| coord.ancestor(len))
            .find(|candidate| prior.iter().any(|s| s.coord == *candidate));

        match &ancestor {
            Some(parent) => deps.push(parent.clone()),
            // A step with no ancestor still waits for the group before it.
            None if coord.depth() > 1 => deps.extend(previous_group_terminals(&prior, group)),
            None => {}
        }

        if coord.depth() == 1 {
            if coord.segments[0].branch.is_some() {
                // A lettered branch of a group that has a plain step starts after that step.
                let plain = prior.iter().find(|s| {
                    s.coord.namespace == coord.namespace
                        && s.coord.depth() == 1
                        && s.coord.first_index() == group
                        && s.coord.segments[0].branch.is_none()
                });
                match plain {
                    Some(step) => deps.push(step.coord.clone()),
                    None => deps.extend(previous_group_terminals(&prior, group)),
                }
            } else {
                // 3. barrier join on the previous group's terminal leaves
                deps.extend(previous_group_terminals(&prior, group));
            }
        } else {
            // 2. the previous step in this branch chain
            let n = coord.depth();
            let parent_key: Vec<CoordSegment> = coord.segments[..n - 1].to_vec();
            let last = coord.segments[n - 1].clone();
            let previous = prior.iter().rev().find(|s| {
                s.coord.namespace == coord.namespace
                    && s.coord.depth() == n
                    && s.coord.segments[..n - 1] == parent_key[..]
                    && s.coord.segments[n - 1].branch == last.branch
                    && s.coord.segments[n - 1].index != last.index
            });
            if let Some(previous) = previous {
                deps.extend(terminal_leaves(&prior, &previous.coord));
            }
        }

        let mut edges: Vec<StepCoord> = Vec::new();
        for dep in deps {
            if dep != coord && !edges.contains(&dep) {
                edges.push(dep);
            }
        }
        if !steps[i].after.is_empty() {
            if steps[i].after.contains(&coord) {
                return Err(KernelError::Parse(format!(
                    "step {}: dependency cycle (step depends on itself)",
                    coord.raw_id
                )));
            }
            edges = steps[i].after.clone();
        }
        steps[i].depends_on = edges;
    }

    let known: HashSet<StepCoord> = steps.iter().map(|s| s.coord.clone()).collect();
    for step in steps.iter() {
        for dep in &step.depends_on {
            if !known.contains(dep) {
                return Err(KernelError::MissingDependency {
                    coord: step.coord.raw_id.clone(),
                    dep: dep.raw_id.clone(),
                });
            }
        }
    }
    // Reject any cyclic dependency graph (Tarjan / Kahn topological pass) at compile time
    // instead of letting `Engine::step` spin forever on `Idle`.
    validate_acyclic(steps)?;
    Ok(())
}

/// Topological ordering of `steps` based on `depends_on` (ties broken by listing order).
/// Returns an error naming the steps trapped in a cycle if the graph is not a DAG.
pub fn validate_acyclic(steps: &[Step]) -> Result<Vec<usize>> {
    let n = steps.len();
    let mut idx_by_coord: std::collections::HashMap<&StepCoord, usize> =
        std::collections::HashMap::with_capacity(n);
    for (i, s) in steps.iter().enumerate() {
        idx_by_coord.insert(&s.coord, i);
    }

    let mut in_deg = vec![0usize; n];
    let mut dependents: Vec<Vec<usize>> = vec![Vec::new(); n];
    for (i, s) in steps.iter().enumerate() {
        for dep in &s.depends_on {
            if let Some(&d_idx) = idx_by_coord.get(dep) {
                if d_idx == i {
                    return Err(KernelError::Parse(format!(
                        "step {}: dependency cycle (step depends on itself)",
                        s.coord.raw_id
                    )));
                }
                dependents[d_idx].push(i);
                in_deg[i] += 1;
            }
        }
    }

    // Min-heap by listing index keeps topological order deterministic and close to source order.
    let mut ready: std::collections::BinaryHeap<std::cmp::Reverse<usize>> =
        std::collections::BinaryHeap::new();
    for (i, &deg) in in_deg.iter().enumerate() {
        if deg == 0 {
            ready.push(std::cmp::Reverse(i));
        }
    }

    let mut order = Vec::with_capacity(n);
    while let Some(std::cmp::Reverse(u)) = ready.pop() {
        order.push(u);
        for &v in &dependents[u] {
            in_deg[v] -= 1;
            if in_deg[v] == 0 {
                ready.push(std::cmp::Reverse(v));
            }
        }
    }

    if order.len() != n {
        let cycle_nodes: Vec<&str> = in_deg
            .iter()
            .enumerate()
            .filter(|(_, &deg)| deg > 0)
            .map(|(i, _)| steps[i].coord.raw_id.as_str())
            .collect();
        return Err(KernelError::Parse(format!(
            "dependency cycle detected involving step(s): {}",
            cycle_nodes.join(", ")
        )));
    }
    Ok(order)
}

/// Best-effort topological order for already-validated step slices (used by IFC static taint).
pub fn topo_order(steps: &[Step]) -> Vec<usize> {
    validate_acyclic(steps).unwrap_or_else(|_| (0..steps.len()).collect())
}

/// Static antichain write-set disjointness check: rejects any pair of unguarded steps that can
/// run concurrently (neither reaches the other in the DAG) and write the same output key.
pub fn check_parallel_write_conflicts(steps: &[Step]) -> Result<()> {
    let n = steps.len();
    let order = validate_acyclic(steps)?;
    let mut idx_by_coord: std::collections::HashMap<&StepCoord, usize> =
        std::collections::HashMap::with_capacity(n);
    for (i, s) in steps.iter().enumerate() {
        idx_by_coord.insert(&s.coord, i);
    }

    // Ancestor bitset (Vec<Vec<bool>>) in topological order: ancestors[u][v] == true iff v precedes u.
    let mut ancestors = vec![vec![false; n]; n];
    for &u in &order {
        for dep in &steps[u].depends_on {
            if let Some(&d) = idx_by_coord.get(dep) {
                ancestors[u][d] = true;
                let dep_anc = ancestors[d].clone();
                for (slot, &has) in ancestors[u].iter_mut().zip(dep_anc.iter()) {
                    *slot |= has;
                }
            }
        }
    }

    for i in 0..n {
        if steps[i].when.is_some() || steps[i].outputs.is_empty() {
            continue;
        }
        for j in (i + 1)..n {
            if steps[j].when.is_some() || steps[j].outputs.is_empty() {
                continue;
            }
            // Ordered pair: one must finish before the other starts -> no parallel WAW hazard.
            if ancestors[i][j] || ancestors[j][i] {
                continue;
            }
            for key in steps[i].outputs.keys() {
                if steps[j].outputs.contains_key(key) {
                    return Err(KernelError::ParallelWriteConflict {
                        key: key.clone(),
                        a: steps[i].coord.raw_id.clone(),
                        b: steps[j].coord.raw_id.clone(),
                    });
                }
            }
        }
    }
    Ok(())
}

/// The terminal leaves of the highest group before `group`.
fn previous_group_terminals(prior: &[Step], group: u32) -> Vec<StepCoord> {
    let previous = prior
        .iter()
        .filter(|s| s.coord.namespace.is_none())
        .map(|s| s.coord.first_index())
        .filter(|index| *index < group)
        .max();
    match previous {
        Some(index) => group_terminals(prior, index),
        None => Vec::new(),
    }
}

/// Members of `group` that nothing else in the group depends on.
fn group_terminals(steps: &[Step], group: u32) -> Vec<StepCoord> {
    let members: Vec<&Step> = steps
        .iter()
        .filter(|s| s.coord.namespace.is_none() && s.coord.first_index() == group)
        .collect();
    members
        .iter()
        .filter(|member| {
            !members
                .iter()
                .any(|other| other.coord != member.coord && other.depends_on.contains(&member.coord))
        })
        .map(|member| member.coord.clone())
        .collect()
}

/// The terminal leaves below `root`, or `root` itself when it has no descendants.
fn terminal_leaves(prior: &[Step], root: &StepCoord) -> Vec<StepCoord> {
    let descendants: Vec<&Step> = prior
        .iter()
        .filter(|s| s.coord != *root && root.is_prefix_of(&s.coord))
        .collect();
    if descendants.is_empty() {
        return vec![root.clone()];
    }
    descendants
        .iter()
        .filter(|leaf| {
            !descendants
                .iter()
                .any(|other| other.coord != leaf.coord && other.depends_on.contains(&leaf.coord))
        })
        .map(|leaf| leaf.coord.clone())
        .collect()
}
