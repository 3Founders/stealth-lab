//! Knowledge: turn a sealed `bb://sha256/<hex>` blob into embedded, tenant-scoped chunks, and
//! answer a query against them.
//!
//! ## Why the vector is JSON
//!
//! `embedding_json` is a JSON array of `f32`. Postgres would take `vector(1024)` and SQLite would
//! need an extension, so the same row has to be portable; a tenant's chunk set is small enough to
//! hold in memory, and cosine over `f32` is cheap. When a tenant outgrows that, the column is the
//! one thing that changes.
//!
//! ## The IFC rule is enforced before anything is embedded
//!
//! A `PRIVATE` blob is refused at ingest (`403 PRIVACY_VIOLATION`) unless it has already been
//! downgraded — the caller runs `pii-tokenizer.wasm` or `export-repro` first and ingests the
//! *output*. Indexing the raw text would put the very thing the sensitivity was protecting into a
//! searchable table, where a query is all it takes to read it. Search also filters by sensitivity
//! on every call, so a chunk that was ingested as `INTERNAL` is not returned to a caller who may
//! only read `PUBLIC`.
//!
//! ## The embedder is pluggable, and the default is offline
//!
//! `HTN_EMBEDDING_URL` selects an OpenAI-compatible `/v1/embeddings` endpoint. Unset, the
//! deterministic feature-hash embedder is used: it is not a semantic model, and saying otherwise
//! would be the kind of claim this codebase avoids. It gives lexical-ish recall that is stable
//! across runs and machines, which is what a test and a keyless local install need. The model name
//! is stored on every chunk's source, so a corpus embedded two ways is never silently mixed.

use std::collections::HashMap;

use async_trait::async_trait;
use htn_core::parser::Sensitivity;
use serde_json::{json, Value};

use crate::db::{KnowledgeChunkRow, KnowledgeSourceRow};

/// Characters per chunk, and how much consecutive chunks overlap. Overlap is what keeps a sentence
/// that straddles a boundary retrievable from either side.
pub const CHUNK_CHARS: usize = 800;
pub const CHUNK_OVERLAP: usize = 120;

/// The offline embedder's width. Small enough to keep a chunk row readable, wide enough that
/// feature collisions are rare for a page of text.
pub const HASH_DIM: usize = 256;

/// One span of a document, with where it came from.
#[derive(Clone, Debug, PartialEq)]
pub struct Section {
    pub locator: String,
    pub text: String,
}

/// A scored chunk.
#[derive(Clone, Debug)]
pub struct KnowledgeMatch {
    pub chunk_id: String,
    pub source_id: String,
    pub source_bb_uri: String,
    pub locator: String,
    pub score: f32,
    pub cosine: f32,
    pub lexical: f32,
    pub content_text: String,
}

// ------------------------------------------------------------------ extraction

/// Pull text out of a blob, with a locator per span.
///
/// The PDF path is deliberately narrow: it reads `BT … ET` text-showing operators out of content
/// streams and inflates `/FlateDecode` streams. It is not a PDF renderer and does not claim to be —
/// a scanned page has no text operators, and a font with a custom encoding will produce wrong
/// characters. Both are visible in the locator (`page:N`) and both are better than refusing the
/// file, because a caller can see what came out.
pub fn extract_text(bytes: &[u8], mime_type: &str) -> Result<Vec<Section>, String> {
    let mime = mime_type.to_ascii_lowercase();
    if mime.contains("pdf") {
        return Ok(extract_pdf(bytes));
    }
    let text = String::from_utf8_lossy(bytes).to_string();
    if text.trim().is_empty() {
        return Err("the blob has no text".to_string());
    }
    if mime.contains("html") {
        return Ok(extract_html(&text));
    }
    if mime.contains("json") {
        let value: Value = serde_json::from_str(&text).unwrap_or(Value::String(text.clone()));
        let pretty = serde_json::to_string_pretty(&value).unwrap_or(text);
        return Ok(vec![Section {
            locator: "json".to_string(),
            text: pretty,
        }]);
    }
    Ok(extract_markdown(&text))
}

