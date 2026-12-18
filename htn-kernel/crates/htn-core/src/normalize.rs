//! Slice 31 — Web-platform runtime primitives:
//! 1. Forgiving `procedure.md` canonicalizer (HTML5-style error recovery & Level-0 stubs).
//! 2. Kernel wire normalizer (`<think>` strip, fence unwrap, deterministic JSON/HTML/LaTeX repair).
//! 3. RFC 9110 MIME sniffing & content negotiation (`media_type` + `Accept` matching).
//! 4. Layer 4 truncation continuation stitcher (suffix-prefix overlap trim + stall detector).
//! 5. Content-addressed step Action Cache key builder (with `strict_zdr`/`Private` `no-store` guard).
//! 6. Deterministic clock-injected Circuit Breaker for `A | B` fallback chains.

use std::collections::BTreeMap;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

// ---------------------------------------------------------------------------
// 1. Forgiving `procedure.md` Canonicalizer (Slice 31 #1)
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CanonicalizeResult {
    pub markdown: String,
    pub diagnostics: Vec<String>,
}

/// Deterministically normalize benign author/LLM syntax slips without rejecting valid intent.
///
/// Handles:
/// - YAML frontmatter (`--- ... ---`) -> canonical header lines
/// - `tool:` / `tool://` prefix inside `[tool][...]` brackets
/// - `- needs:` -> `- inputs:`
/// - 2-space or 4-space property indents -> canonical 3-space
/// - `# kell-template: <tpl>` embedded in prompt prose -> `- env: <tpl>`
/// - `- do:` on `[model]`/`[tool]` -> `- prompt:`; `- prompt:` on `[human]` -> `- do:`
/// - Level-0 bare steps (`3. Summarize findings`) -> `3. [Summarize findings][model][auto]`
/// - `[?]` / `TODO:` stub steps -> `[human][human:self]`
pub fn canonicalize_procedure_md(input: &str) -> CanonicalizeResult {
    let mut diagnostics = Vec::new();
    let normalized_nl = input.replace("\r\n", "\n").replace('\r', "\n");
    let raw_lines: Vec<&str> = normalized_nl.lines().collect();

    let mut idx = 0usize;
    let mut out_lines: Vec<String> = Vec::with_capacity(raw_lines.len() + 8);

    // 1. Convert leading YAML frontmatter into canonical header lines.
    if raw_lines.first().map(|l| l.trim()) == Some("---") {
        if let Some(end_rel) = raw_lines[1..].iter().position(|l| l.trim() == "---") {
            let fm_lines = &raw_lines[1..1 + end_rel];
            let mut title: Option<String> = None;
            let mut desc: Option<String> = None;
            let mut meta: Vec<String> = Vec::new();
            for fl in fm_lines {
                let t = fl.trim();
                if t.is_empty() || t.starts_with('#') {
                    continue;
                }
                if let Some((k, v)) = t.split_once(':') {
                    let key = k.trim().to_ascii_lowercase();
                    let val = v.trim().trim_matches('"').trim_matches('\'').to_string();
                    if val.is_empty() {
                        continue;
                    }
                    match key.as_str() {
                        "title" | "name" => title = Some(val),
                        "description" | "summary" => desc = Some(val),
                        "specializes" | "domain" => meta.push(format!("Specializes: {val}")),
                        "visibility" => meta.push(format!("Visibility: {val}")),
                        "pricing" => meta.push("Pricing: auto_paid".to_string()),
                        "data-class" | "data_class" => meta.push(format!("Data-Class: {val}")),
                        "inputs" | "needs" => meta.push(format!("Inputs: {val}")),
                        _ => {}
                    }
                }
            }
            if let Some(t) = title {
                out_lines.push(format!("# {t}"));
            }
            if let Some(d) = desc {
                out_lines.push(d);
            }
            out_lines.extend(meta);
            diagnostics.push("canonicalized YAML frontmatter to standard header lines".into());
            idx = 2 + end_rel;
        }
    }

    let mut in_steps = false;
    let mut current_step_kind = String::new();
    let mut pending_env: Option<String> = None;

    while idx < raw_lines.len() {
        let line = raw_lines[idx];
        let trimmed = line.trim();

        // Track section transitions.
        if trimmed.starts_with("## ") {
            if let Some(env_name) = pending_env.take() {
                out_lines.push(format!("   - env: {env_name}"));
            }
            in_steps = trimmed.eq_ignore_ascii_case("## steps");
            current_step_kind.clear();
            out_lines.push(line.to_string());
            idx += 1;
            continue;
        }

        // Pricing: free -> Pricing: auto_paid (platform-only pricing)
        if !in_steps && trimmed.to_ascii_lowercase().starts_with("pricing:") {
            let val = trimmed.split_once(':').map(|(_, v)| v.trim()).unwrap_or("");
            if !val.eq_ignore_ascii_case("auto_paid") {
                diagnostics.push("normalized Pricing header to auto_paid".into());
                out_lines.push("Pricing: auto_paid".to_string());
                idx += 1;
                continue;
            }
        }

        if in_steps {
            // Check if this is a step header line: `<coord>. <rest>`
            if let Some((coord, rest)) = split_step_header(trimmed) {
                if let Some(env_name) = pending_env.take() {
                    out_lines.push(format!("   - env: {env_name}"));
                }
                let (fixed_rest, kind, step_diags) = canonicalize_step_header(rest);
                current_step_kind = kind;
                diagnostics.extend(step_diags);
                out_lines.push(format!("{coord}. {fixed_rest}"));
                idx += 1;
                continue;
            }

            // Step property line: indented `- key: value`
            if (line.starts_with(' ') || line.starts_with('\t')) && trimmed.starts_with("- ") {
                let prop = trimmed.trim_start_matches("- ").trim();
                let mut fixed_prop = prop.to_string();
                if let Some((raw_k, raw_v)) = prop.split_once(':') {
                    let mut key = raw_k.trim().to_ascii_lowercase();
                    let val = raw_v.trim();
                    if key == "needs" {
                        key = "inputs".into();
                        diagnostics.push("normalized `- needs:` to `- inputs:`".into());
                    } else if key == "do" && matches!(current_step_kind.as_str(), "model" | "tool" | "agent") {
                        key = "prompt".into();
                        diagnostics.push("normalized `- do:` to `- prompt:` on automated step".into());
                    } else if key == "prompt" && current_step_kind == "human" {
                        key = "do".into();
                        diagnostics.push("normalized `- prompt:` to `- do:` on human step".into());
                    }
                    // Pave cowpath: `# kell-template: <name>` inside prompt -> `- env: <name>`
                    if key == "prompt" {
                        if let Some(tpl) = extract_kell_template(val) {
                            pending_env = Some(tpl.clone());
                            diagnostics.push(format!("promoted `# kell-template: {tpl}` to `- env: {tpl}`"));
                        }
                    }
                    fixed_prop = format!("{key}: {val}");
                }
                if !line.starts_with("   - ") {
                    diagnostics.push("normalized step property indentation to 3 spaces".into());
                }
                out_lines.push(format!("   - {fixed_prop}"));
                idx += 1;
                continue;
            }
        }

        out_lines.push(line.to_string());
        idx += 1;
    }

    if let Some(env_name) = pending_env.take() {
        out_lines.push(format!("   - env: {env_name}"));
    }

    CanonicalizeResult {
        markdown: out_lines.join("\n"),
        diagnostics,
    }
}

