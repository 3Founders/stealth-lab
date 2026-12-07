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
    let trimmed = path.trim();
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
            trust: TrustLevel::SessionSandbox,
            max_cost_inr: 0.0,
            when: None,
            assert: None,
            commit: false,
            on_error: OnError::Fail,
            fallback: None,
            inputs: IndexMap::new(),
            outputs: IndexMap::new(),
            after: Vec::new(),
            depends_on: Vec::new(),
            description: String::new(),
        }
    }

    /// True when this step is a person, not a service.
    pub fn is_human(&self) -> bool {
        self.url.starts_with("htn://human")
    }

    /// True when this step runs another workflow rather than calling a tool.
    ///
    /// Both spellings count: `*.procedure.md` / `procedure.md` / `*.proce` and `*.goal.md` /
    /// `goal.md` / `*.goal`. A goal has no `## Steps`, so running one means running its
    /// verification steps — which is exactly what a step that names a goal is asking for.
    pub fn is_sub_workflow(&self) -> bool {
        classify_path(&self.url).is_some()
    }

    /// Which kind of hypertext this step points at, when it points at one.
    pub fn sub_workflow_kind(&self) -> Option<HypertextKind> {
        classify_path(&self.url)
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
        if let Some(assert) = &self.assert {
            out.extend(projection::reads_of(assert)?);
        }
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
    let total: f64 = steps.iter().map(|s| s.max_cost_inr).sum();
    if total > max_cost_inr + 1e-9 {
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

fn check_url(coord: &StepCoord, url: &str) -> Result<()> {
    if url.contains("{{") || url.contains("}}") || url.contains("$.") {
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
    url: String,
}

/// `<coord>. [Label](url)` or `* [Label](url)`, at column zero.
fn parse_step_header(line: &str) -> Option<StepHeader> {
    if line.starts_with(char::is_whitespace) {
        return None;
    }
    let trimmed = line.trim_end();
    if trimmed.is_empty() {
        return None;
    }
    if let Some(rest) = trimmed.strip_prefix("* ") {
        let (label, url) = parse_link(rest.trim())?;
        return Some(StepHeader {
            coord: None,
            label,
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
    let (label, url) = parse_link(rest)?;
    Some(StepHeader {
        coord: Some(coord.to_string()),
        label,
        url,
    })
}

fn parse_link(text: &str) -> Option<(String, String)> {
    let text = text.trim();
    let rest = text.strip_prefix('[')?;
    let close = rest.find("](")?;
    let label = rest[..close].trim().to_string();
    let after = &rest[close + 2..];
    let end = after.rfind(')')?;
    if !after[end + 1..].trim().is_empty() {
        return None;
    }
    Some((label, after[..end].trim().to_string()))
}

fn parse_steps(lines: &[String]) -> Result<Vec<Step>> {
    let mut steps: Vec<Step> = Vec::new();
    let mut current_top: Option<u32> = None;
    let mut i = 0;

    while i < lines.len() {
        let header = match parse_step_header(&lines[i]) {
            Some(h) => h,
            None => {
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

        steps.push(build_step(coord, header.label, header.url, &body)?);
        i = j;
    }

    if steps.is_empty() {
        return Err(KernelError::InvalidDocument("the step section has no steps".into()));
    }
    Ok(steps)
}

fn build_step(coord: StepCoord, label: String, url: String, body: &[String]) -> Result<Step> {
    // A filename that is *nearly* a workflow spelling is a typo, not an endpoint. Without this,
    // `child.proc.md` does not classify, so the step is POSTed as an API and its body becomes the
    // step's output — the run still reports VERIFIED, and nothing anywhere says the document was
    // never run. Only near misses are refused; an ordinary REST step is untouched.
    if let Some(correct) = near_miss(&url) {
        return Err(KernelError::Parse(format!(
            "step {}: `{url}` is not a workflow document; the spelling is {correct}",
            coord.raw_id
        )));
    }
    let mut step = Step::new(coord, label, url);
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
                step.max_cost_inr = value.as_f64().ok_or_else(|| {
                    KernelError::Parse(format!("step {}: max_cost_inr is not a number", step.coord.raw_id))
                })?
            }
            "when" => step.when = Some(scalar(value)),
            "assert" => step.assert = Some(scalar(value)),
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
fn build_dag(steps: &mut Vec<Step>) -> Result<()> {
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