/// Markdown (and plain text): a `## ` heading starts a new section, so a chunk can say which one.
fn extract_markdown(text: &str) -> Vec<Section> {
    let mut sections: Vec<Section> = Vec::new();
    let mut heading = String::from("intro");
    let mut buffer = String::new();
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("## ") {
            if !buffer.trim().is_empty() {
                sections.push(Section {
                    locator: format!("section:{heading}"),
                    text: buffer.trim().to_string(),
                });
            }
            heading = rest.trim().to_string();
            buffer.clear();
            continue;
        }
        buffer.push_str(line);
        buffer.push('\n');
    }
    if !buffer.trim().is_empty() {
        sections.push(Section {
            locator: format!("section:{heading}"),
            text: buffer.trim().to_string(),
        });
    }
    if sections.is_empty() {
        sections.push(Section {
            locator: "text".to_string(),
            text: text.trim().to_string(),
        });
    }
    sections
}

/// A `workspace.html`: the blackboard's own fields are the text worth indexing, and each one keeps
/// its key as the locator so a match can point at the field it came from.
fn extract_html(html: &str) -> Vec<Section> {
    if let Ok(doc) = htn_core::blackboard::BlackboardDoc::from_html(html) {
        let mut sections: Vec<Section> = Vec::new();
        for (key, field) in &doc.fields {
            let text = match &field.value {
                Value::String(text) => text.clone(),
                other => other.to_string(),
            };
            if text.trim().is_empty() {
                continue;
            }
            sections.push(Section {
                locator: format!("field:{key}"),
                text: format!("{}: {text}", field.label),
            });
        }
        // Notes are per-section free text (`notes_html` is keyed by section), so each one is its
        // own span and a match can say which section a sentence came from.
        for (section, html) in &doc.notes_html {
            let text = strip_tags(html);
            if text.trim().is_empty() {
                continue;
            }
            sections.push(Section {
                locator: format!("notes:{section}"),
                text,
            });
        }
        if !sections.is_empty() {
            return sections;
        }
    }
    vec![Section {
        locator: "html".to_string(),
        text: strip_tags(html),
    }]
}

fn strip_tags(html: &str) -> String {
    let mut out = String::with_capacity(html.len());
    let mut in_tag = false;
    for ch in html.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => {
                in_tag = false;
                out.push(' ');
            }
            _ if !in_tag => out.push(ch),
            _ => {}
        }
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Page text from a PDF's content streams.
fn extract_pdf(bytes: &[u8]) -> Vec<Section> {
    let mut sections: Vec<Section> = Vec::new();
    let mut page = 0usize;
    let mut cursor = 0usize;

    while let Some(found) = find(bytes, cursor, b"stream") {
        let dict_start = found.saturating_sub(512);
        let dict = &bytes[dict_start..found];
        let flate = contains(dict, b"/FlateDecode");
        let mut body_start = found + b"stream".len();
        // The keyword is followed by CRLF or LF; either way the payload starts after it.
        if bytes.get(body_start) == Some(&b'\r') {
            body_start += 1;
        }
        if bytes.get(body_start) == Some(&b'\n') {
            body_start += 1;
        }
        let Some(end) = find(bytes, body_start, b"endstream") else {
            break;
        };
        let raw = &bytes[body_start..end];
        cursor = end + b"endstream".len();

        let decoded = if flate {
            match inflate(raw) {
                Some(text) => text,
                None => continue,
            }
        } else {
            raw.to_vec()
        };
        let text = text_ops(&decoded);
        if text.trim().is_empty() {
            continue;
        }
        page += 1;
        sections.push(Section {
            locator: format!("page:{page}"),
            text: text.trim().to_string(),
        });
    }

    if sections.is_empty() {
        // No parseable stream: fall back to whatever literal strings the file contains, so a
        // caller sees something rather than an empty index.
        let text = text_ops(bytes);
        if !text.trim().is_empty() {
            sections.push(Section {
                locator: "page:1".to_string(),
                text: text.trim().to_string(),
            });
        }
    }
    sections
}

fn inflate(raw: &[u8]) -> Option<Vec<u8>> {
    use std::io::Read;
    let mut decoder = flate2::read::ZlibDecoder::new(raw);
    let mut out = Vec::new();
    match decoder.read_to_end(&mut out) {
        Ok(_) if !out.is_empty() => Some(out),
        _ => None,
    }
}