fn split_step_header(trimmed: &str) -> Option<(&str, &str)> {
    let dot = trimmed.find(". ")?;
    let coord = &trimmed[..dot];
    if coord.is_empty() || !coord.chars().next()?.is_ascii_digit() {
        return None;
    }
    if !coord
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '.')
    {
        return None;
    }
    Some((coord, trimmed[dot + 2..].trim()))
}

fn extract_brackets(s: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut rest = s.trim();
    while rest.starts_with('[') {
        if let Some(end) = rest.find(']') {
            parts.push(rest[1..end].to_string());
            rest = rest[end + 1..].trim_start();
        } else {
            break;
        }
    }
    parts
}

fn canonicalize_step_header(rest: &str) -> (String, String, Vec<String>) {
    let mut diags = Vec::new();
    let mut brackets = extract_brackets(rest);

    // Level-0 bare step: `Summarize findings` or `TODO: review findings`
    if brackets.is_empty() {
        let is_stub = rest.starts_with("TODO") || rest.contains("[?]");
        let clean_title = rest
            .trim_start_matches("TODO:")
            .trim_start_matches("TODO")
            .replace("[?]", "")
            .trim()
            .to_string();
        if is_stub {
            diags.push("expanded stub step to [human][human:self]".into());
            return (
                format!("[{clean_title}][human][human:self]"),
                "human".into(),
                diags,
            );
        }
        diags.push("expanded Level-0 bare step to [model][auto]".into());
        return (format!("[{clean_title}][model][auto]"), "model".into(), diags);
    }

    // Incomplete step with only `[Title]` -> default `[model][auto]` (or `[human][human:self]` for `[?]`)
    if brackets.len() == 1 {
        let title = brackets[0].trim();
        if title == "?" || title.starts_with("TODO") {
            diags.push("expanded incomplete stub step to [human][human:self]".into());
            return (format!("[{title}][human][human:self]"), "human".into(), diags);
        }
        diags.push("defaulted missing step kind/target to [model][auto]".into());
        return (format!("[{title}][model][auto]"), "model".into(), diags);
    }

    // `[Title][?]` -> `[Title][human][human:self]`
    if brackets.len() >= 2 && brackets[1].trim() == "?" {
        diags.push("expanded `[?]` step stub to [human][human:self]".into());
        return (
            format!("[{}][human][human:self]", brackets[0].trim()),
            "human".into(),
            diags,
        );
    }

    let kind = brackets[1].trim().to_ascii_lowercase();
    if kind == "tool" && brackets.len() >= 3 {
        let target = brackets[2].trim().to_string();
        let cleaned = target
            .strip_prefix("tool://")
            .or_else(|| target.strip_prefix("tool:"))
            .unwrap_or(&target)
            .to_string();
        if cleaned != target {
            brackets[2] = cleaned.clone();
            diags.push(format!("stripped `tool:` prefix from tool target `{target}` -> `{cleaned}`"));
        }
    }

    let rebuilt = brackets
        .iter()
        .map(|b| format!("[{b}]"))
        .collect::<Vec<_>>()
        .join("");
    (rebuilt, kind, diags)
}

