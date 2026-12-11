import type { ArtifactFile } from "@/lib/chat/run-files"

export type ExtractCanvasOptions = {
  /** Also wrap Markdown / prose outputs as `.md` Canvas files (used for "Open in Canvas" and final-step auto-open). */
  includeMarkdown?: boolean
}

function makeSlug(stepTitle: string, order: number): string {
  return (
    (stepTitle || `step_${order}`)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_|_$/g, "")
      .slice(0, 48) || `step_${order}`
  )
}

function byteSize(text: string): number {
  if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(text).length
  return text.length
}

function makeFile(slug: string, order: number, ext: string, mediaType: string, text: string): ArtifactFile {
  const name = `${slug}.${ext}`
  return {
    name,
    media_type: mediaType,
    size_bytes: byteSize(text),
    text: true,
    url: `inline://step-${order}/${name}`,
    inlineText: text,
  }
}

/** Extract HTML from a closed or unclosed ```html fence, or raw <!doctype html> / <html> (even with leading prose). */
function extractHtml(raw: string): string | null {
  // 1) Fenced ```html ... ``` (closing fence optional so truncated LLM responses still render in Canvas)
  const fenced = raw.match(/```html?\s*\r?\n([\s\S]*?)(?:\r?\n?```|$)/i)
  if (fenced) {
    const inner = fenced[1].trim()
    if (/(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<style\b|<section\b|<div\b|<svg\b)/i.test(inner)) {
      return inner
    }
  }
  // 2) Raw HTML document, optionally preceded by a brief preamble line
  const docStart = raw.search(/(?:<!doctype\s+html\b|<html\b)/i)
  if (docStart >= 0) {
    const candidate = raw.slice(docStart).replace(/\r?\n?```\s*$/, "").trim()
    if (/<(?:body|style|head|section|div|h1|main|article|table)\b/i.test(candidate)) {
      return candidate
    }
  }
  return null
}

/** Extract LaTeX from a closed or unclosed ```latex / ```tex fence, or raw \documentclass (even with leading prose). */
function extractLatex(raw: string): string | null {
  const fenced = raw.match(/```(?:latex|tex)\s*\r?\n([\s\S]*?)(?:\r?\n?```|$)/i)
  if (fenced) {
    const inner = fenced[1].trim()
    if (/\\(?:documentclass|begin\{document\}|begin\{frame\}|section\*?\{)/.test(inner)) {
      return inner
    }
  }
  const docStart = raw.search(/\\documentclass\b/)
  if (docStart >= 0) {
    const candidate = raw.slice(docStart).replace(/\r?\n?```\s*$/, "").trim()
    if (/\\(?:begin\{document\}|begin\{frame\}|section\*?\{|usepackage)/.test(candidate)) {
      return candidate
    }
  }
  return null
}

/** Extract CSV from a ```csv fence or a multi-line tabular CSV block. */
function extractCsv(raw: string): string | null {
  const fenced = raw.match(/```csv\s*\r?\n([\s\S]*?)(?:\r?\n?```|$)/i)
  if (fenced) {
    const inner = fenced[1].trim()
    if (inner.split(/\r?\n/).filter((l) => l.trim()).length >= 2 && inner.includes(",")) {
      return inner
    }
  }
  const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)
  if (lines.length >= 3 && !lines[0].startsWith("#") && !lines[0].startsWith("{") && !lines[0].startsWith("[")) {
    const counts = lines.slice(0, 4).map((l) => (l.match(/,/g) || []).length)
    if (counts[0] >= 2 && counts.every((c) => c === counts[0])) {
      return lines.join("\n")
    }
  }
  return null
}

/**
 * If a step output is a JSON object (for example, a nested Way's output envelope like
 * `{"step_2": null, "step_3": "<!DOCTYPE html>..."}`), look for an embedded HTML/LaTeX/CSV deliverable
 * inside its string values before falling back to rendering the JSON tree in Canvas.
 */