/// The `BT … ET` text operators: literal strings shown by `Tj`, and arrays shown by `TJ`.
fn text_ops(bytes: &[u8]) -> String {
    let mut out = String::new();
    let mut i = 0usize;
    while i < bytes.len() {
        match bytes[i] {
            b'(' => {
                let (text, next) = literal_string(bytes, i + 1);
                out.push_str(&text);
                i = next;
            }
            b'T' if i + 1 < bytes.len() => {
                match bytes[i + 1] {
                    // Td, TD, T* and ET are all a move: a line break is close enough for a chunk.
                    b'd' | b'D' | b'*' | b'E' => {
                        out.push('\n');
                        i += 2;
                    }
                    _ => i += 1,
                }
            }
            _ => i += 1,
        }
    }
    out
}

/// A PDF literal string: `\n`, `\r`, `\t`, `\\`, `\(`, `\)` and three-digit octal escapes.
fn literal_string(bytes: &[u8], start: usize) -> (String, usize) {
    let mut out = String::new();
    let mut i = start;
    let mut depth = 1usize;
    while i < bytes.len() {
        match bytes[i] {
            b'\\' if i + 1 < bytes.len() => {
                let next = bytes[i + 1];
                match next {
                    b'n' => out.push('\n'),
                    b'r' => out.push('\r'),
                    b't' => out.push('\t'),
                    b'b' | b'f' => {}
                    b'0'..=b'7' => {
                        let mut value = 0u32;
                        let mut used = 0usize;
                        while used < 3 {
                            match bytes.get(i + 1 + used) {
                                Some(d @ b'0'..=b'7') => {
                                    value = value * 8 + (d - b'0') as u32;
                                    used += 1;
                                }
                                _ => break,
                            }
                        }
                        if let Some(ch) = char::from_u32(value) {
                            out.push(ch);
                        }
                        i += used;
                    }
                    other => out.push(other as char),
                }
                i += 2;
            }
            b'(' => {
                depth += 1;
                out.push('(');
                i += 1;
            }
            b')' => {
                depth -= 1;
                if depth == 0 {
                    return (out, i + 1);
                }
                out.push(')');
                i += 1;
            }
            other => {
                out.push(other as char);
                i += 1;
            }
        }
    }
    (out, i)
}

fn find(haystack: &[u8], from: usize, needle: &[u8]) -> Option<usize> {
    if from >= haystack.len() || needle.is_empty() {
        return None;
    }
    haystack[from..]
        .windows(needle.len())
        .position(|window| window == needle)
        .map(|offset| from + offset)
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    find(haystack, 0, needle).is_some()
}

// ------------------------------------------------------------------- chunking

/// Split sections into overlapping chunks, keeping each chunk's locator.
pub fn chunk_sections(sections: &[Section]) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    for section in sections {
        let chars: Vec<char> = section.text.chars().collect();
        if chars.len() <= CHUNK_CHARS {
            out.push((section.locator.clone(), section.text.clone()));
            continue;
        }
        let mut start = 0usize;
        while start < chars.len() {
            let end = (start + CHUNK_CHARS).min(chars.len());
            let text: String = chars[start..end].iter().collect();
            out.push((section.locator.clone(), text));
            if end == chars.len() {
                break;
            }
            start = end - CHUNK_OVERLAP.min(end - start);
        }
    }
    out
}

// ------------------------------------------------------------------ embeddings

/// Whatever turns text into vectors. Async because the real one is an HTTP call.
#[async_trait]
pub trait EmbeddingProvider: Send + Sync {
    fn model(&self) -> &str;
    fn dimension(&self) -> usize;
    async fn embed(&self, texts: &[String]) -> Result<Vec<Vec<f32>>, String>;
}

/// Offline, deterministic, and honest about it: feature hashing over words and character
/// 4-grams. Two texts that share vocabulary land near each other; two texts that mean the same
/// thing with different words do not. That is a lexical retriever wearing a vector's clothes, and
/// it exists so the tests and a keyless install work.
pub struct DeterministicHashEmbedder;