fn extract_kell_template(prompt: &str) -> Option<String> {
    let marker = "# kell-template:";
    let pos = prompt.find(marker)?;
    let after = prompt[pos + marker.len()..].trim_start();
    let name: String = after
        .chars()
        .take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        .collect();
    if name.is_empty() { None } else { Some(name) }
}

// ---------------------------------------------------------------------------
// 2. Kernel Wire Normalizer (Slice 31 #2)
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct NormalizedOutput {
    pub content: String,
    pub media_type: String,
    pub extracted_reasoning: Option<String>,
    pub was_repaired: bool,
    pub partial: bool,
}

/// Strip `<think>...</think>` and `<thought>...</thought>` reasoning blocks, returning
/// `(clean_text, extracted_reasoning)`.
pub fn strip_think_tags(raw: &str) -> (String, Option<String>) {
    let mut out = String::with_capacity(raw.len());
    let mut reasoning = Vec::new();
    let mut rest = raw;

    loop {
        let open_think = rest.find("<think>");
        let open_thought = rest.find("<thought>");
        let next = match (open_think, open_thought) {
            (Some(a), Some(b)) => {
                if a <= b {
                    Some((a, "<think>", "</think>"))
                } else {
                    Some((b, "<thought>", "</thought>"))
                }
            }
            (Some(a), None) => Some((a, "<think>", "</think>")),
            (None, Some(b)) => Some((b, "<thought>", "</thought>")),
            (None, None) => None,
        };
        let Some((start, open_tag, close_tag)) = next else {
            out.push_str(rest);
            break;
        };
        out.push_str(&rest[..start]);
        let after_open = &rest[start + open_tag.len()..];
        if let Some(end) = after_open.find(close_tag) {
            reasoning.push(after_open[..end].trim().to_string());
            rest = &after_open[end + close_tag.len()..];
        } else {
            // Unclosed `<think>` (e.g. model truncated mid-thought)
            reasoning.push(after_open.trim().to_string());
            break;
        }
    }

    let joined_reasoning = if reasoning.is_empty() {
        None
    } else {
        Some(reasoning.join("\n\n"))
    };
    (out.trim().to_string(), joined_reasoning)
}

/// Unwrap outer markdown code fences (` ```json ... ``` `) if present.
pub fn unwrap_code_fence(raw: &str) -> String {
    let trimmed = raw.trim();
    if let Some(start) = trimmed.find("```") {
        let after = &trimmed[start + 3..];
        if let Some(nl) = after.find('\n') {
            let body = &after[nl + 1..];
            if let Some(end) = body.rfind("```") {
                return body[..end].trim().to_string();
            }
            return body.trim().to_string();
        }
    }
    trimmed.to_string()
}

/// Extract a clean `<!DOCTYPE html>...</html>` or `<html>...</html>` payload from prose.
pub fn extract_html_document(raw: &str) -> (String, bool) {
    let lower = raw.to_ascii_lowercase();
    let start = lower
        .find("<!doctype html")
        .or_else(|| lower.find("<html"));
    if let Some(s) = start {
        if let Some(e) = lower[s..].rfind("</html>") {
            return (raw[s..s + e + "</html>".len()].to_string(), false);
        }
        // Truncated HTML: auto-close cleanly
        let mut repaired = raw[s..].trim_end().to_string();
        if !lower[s..].contains("</body>") {
            repaired.push_str("\n</body>");
        }
        repaired.push_str("\n</html>");
        return (repaired, true);
    }
    (raw.trim().to_string(), false)
}