function extractFromJson(raw: string, slug: string, order: number): ArtifactFile | null {
  const fenced = raw.match(/```json\s*\r?\n([\s\S]*?)(?:\r?\n?```|$)/i)
  const candidate = fenced ? fenced[1].trim() : raw.trim()
  if (!candidate.startsWith("{") && !candidate.startsWith("[")) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(candidate)
  } catch {
    return null
  }
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    const obj = parsed as Record<string, unknown>
    // Sandbox `/out` binary/PDF artifacts (`{ artifacts: [{ filename, content_type, b64 }] }`)
    if (Array.isArray(obj.artifacts)) {
      for (const art of obj.artifacts) {
        if (!art || typeof art !== "object") continue
        const a = art as Record<string, unknown>
        const fn = typeof a.filename === "string" ? a.filename.trim() : ""
        const ct = typeof a.content_type === "string" ? a.content_type.trim() : "application/octet-stream"
        const b64 = typeof a.b64 === "string" ? a.b64.trim() : ""
        if (fn && b64 && (ct === "application/pdf" || ct.startsWith("image/") || ct === "text/html")) {
          return {
            name: fn,
            media_type: ct,
            size_bytes: Math.floor((b64.length * 3) / 4),
            text: false,
            url: `data:${ct};base64,${b64}`,
          }
        }
      }
    }
    const entries = Object.entries(obj)
      .filter(([, v]) => typeof v === "string" && v.trim().length >= 40) as [string, string][]
    // Prefer later keys (e.g. step_3 over step_1) and explicit html/tex/csv suffixes
    const prioritized = [...entries].reverse()
    for (const [, val] of prioritized) {
      const html = extractHtml(val)
      if (html) return makeFile(slug, order, "html", "text/html", html)
      const tex = extractLatex(val)
      if (tex) return makeFile(slug, order, "tex", "application/x-tex", tex)
    }
    for (const [k, val] of prioritized) {
      if (/_csv$/i.test(k)) {
        const csv = extractCsv(val)
        if (csv) return makeFile(slug, order, "csv", "text/csv", csv)
      }
    }
  }
  return makeFile(slug, order, "json", "application/json", JSON.stringify(parsed, null, 2))
}

/**
 * Detect a Canvas-renderable document from a step's output text:
 * - HTML (closed/unclosed fence, raw, or wrapped inside a nested Way JSON envelope)
 * - LaTeX (closed/unclosed fence, raw, or wrapped inside a nested Way JSON envelope)
 * - JSON (fenced or raw object/array)
 * - CSV (fenced or multi-line tabular CSV)
 * - Markdown / prose (when `includeMarkdown` is true)
 */
export function extractCanvasDoc(
  rawOutput: string | undefined,
  stepTitle: string,
  order: number,
  options?: ExtractCanvasOptions,
): ArtifactFile | null {
  const raw = (rawOutput || "").trim()
  if (!raw || raw.length < 2) return null
  const slug = makeSlug(stepTitle, order)

  // 1) JSON envelope (nested Way outputs or structured JSON steps)
  const fromJson = extractFromJson(raw, slug, order)
  if (fromJson) return fromJson

  // 2) HTML (handles truncated/unclosed ```html fences and leading preamble)
  if (raw.length >= 30) {
    const html = extractHtml(raw)
    if (html) return makeFile(slug, order, "html", "text/html", html)
  }

  // 3) LaTeX (handles truncated/unclosed ```latex fences and leading preamble)
  if (raw.length >= 30) {
    const tex = extractLatex(raw)
    if (tex) return makeFile(slug, order, "tex", "application/x-tex", tex)
  }

  // 4) CSV
  if (raw.length >= 20) {
    const csv = extractCsv(raw)
    if (csv) return makeFile(slug, order, "csv", "text/csv", csv)
  }

  // 5) Markdown / prose deliverable (for explicit Open in Canvas or final-step auto-open)
  if (options?.includeMarkdown && raw.length >= 20) {
    const mdFence = raw.match(/^```(?:md|markdown)\s*\r?\n([\s\S]*?)(?:\r?\n?```|$)/i)
    const md = mdFence ? mdFence[1].trim() : raw
    return makeFile(slug, order, "md", "text/markdown", md)
  }

  return null
}

export function canvasDocHeading(file: ArtifactFile): string {
  switch (file.media_type) {
    case "text/html":
      return "HTML output"
    case "application/x-tex":
      return "LaTeX output"
    case "application/json":
      return "JSON output"
    case "application/pdf":
      return "PDF document"
    case "text/csv":
      return "CSV table"
    default:
      return "Canvas output"
  }
}