impl DeterministicHashEmbedder {
    fn hash(text: &str) -> u64 {
        // FNV-1a: stable across processes and platforms, which is the whole point.
        let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
        for byte in text.as_bytes() {
            hash ^= *byte as u64;
            hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
        }
        hash
    }

    fn vector(text: &str) -> Vec<f32> {
        let mut out = vec![0.0f32; HASH_DIM];
        let lower = text.to_ascii_lowercase();
        for word in lower.split(|c: char| !c.is_alphanumeric()) {
            if word.len() < 2 {
                continue;
            }
            let index = (Self::hash(word) % HASH_DIM as u64) as usize;
            out[index] += 1.0;
        }
        let chars: Vec<char> = lower.chars().collect();
        for window in chars.windows(4) {
            let gram: String = window.iter().collect();
            let index = (Self::hash(&gram) % HASH_DIM as u64) as usize;
            // Weighted below whole words: character grams catch morphology ("invoice"/"invoices"),
            // but at equal weight they drown the word signal, and a chunk that merely shares
            // letters with the query outranks one that shares its subject.
            out[index] += 0.25;
        }
        normalize(&mut out);
        out
    }
}

#[async_trait]
impl EmbeddingProvider for DeterministicHashEmbedder {
    fn model(&self) -> &str {
        "deterministic-hash-256"
    }

    fn dimension(&self) -> usize {
        HASH_DIM
    }

    async fn embed(&self, texts: &[String]) -> Result<Vec<Vec<f32>>, String> {
        Ok(texts.iter().map(|text| Self::vector(text)).collect())
    }
}

/// Any OpenAI-compatible `/v1/embeddings` endpoint.
pub struct HttpEmbeddingProvider {
    url: String,
    model: String,
    api_key: Option<String>,
    client: reqwest::Client,
}

impl HttpEmbeddingProvider {
    pub fn new(url: impl Into<String>, model: impl Into<String>, api_key: Option<String>) -> Self {
        Self {
            url: url.into(),
            model: model.into(),
            api_key,
            client: reqwest::Client::new(),
        }
    }
}

#[async_trait]
impl EmbeddingProvider for HttpEmbeddingProvider {
    fn model(&self) -> &str {
        &self.model
    }

    fn dimension(&self) -> usize {
        0
    }

    async fn embed(&self, texts: &[String]) -> Result<Vec<Vec<f32>>, String> {
        let mut request = self
            .client
            .post(&self.url)
            .json(&json!({ "model": self.model, "input": texts }));
        if let Some(key) = &self.api_key {
            request = request.bearer_auth(key);
        }
        let response = request
            .send()
            .await
            .map_err(|e| format!("POST {}: {e}", self.url))?;
        let status = response.status();
        let body: Value = response
            .json()
            .await
            .map_err(|e| format!("{} answered non-JSON: {e}", self.url))?;
        if !status.is_success() {
            return Err(format!("{} answered {status}: {body}", self.url));
        }
        let data = body
            .get("data")
            .and_then(Value::as_array)
            .ok_or_else(|| format!("{} answered without `data`", self.url))?;
        let mut out = Vec::with_capacity(data.len());
        for item in data {
            let vector = item
                .get("embedding")
                .and_then(Value::as_array)
                .ok_or_else(|| format!("{} answered a row without `embedding`", self.url))?;
            out.push(
                vector
                    .iter()
                    .map(|value| value.as_f64().unwrap_or(0.0) as f32)
                    .collect(),
            );
        }
        if out.len() != texts.len() {
            return Err(format!(
                "{} returned {} vectors for {} inputs",
                self.url,
                out.len(),
                texts.len()
            ));
        }
        Ok(out)
    }
}

/// The provider a deployment gets: HTTP when configured, deterministic otherwise.
pub fn provider_from_env() -> Box<dyn EmbeddingProvider> {
    match std::env::var("HTN_EMBEDDING_URL") {
        Ok(url) if !url.trim().is_empty() => {
            let model = std::env::var("HTN_EMBEDDING_MODEL")
                .unwrap_or_else(|_| "text-embedding-3-small".to_string());
            let key = std::env::var("HTN_EMBEDDING_KEY").ok();
            Box::new(HttpEmbeddingProvider::new(url, model, key))
        }
        _ => Box::new(DeterministicHashEmbedder),
    }
}