/// Deterministic JSON repair: removes trailing commas and closes unclosed strings/brackets/braces.
/// Returns `(repaired_json, was_repaired)`.
pub fn repair_json_str(raw: &str) -> (String, bool) {
    let unwrapped = unwrap_code_fence(raw);
    if serde_json::from_str::<Value>(&unwrapped).is_ok() {
        return (unwrapped, false);
    }

    // Isolate from first `{` or `[` if leading prose exists.
    let start = unwrapped
        .find(['{', '['])
        .unwrap_or(0);
    let candidate = unwrapped[start..].trim();

    let mut out = String::with_capacity(candidate.len() + 16);
    let mut stack: Vec<char> = Vec::new();
    let mut in_string = false;
    let mut escaped = false;

    for ch in candidate.chars() {
        if in_string {
            out.push(ch);
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if ch == '"' {
                in_string = false;
            }
            continue;
        }
        match ch {
            '"' => {
                in_string = true;
                out.push(ch);
            }
            '{' => {
                stack.push('}');
                out.push(ch);
            }
            '[' => {
                stack.push(']');
                out.push(ch);
            }
            '}' | ']' => {
                // Remove trailing comma before closing delimiter.
                trim_trailing_comma(&mut out);
                if stack.last() == Some(&ch) {
                    stack.pop();
                }
                out.push(ch);
            }
            _ => out.push(ch),
        }
    }

    if in_string {
        if escaped {
            out.pop();
        }
        out.push('"');
    }
    trim_trailing_comma(&mut out);
    // Drop dangling colon (e.g. `{"a":`) by inserting `null`.
    if out.trim_end().ends_with(':') {
        out.push_str(" null");
    }
    while let Some(closer) = stack.pop() {
        trim_trailing_comma(&mut out);
        out.push(closer);
    }

    (out, true)
}

fn trim_trailing_comma(buf: &mut String) {
    let trimmed_len = buf.trim_end().len();
    if trimmed_len > 0 && buf.as_bytes()[trimmed_len - 1] == b',' {
        buf.truncate(trimmed_len - 1);
    }
}

/// Escape unsafe LaTeX special characters inside `\texttt{...}` spans.
pub fn escape_latex_texttt(raw: &str) -> (String, bool) {
    let mut out = String::with_capacity(raw.len() + 32);
    let mut rest = raw;
    let mut changed = false;

    while let Some(pos) = rest.find("\\texttt{") {
        out.push_str(&rest[..pos + "\\texttt{".len()]);
        let after = &rest[pos + "\\texttt{".len()..];
        let mut depth = 1usize;
        let mut end_idx = None;
        let mut prev_bs = false;
        for (i, ch) in after.char_indices() {
            if prev_bs {
                prev_bs = false;
                continue;
            }
            match ch {
                '\\' => prev_bs = true,
                '{' => depth += 1,
                '}' => {
                    depth -= 1;
                    if depth == 0 {
                        end_idx = Some(i);
                        break;
                    }
                }
                _ => {}
            }
        }
        let Some(end) = end_idx else {
            out.push_str(after);
            return (out, changed);
        };
        let inner = &after[..end];
        let mut escaped_inner = String::with_capacity(inner.len() + 8);
        let mut chars = inner.chars().peekable();
        while let Some(c) = chars.next() {
            if c == '\\' {
                escaped_inner.push(c);
                if let Some(next_c) = chars.next() {
                    escaped_inner.push(next_c);
                }
                continue;
            }
            match c {
                '_' => {
                    escaped_inner.push_str("\\_");
                    changed = true;
                }
                '%' => {
                    escaped_inner.push_str("\\%");
                    changed = true;
                }
                '&' => {
                    escaped_inner.push_str("\\&");
                    changed = true;
                }
                '#' => {
                    escaped_inner.push_str("\\#");
                    changed = true;
                }
                '^' => {
                    escaped_inner.push_str("\\textasciicircum{}");
                    changed = true;
                }
                '~' => {
                    escaped_inner.push_str("\\textasciitilde{}");
                    changed = true;
                }
                _ => escaped_inner.push(c),
            }
        }
        out.push_str(&escaped_inner);
        out.push('}');
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    (out, changed)
}

/// Normalize raw step output according to its target `media_type` before committing to the blackboard.
pub fn normalize_step_output(raw: &str, target_media_type: Option<&str>, partial: bool) -> NormalizedOutput {
    let (cleaned, reasoning) = strip_think_tags(raw);
    let effective_mt = target_media_type
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| sniff_media_type_bytes(cleaned.as_bytes()).to_string());

    let (content, was_repaired) = match effective_mt.as_str() {
        mt if mt == "application/json" || mt.ends_with("+json") => repair_json_str(&cleaned),
        "text/html" => extract_html_document(&unwrap_code_fence(&cleaned)),
        "application/x-tex" | "text/x-tex" => escape_latex_texttt(&unwrap_code_fence(&cleaned)),
        _ => (cleaned, false),
    };

    NormalizedOutput {
        content,
        media_type: effective_mt,
        extracted_reasoning: reasoning,
        was_repaired,
        partial,
    }
}

// ---------------------------------------------------------------------------
// 3. RFC 9110 MIME Sniffing & Content Negotiation (Slice 31 #4)
// ---------------------------------------------------------------------------