fn normalize(vector: &mut [f32]) {
    let norm = vector.iter().map(|v| v * v).sum::<f32>().sqrt();
    if norm > 0.0 {
        for value in vector.iter_mut() {
            *value /= norm;
        }
    }
}

pub fn cosine(a: &[f32], b: &[f32]) -> f32 {
    if a.len() != b.len() || a.is_empty() {
        return 0.0;
    }
    let mut dot = 0.0f32;
    let mut na = 0.0f32;
    let mut nb = 0.0f32;
    for i in 0..a.len() {
        dot += a[i] * b[i];
        na += a[i] * a[i];
        nb += b[i] * b[i];
    }
    if na == 0.0 || nb == 0.0 {
        return 0.0;
    }
    dot / (na.sqrt() * nb.sqrt())
}

/// Function words that carry no retrieval signal. Without this, a query like "TDS on the taxable
/// value" scores "on" and "the" as highly as "TDS", and a longer chunk that happens to contain the
/// answer loses to a shorter one that only contains the prepositions.
const STOPWORDS: [&str; 24] = [
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "is", "are", "was", "were",
    "be", "by", "with", "as", "it", "this", "that", "from", "into",
];

/// A BM25-shaped term-overlap score without a corpus: `tf / (tf + 1.2)` summed over the query's
/// distinct terms, divided by a length penalty. Normalised across candidates by the caller.
pub fn lexical_score(query: &str, text: &str) -> f32 {
    let terms: Vec<String> = query
        .to_ascii_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|term| term.len() > 1 && !STOPWORDS.contains(term))
        .map(str::to_string)
        .collect();
    if terms.is_empty() {
        return 0.0;
    }
    let haystack = text.to_ascii_lowercase();
    let words: Vec<&str> = haystack
        .split(|c: char| !c.is_alphanumeric())
        .filter(|word| !word.is_empty())
        .collect();
    if words.is_empty() {
        return 0.0;
    }
    let mut total = 0.0f32;
    for term in &terms {
        let tf = words.iter().filter(|word| *word == term).count() as f32;
        if tf > 0.0 {
            total += tf / (tf + 1.2);
        }
    }
    total / (1.0 + (words.len() as f32).ln() / 10.0)
}

/// Hybrid retrieval over chunks the caller already scoped.
///
/// The weights are the spec's: 0.75 cosine, 0.25 lexical, with the lexical half normalised across
/// the candidate set so a long chunk cannot win on length alone.
pub fn rank(
    chunks: &[KnowledgeChunkRow],
    query_vector: &[f32],
    query: &str,
    top_k: usize,
) -> Vec<KnowledgeMatch> {
    let mut scored: Vec<(KnowledgeChunkRow, f32, f32)> = Vec::with_capacity(chunks.len());
    let mut max_lexical = 0.0f32;
    for chunk in chunks {
        let vector: Vec<f32> = serde_json::from_str(&chunk.embedding_json).unwrap_or_default();
        let cosine_score = cosine(query_vector, &vector).max(0.0);
        let lexical = lexical_score(query, &chunk.content_text);
        max_lexical = max_lexical.max(lexical);
        scored.push((chunk.clone(), cosine_score, lexical));
    }
    let mut matches: Vec<KnowledgeMatch> = scored
        .into_iter()
        .map(|(chunk, cosine_score, lexical)| {
            let normalised = if max_lexical > 0.0 {
                lexical / max_lexical
            } else {
                0.0
            };
            KnowledgeMatch {
                chunk_id: chunk.chunk_id,
                source_id: chunk.source_id,
                source_bb_uri: chunk.source_bb_uri,
                locator: chunk.locator,
                score: 0.75 * cosine_score + 0.25 * normalised,
                cosine: cosine_score,
                lexical: normalised,
                content_text: chunk.content_text,
            }
        })
        .collect();
    matches.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    matches.truncate(top_k.max(1));
    matches
}

// ---------------------------------------------------------------------- ingest