/// Map common filename extensions to canonical MIME media types.
pub fn media_type_from_filename(name: &str) -> &'static str {
    let ext = name
        .rsplit('.')
        .next()
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "pdf" => "application/pdf",
        "html" | "htm" => "text/html",
        "json" => "application/json",
        "sarif" => "application/sarif+json",
        "md" | "markdown" => "text/markdown",
        "csv" => "text/csv",
        "tex" | "latex" => "application/x-tex",
        "txt" | "log" => "text/plain",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "svg" => "image/svg+xml",
        "diff" | "patch" => "text/x-diff",
        "py" => "text/x-python",
        "ts" | "tsx" => "text/typescript",
        "js" | "mjs" | "cjs" => "text/javascript",
        "sh" => "text/x-shellscript",
        "yaml" | "yml" => "application/yaml",
        "xml" => "application/xml",
        "zip" => "application/zip",
        _ => "application/octet-stream",
    }
}

/// Magic-byte + prefix sniffing for raw payloads.
pub fn sniff_media_type_bytes(bytes: &[u8]) -> &'static str {
    if bytes.starts_with(b"%PDF-") {
        return "application/pdf";
    }
    if bytes.starts_with(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]) {
        return "image/png";
    }
    if bytes.starts_with(&[0xFF, 0xD8, 0xFF]) {
        return "image/jpeg";
    }
    if bytes.len() >= 12 && &bytes[..4] == b"RIFF" && &bytes[8..12] == b"WEBP" {
        return "image/webp";
    }
    if bytes.starts_with(b"GIF87a") || bytes.starts_with(b"GIF89a") {
        return "image/gif";
    }
    if bytes.starts_with(&[b'P', b'K', 0x03, 0x04]) {
        return "application/zip";
    }
    if let Ok(text) = std::str::from_utf8(bytes) {
        let t = text.trim_start();
        let lower = t.get(..64).unwrap_or(t).to_ascii_lowercase();
        if lower.starts_with("<!doctype html") || lower.starts_with("<html") {
            return "text/html";
        }
        if lower.starts_with("\\documentclass") {
            return "application/x-tex";
        }
        if (t.starts_with('{') || t.starts_with('[')) && serde_json::from_str::<Value>(t).is_ok() {
            return "application/json";
        }
        return "text/markdown";
    }
    "application/octet-stream"
}

/// RFC 9110 `Accept` matching (supports exact `type/sub`, `type/*`, `*/*`, comma/pipe lists, `;q=`).
pub fn accepts_media_type(media_type: &str, accept_spec: &str) -> bool {
    let spec = accept_spec.trim();
    if spec.is_empty() {
        return true;
    }
    let mt = media_type.split(';').next().unwrap_or(media_type).trim().to_ascii_lowercase();
    let (mt_type, mt_sub) = mt.split_once('/').unwrap_or((mt.as_str(), "*"));
    for raw_range in spec.split([',', '|']) {
        let mut parts = raw_range.trim().split(';');
        let range = parts.next().unwrap_or("").trim().to_ascii_lowercase();
        if range.is_empty() {
            continue;
        }
        // Reject explicit q=0 exclusions per RFC 9110 §12.5.1
        let q_zero = parts.any(|p| {
            let kv = p.trim().to_ascii_lowercase();
            kv == "q=0" || kv == "q=0.0" || kv == "q=0.00" || kv == "q=0.000"
        });
        if q_zero {
            continue;
        }
        if range == "*/*" {
            return true;
        }
        if let Some((rt, rs)) = range.split_once('/') {
            if rt == mt_type && (rs == "*" || rs == mt_sub) {
                return true;
            }
        }
    }
    false
}

// ---------------------------------------------------------------------------
// 4. Layer 4 Truncation Continuation Stitcher (Slice 31 #9)
// ---------------------------------------------------------------------------

/// Deterministically stitch a continuation chunk onto a truncated prefix by trimming any
/// conversational preamble and longest suffix-prefix overlap (up to 200 chars).
/// Returns `(stitched, made_progress)`.
pub fn stitch_continuation(prefix: &str, continuation: &str) -> (String, bool) {
    let (clean_cont, _) = strip_think_tags(continuation);
    let mut chunk = clean_cont.trim_start();
    for preamble in [
        "Sure, here is the rest:",
        "Here is the continuation:",
        "Continuing from where I left off:",
        "Sure!",
    ] {
        if let Some(rest) = chunk.strip_prefix(preamble) {
            chunk = rest.trim_start();
        }
    }
    if chunk.is_empty() {
        return (prefix.to_string(), false);
    }

    // Detect suffix-prefix overlap (bounded to last 200 bytes on char boundaries).
    let tail_start = prefix.len().saturating_sub(200);
    let mut safe_start = tail_start;
    while safe_start < prefix.len() && !prefix.is_char_boundary(safe_start) {
        safe_start += 1;
    }
    let tail = &prefix[safe_start..];
    let mut overlap = 0usize;
    for (idx, _) in tail.char_indices() {
        let suffix = &tail[idx..];
        if chunk.starts_with(suffix) && suffix.len() > overlap {
            overlap = suffix.len();
            break;
        }
    }
    let appended = &chunk[overlap..];
    let trimmed_appended = appended.trim();
    if trimmed_appended.is_empty()
        || (trimmed_appended.len() >= 24 && prefix.trim_end().ends_with(trimmed_appended))
    {
        return (prefix.to_string(), false);
    }
    // Loop detector: if the entire appended chunk already appears verbatim in the last 400 chars, stall.
    let recent_start = prefix.len().saturating_sub(400);
    let mut safe_recent = recent_start;
    while safe_recent < prefix.len() && !prefix.is_char_boundary(safe_recent) {
        safe_recent += 1;
    }
    if appended.len() >= 24 && prefix[safe_recent..].contains(appended) {
        return (prefix.to_string(), false);
    }

    let mut stitched = String::with_capacity(prefix.len() + appended.len());
    stitched.push_str(prefix);
    stitched.push_str(appended);
    (stitched, true)
}