/// What an ingest produced.
#[derive(Clone, Debug)]
pub struct Ingested {
    pub source: KnowledgeSourceRow,
    pub chunks: usize,
}

/// Chunk, embed and store one blob's text.
#[allow(clippy::too_many_arguments)]
pub async fn ingest(
    db: &crate::db::Db,
    provider: &dyn EmbeddingProvider,
    tenant: &str,
    source_id: &str,
    source_bb_uri: &str,
    title: &str,
    mime_type: &str,
    sensitivity: Sensitivity,
    bytes: &[u8],
    now_ms: i64,
) -> Result<Ingested, String> {
    if sensitivity == Sensitivity::Private {
        return Err(
            "PRIVACY_VIOLATION: a PRIVATE blob may not be indexed. Run `pii-tokenizer.wasm` or \
             `export-repro` first and ingest the downgraded output."
                .to_string(),
        );
    }
    let sections = extract_text(bytes, mime_type)?;
    let pieces = chunk_sections(&sections);
    if pieces.is_empty() {
        return Err("the blob produced no chunks".to_string());
    }
    let texts: Vec<String> = pieces.iter().map(|(_, text)| text.clone()).collect();
    let vectors = provider
        .embed(&texts)
        .await
        .map_err(|e| format!("embedding: {e}"))?;

    let mut rows: Vec<KnowledgeChunkRow> = Vec::with_capacity(pieces.len());
    for (index, ((locator, text), vector)) in pieces.iter().zip(vectors.iter()).enumerate() {
        let embedding_json = serde_json::to_string(vector).map_err(|e| e.to_string())?;
        rows.push(KnowledgeChunkRow {
            chunk_id: format!("{source_id}#{index}"),
            source_id: source_id.to_string(),
            tenant_id: tenant.to_string(),
            source_bb_uri: source_bb_uri.to_string(),
            sensitivity: sensitivity.label().to_string(),
            chunk_index: index as i64,
            locator: locator.clone(),
            content_text: text.clone(),
            embedding_json,
            metadata_json: json!({ "chars": text.chars().count() }).to_string(),
        });
    }
    db.put_chunks(&rows)
        .await
        .map_err(|e| format!("storing chunks: {e}"))?;

    let source = KnowledgeSourceRow {
        source_id: source_id.to_string(),
        tenant_id: tenant.to_string(),
        source_bb_uri: source_bb_uri.to_string(),
        title: title.to_string(),
        mime_type: mime_type.to_string(),
        sensitivity: sensitivity.label().to_string(),
        chunk_count: rows.len() as i64,
        embedding_model: provider.model().to_string(),
        created_at_ms: now_ms,
    };
    db.put_knowledge_source(&source)
        .await
        .map_err(|e| format!("storing the source: {e}"))?;
    Ok(Ingested {
        source,
        chunks: rows.len(),
    })
}

/// The sensitivities a caller may see. `PRIVATE` is never indexed, but the filter is written as if
/// it might be, so enabling it later is a policy change rather than a query change.
pub fn allowed_sensitivities(can_read_private: bool) -> Vec<&'static str> {
    if can_read_private {
        vec!["PUBLIC", "INTERNAL", "PRIVATE"]
    } else {
        vec!["PUBLIC", "INTERNAL"]
    }
}

/// Search one tenant's chunks.
pub async fn search(
    db: &crate::db::Db,
    provider: &dyn EmbeddingProvider,
    tenant: &str,
    query: &str,
    top_k: usize,
    source_bb_uri: Option<&str>,
    can_read_private: bool,
) -> Result<Vec<KnowledgeMatch>, String> {
    let allowed = allowed_sensitivities(can_read_private);
    let chunks: Vec<KnowledgeChunkRow> = db
        .chunks_for_tenant(tenant)
        .await
        .map_err(|e| format!("reading chunks: {e}"))?
        .into_iter()
        .filter(|chunk| allowed.contains(&chunk.sensitivity.as_str()))
        .filter(|chunk| {
            source_bb_uri
                .map(|uri| chunk.source_bb_uri == uri)
                .unwrap_or(true)
        })
        .collect();
    if chunks.is_empty() {
        return Ok(Vec::new());
    }
    let query_vector = provider
        .embed(&[query.to_string()])
        .await
        .map_err(|e| format!("embedding the query: {e}"))?
        .into_iter()
        .next()
        .ok_or_else(|| "the embedder returned no vector".to_string())?;
    Ok(rank(&chunks, &query_vector, query, top_k))
}

/// Group a match list by source, for a caller that wants "which documents".
pub fn by_source(matches: &[KnowledgeMatch]) -> HashMap<String, usize> {
    let mut out: HashMap<String, usize> = HashMap::new();
    for item in matches {
        *out.entry(item.source_bb_uri.clone()).or_insert(0) += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn markdown_sections_keep_their_heading() {
        let sections = extract_markdown("# Title\n\nintro text\n\n## Rules\n\nrule one\n");
        assert_eq!(sections[0].locator, "section:intro");
        assert_eq!(sections[1].locator, "section:Rules");
        assert!(sections[1].text.contains("rule one"));
    }

    #[test]
    fn chunking_overlaps_and_covers() {
        let text = "a".repeat(CHUNK_CHARS + 50);
        let chunks = chunk_sections(&[Section {
            locator: "section:x".to_string(),
            text,
        }]);
        assert_eq!(chunks.len(), 2);
        assert_eq!(chunks[0].1.chars().count(), CHUNK_CHARS);
        assert_eq!(
            chunks[1].1.chars().count(),
            CHUNK_OVERLAP + 50,
            "the second chunk starts at the overlap and runs to the end"
        );
    }

    #[tokio::test]
    async fn the_hash_embedder_is_deterministic_and_normalised() {
        let embedder = DeterministicHashEmbedder;
        let a = embedder.embed(&["vendor invoice".to_string()]).await.unwrap();
        let b = embedder.embed(&["vendor invoice".to_string()]).await.unwrap();
        assert_eq!(a, b);
        let norm: f32 = a[0].iter().map(|v| v * v).sum::<f32>().sqrt();
        assert!((norm - 1.0).abs() < 1e-4);
    }

    #[test]
    fn a_pdf_text_stream_is_read() {
        let pdf = b"%PDF-1.4\n1 0 obj\n<< /Length 60 >>\nstream\nBT /F1 12 Tf 72 720 Td (Hello vendor) Tj T* (Invoice 42) Tj ET\nendstream\nendobj\n";
        let sections = extract_pdf(pdf);
        assert_eq!(sections.len(), 1);
        assert_eq!(sections[0].locator, "page:1");
        assert!(sections[0].text.contains("Hello vendor"));
        assert!(sections[0].text.contains("Invoice 42"));
    }

    #[test]
    fn ranking_prefers_the_chunk_that_mentions_the_query() {
        let chunks = vec![
            KnowledgeChunkRow {
                chunk_id: "a".into(),
                source_id: "s".into(),
                tenant_id: "t".into(),
                source_bb_uri: "bb://sha256/aa".into(),
                sensitivity: "INTERNAL".into(),
                chunk_index: 0,
                locator: "page:1".into(),
                content_text: "GST is charged on the taxable value".into(),
                embedding_json: serde_json::to_string(
                    &DeterministicHashEmbedder::vector("GST is charged on the taxable value"),
                )
                .unwrap(),
                metadata_json: "{}".into(),
            },
            KnowledgeChunkRow {
                chunk_id: "b".into(),
                source_id: "s".into(),
                tenant_id: "t".into(),
                source_bb_uri: "bb://sha256/aa".into(),
                sensitivity: "INTERNAL".into(),
                chunk_index: 1,
                locator: "page:2".into(),
                content_text: "TDS applies to the taxable value, excluding GST".into(),
                embedding_json: serde_json::to_string(&DeterministicHashEmbedder::vector(
                    "TDS applies to the taxable value, excluding GST",
                ))
                .unwrap(),
                metadata_json: "{}".into(),
            },
        ];
        let query = "TDS on the taxable value";
        let vector = DeterministicHashEmbedder::vector(query);
        let matches = rank(&chunks, &vector, query, 2);
        assert_eq!(matches[0].chunk_id, "b", "{:?}", matches);
        assert!(matches[0].score > matches[1].score);
    }
}