// ---------------------------------------------------------------------------
// 5. Content-Addressed Step Cache Key (Slice 31 #5)
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum CachePolicy {
    #[default]
    NoStore,
    Immutable,
    TtlSecs(u64),
}

impl CachePolicy {
    pub fn parse(raw: &str) -> Self {
        let s = raw.trim().to_ascii_lowercase();
        if s.is_empty() || s == "no-store" || s == "none" || s == "off" || s == "false" {
            return CachePolicy::NoStore;
        }
        if s == "immutable" || s == "forever" {
            return CachePolicy::Immutable;
        }
        if let Some(h) = s.strip_suffix('h').and_then(|v| v.parse::<u64>().ok()) {
            return CachePolicy::TtlSecs(h.saturating_mul(3600));
        }
        if let Some(m) = s.strip_suffix('m').and_then(|v| v.parse::<u64>().ok()) {
            return CachePolicy::TtlSecs(m.saturating_mul(60));
        }
        if let Some(d) = s.strip_suffix('d').and_then(|v| v.parse::<u64>().ok()) {
            return CachePolicy::TtlSecs(d.saturating_mul(86_400));
        }
        if let Some(sec) = s.strip_suffix('s').and_then(|v| v.parse::<u64>().ok()) {
            return CachePolicy::TtlSecs(sec);
        }
        s.parse::<u64>()
            .map(CachePolicy::TtlSecs)
            .unwrap_or(CachePolicy::NoStore)
    }
}

/// Compute a deterministic Action Cache key (`sha256` hex) for a step, or `None` when caching
/// is forbidden (`NoStore`, `strict_zdr`, `Private` inputs, `[human]`, or `commit: true`).
pub fn compute_step_cache_key(
    policy: CachePolicy,
    strict_zdr: bool,
    has_private_input: bool,
    is_human: bool,
    is_commit: bool,
    canonical_step_spec: &str,
    input_hashes: &BTreeMap<String, String>,
    target_digest: &str,
    env_digest: &str,
) -> Option<String> {
    if matches!(policy, CachePolicy::NoStore)
        || strict_zdr
        || has_private_input
        || is_human
        || is_commit
    {
        return None;
    }
    let mut hasher = Sha256::new();
    hasher.update(b"kell-ac-v1\0");
    hasher.update(canonical_step_spec.as_bytes());
    hasher.update(b"\0");
    for (k, v) in input_hashes {
        hasher.update(k.as_bytes());
        hasher.update(b"=");
        hasher.update(v.as_bytes());
        hasher.update(b"\n");
    }
    hasher.update(b"\0");
    hasher.update(target_digest.as_bytes());
    hasher.update(b"\0");
    hasher.update(env_digest.as_bytes());
    Some(format!("{:x}", hasher.finalize()))
}

#[derive(Clone, Debug)]
struct CachedStepEntry {
    output: Value,
    expires_at_ms: Option<u64>,
}

/// Bounded, thread-safe in-memory Action Cache for `- cache: <ttl> | immutable` steps (Slice 31 #5).
/// Callers must key entries with [`compute_step_cache_key`] so `strict_zdr`, `Private`, `Untrusted`,
/// `[human]`, and `commit: true` steps are never cached.
#[derive(Debug)]
pub struct StepActionCache {
    max_entries: usize,
    state: Mutex<(BTreeMap<String, CachedStepEntry>, std::collections::VecDeque<String>)>,
}

impl Default for StepActionCache {
    fn default() -> Self {
        Self::new(512)
    }
}

impl StepActionCache {
    pub fn new(max_entries: usize) -> Self {
        Self {
            max_entries: max_entries.max(1),
            state: Mutex::new((BTreeMap::new(), std::collections::VecDeque::new())),
        }
    }

    pub fn get(&self, key: &str, now_ms: u64) -> Option<Value> {
        let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let expired = match guard.0.get(key) {
            Some(entry) => entry.expires_at_ms.is_some_and(|exp| now_ms >= exp),
            None => return None,
        };
        if expired {
            guard.0.remove(key);
            guard.1.retain(|k| k != key);
            return None;
        }
        guard.0.get(key).map(|entry| entry.output.clone())
    }

    pub fn put(&self, key: String, output: Value, policy: CachePolicy, now_ms: u64) {
        let expires_at_ms = match policy {
            CachePolicy::NoStore => return,
            CachePolicy::Immutable => None,
            CachePolicy::TtlSecs(secs) => Some(now_ms.saturating_add(secs.saturating_mul(1_000))),
        };
        let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if guard.0.contains_key(&key) {
            guard.1.retain(|k| k != &key);
        }
        guard.0.insert(
            key.clone(),
            CachedStepEntry {
                output,
                expires_at_ms,
            },
        );
        guard.1.push_back(key);
        while guard.0.len() > self.max_entries {
            if let Some(oldest) = guard.1.pop_front() {
                guard.0.remove(&oldest);
            } else {
                break;
            }
        }
    }

    pub fn len(&self) -> usize {
        let guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        guard.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

// ---------------------------------------------------------------------------
// 6. Per-Endpoint Circuit Breaker (Slice 31 #3)
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Default)]
struct BreakerEntry {
    failures: u32,
    opened_at_ms: Option<u64>,
}

/// Thread-safe, clock-injected per-endpoint circuit breaker (`Closed` -> `Open` -> `HalfOpen`).
#[derive(Debug)]
pub struct CircuitBreakerRegistry {
    failure_threshold: u32,
    cooldown_ms: u64,
    entries: Mutex<BTreeMap<String, BreakerEntry>>,
}

impl CircuitBreakerRegistry {
    pub fn new(failure_threshold: u32, cooldown_ms: u64) -> Self {
        Self {
            failure_threshold: failure_threshold.max(1),
            cooldown_ms,
            entries: Mutex::new(BTreeMap::new()),
        }
    }

    pub fn allow(&self, endpoint: &str, now_ms: u64) -> bool {
        let guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        let Some(entry) = guard.get(endpoint) else {
            return true;
        };
        match entry.opened_at_ms {
            None => true,
            Some(opened) => now_ms.saturating_sub(opened) >= self.cooldown_ms,
        }
    }

    pub fn record_success(&self, endpoint: &str) {
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        guard.remove(endpoint);
    }

    pub fn record_failure(&self, endpoint: &str, now_ms: u64) {
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        let entry = guard.entry(endpoint.to_string()).or_default();
        entry.failures = entry.failures.saturating_add(1);
        if entry.failures >= self.failure_threshold {
            entry.opened_at_ms = Some(now_ms);
        }
    }
}

/// Deterministic idempotency key for mutating (`commit: true`) steps (Slice 31 #9 Layer 1).
pub fn step_idempotency_key(room_id: &str, coord: &str, attempt_epoch: u32) -> String {
    let mut hasher = Sha256::new();
    hasher.update(b"kell-idem-v1:");
    hasher.update(room_id.as_bytes());
    hasher.update(b":");
    hasher.update(coord.as_bytes());
    hasher.update(b":");
    hasher.update(attempt_epoch.to_string().as_bytes());
    format!("{:x}", hasher.finalize())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn canonicalizer_fixes_common_llm_slips_and_level0_stubs() {
        let raw = "---\ntitle: Quick Audit\nvisibility: public\npricing: free\n---\n\n## Steps\n1. [Ask repo][human][human:self]\n  - prompt: Give repo URL\n  - needs: Repo URL\n2. [Search][tool][tool:exa/web_search_exa]\n    - do: Find issues (# kell-template: kell-sec)\n3. Summarize findings\n";
        let res = canonicalize_procedure_md(raw);
        assert!(res.markdown.contains("# Quick Audit"));
        assert!(res.markdown.contains("Pricing: auto_paid"));
        assert!(res.markdown.contains("   - do: Give repo URL"));
        assert!(res.markdown.contains("   - inputs: Repo URL"));
        assert!(res.markdown.contains("2. [Search][tool][exa/web_search_exa]"));
        assert!(res.markdown.contains("   - prompt: Find issues (# kell-template: kell-sec)"));
        assert!(res.markdown.contains("   - env: kell-sec"));
        assert!(res.markdown.contains("3. [Summarize findings][model][auto]"));
        assert!(!res.diagnostics.is_empty());
    }

    #[test]
    fn wire_normalizer_strips_think_and_repairs_truncated_json() {
        let raw = "<think>planning...</think>\n```json\n{\"ok\": true, \"items\": [1, 2,\n```";
        let out = normalize_step_output(raw, Some("application/json"), true);
        assert_eq!(out.extracted_reasoning.as_deref(), Some("planning..."));
        assert!(out.was_repaired);
        assert!(out.partial);
        let parsed: Value = serde_json::from_str(&out.content).expect("repaired JSON must parse");
        assert_eq!(parsed["ok"], Value::Bool(true));
        assert_eq!(parsed["items"], serde_json::json!([1, 2]));
    }

    #[test]
    fn wire_normalizer_escapes_latex_texttt() {
        let (fixed, changed) = escape_latex_texttt("Use \\texttt{foo_bar & 100% ^2}");
        assert!(changed);
        assert_eq!(fixed, "Use \\texttt{foo\\_bar \\& 100\\% \\textasciicircum{}2}");
    }

    #[test]
    fn mime_sniffing_and_accept_negotiation() {
        assert_eq!(sniff_media_type_bytes(b"%PDF-1.7\n..."), "application/pdf");
        assert_eq!(sniff_media_type_bytes(b"<!DOCTYPE html><html></html>"), "text/html");
        assert_eq!(media_type_from_filename("findings.sarif"), "application/sarif+json");
        assert!(accepts_media_type("application/pdf", "text/markdown, application/*"));
        assert!(!accepts_media_type("application/pdf", "text/markdown, application/pdf;q=0"));
    }

    #[test]
    fn continuation_stitcher_trims_overlap_and_detects_loops() {
        let prefix = "{\"items\": [\"alpha\", \"beta\", \"gam";
        let cont = "Sure, here is the rest:\n\"beta\", \"gamma\"]}";
        let (stitched, progress) = stitch_continuation(prefix, cont);
        assert!(progress);
        assert_eq!(stitched, "{\"items\": [\"alpha\", \"beta\", \"gamma\"]}");

        let (_, stall) = stitch_continuation(
            "repeating block that keeps repeating forever and ever",
            "block that keeps repeating forever and ever",
        );
        assert!(!stall);
    }

    #[test]
    fn cache_key_forces_no_store_on_private_or_zdr() {
        let inputs = BTreeMap::from([("repo".into(), "abc123".into())]);
        assert!(compute_step_cache_key(
            CachePolicy::parse("24h"),
            false,
            false,
            false,
            false,
            "step2",
            &inputs,
            "t1",
            "e1"
        )
        .is_some());
        assert!(compute_step_cache_key(
            CachePolicy::parse("24h"),
            true,
            false,
            false,
            false,
            "step2",
            &inputs,
            "t1",
            "e1"
        )
        .is_none());
        assert!(compute_step_cache_key(
            CachePolicy::Immutable,
            false,
            true,
            false,
            false,
            "step2",
            &inputs,
            "t1",
            "e1"
        )
        .is_none());
    }

    #[test]
    fn circuit_breaker_opens_and_recovers_after_cooldown() {
        let cb = CircuitBreakerRegistry::new(2, 30_000);
        assert!(cb.allow("ep1", 1_000));
        cb.record_failure("ep1", 1_000);
        assert!(cb.allow("ep1", 1_100));
        cb.record_failure("ep1", 1_200);
        assert!(!cb.allow("ep1", 5_000));
        assert!(cb.allow("ep1", 32_000)); // Half-Open after cooldown
        cb.record_success("ep1");
        assert!(cb.allow("ep1", 32_100));
    }

    #[test]
    fn stitch_continuation_aborts_on_verbatim_repeat_stall() {
        let prefix = "Summary of findings: all 12 endpoints verified cleanly.";
        let repeat = "all 12 endpoints verified cleanly.";
        let (stitched, progress) = stitch_continuation(prefix, repeat);
        assert!(!progress);
        assert_eq!(stitched, prefix);
    }

    #[test]
    fn step_action_cache_enforces_ttl_immutable_nostore_and_lru_bound() {
        let cache = StepActionCache::new(2);
        cache.put("k_nostore".into(), serde_json::json!({"a": 1}), CachePolicy::NoStore, 1_000);
        assert!(cache.get("k_nostore", 1_001).is_none());

        cache.put("k_ttl".into(), serde_json::json!({"v": 1}), CachePolicy::TtlSecs(10), 1_000);
        assert_eq!(cache.get("k_ttl", 5_000), Some(serde_json::json!({"v": 1})));
        assert!(cache.get("k_ttl", 11_000).is_none());

        cache.put("k1".into(), serde_json::json!(1), CachePolicy::Immutable, 1_000);
        cache.put("k2".into(), serde_json::json!(2), CachePolicy::Immutable, 1_000);
        cache.put("k3".into(), serde_json::json!(3), CachePolicy::Immutable, 1_000);
        assert_eq!(cache.len(), 2);
        assert!(cache.get("k1", 99_999).is_none());
        assert_eq!(cache.get("k2", 99_999), Some(serde_json::json!(2)));
        assert_eq!(cache.get("k3", 99_999), Some(serde_json::json!(3)));
    }
}
