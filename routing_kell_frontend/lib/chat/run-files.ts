// Reading a run's output file in the page (the right-hand canvas).
//
// The bytes come from `/v1/goals/runs/<id>/artifacts/<name>?mode=view`, which answers inline with the file's real media
// type and `Content-Disposition: inline` (backend/app/submissions/api.py). It needs the bearer token, so every reader
// fetches through here and hands the page a blob URL -- an <img> or <embed> cannot send a header. A relative `url` is
// prefixed with the MCP origin: the site and the API are different hosts, so the bare path would 404 on kell.org.in.
import { MCP_ORIGIN } from "@/lib/connector"
import { getAccessToken } from "@/lib/session"

/** The shape a run reports for each file it produced (backend/app/execution/way_runs.py). */
export type ArtifactFile = {
  name: string
  url: string
  media_type?: string
  size_bytes?: number
  /** The server's own "this is text" hint, for a file whose media type says nothing. */
  text?: boolean
  /** Who made this file, from GET /v1/rooms/{id}/open `file_authors` (S09 3.2.2). */
  sha256?: string
  author?: { sub?: string; name?: string; username?: string; display_name?: string }
  /** In-memory text for HTML/LaTeX outputs returned directly in step text (opens straight in Canvas). */
  inlineText?: string
  /** Optional pre-rendered PDF URL for LaTeX outputs so Canvas displays the persisted PDF immediately. */
  pdfUrl?: string
}

export type ArtifactKind =
  | "image" | "pdf" | "html" | "openui" | "markdown" | "latex" | "csv" | "json" | "text" | "video" | "audio" | "binary"

/** Extensions that are text even when the server sends no media type (outputs are often `octet-stream`). */
const TEXT_EXT = new Set([
  "txt", "log", "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "json", "yaml", "yml", "toml", "ini", "cfg",
  "sh", "ps1", "bat", "sql", "css", "xml", "svg", "r", "rb", "go", "rs", "java", "kt", "c", "h", "cpp", "hpp",
  "srt", "vtt", "bib", "ris", "org", "rst", "adoc",
])

/** Media a browser can play, so a Way that makes a video or a voice-over ends by playing it (S02 §3.7). */
const VIDEO_EXT = new Set(["mp4", "webm", "mov", "m4v", "ogv", "mkv"])
const AUDIO_EXT = new Set(["mp3", "m4a", "wav", "ogg", "oga", "flac", "aac"])

/** What to render a file as. The name is the fallback: a Way can write a `.tex` and store it as octet-stream. A
 *  server-sent media type wins over the extension, which is what an `application/octet-stream` `.mov` needs. */
export function artifactKind(file: Pick<ArtifactFile, "name" | "media_type" | "text">): ArtifactKind {
  const type = (file.media_type || "").toLowerCase().split(";")[0].trim()
  const ext = (file.name.match(/\.([a-z0-9]+)$/i)?.[1] || "").toLowerCase()
  if (type.startsWith("image/")) return "image"
  if (type.startsWith("video/")) return "video"
  if (type.startsWith("audio/")) return "audio"
  if (type === "application/pdf" || ext === "pdf") return "pdf"
  if (type === "text/html" || ext === "html" || ext === "htm") return "html"
  if (type === "text/openui" || ext === "openui" || ext === "oui") return "openui"
  if (type === "text/markdown" || ext === "md" || ext === "markdown") return "markdown"
  if (type === "text/csv" || ext === "csv" || ext === "tsv") return "csv"
  if (type === "application/json" || ext === "json") return "json"
  if (type.includes("latex") || type.includes("x-tex") || ext === "tex" || ext === "latex") return "latex"
  if (type.startsWith("text/") || file.text || TEXT_EXT.has(ext)) return "text"
  // No media type worth trusting: the extension decides whether it is playable, before it falls back to a download.
  if (VIDEO_EXT.has(ext)) return "video"
  if (AUDIO_EXT.has(ext)) return "audio"
  // Extensionless outputs (e.g. `brief`, `summary`, `report`) often arrive as `application/octet-stream` with no
  // `text` flag even though they are plain Markdown/UTF-8 prose. Render them as Markdown unless explicitly marked
  // non-text (`file.text === false`); ArtifactView falls back to Download if the fetched bytes contain NULs.
  if (!ext && file.text !== false && (!type || type === "application/octet-stream")) return "markdown"
  return "binary"
}

/** Whether a kind is shown from a Blob object URL (an `<img>`, `<embed>`, `<video>`, `<audio>`) rather than as text. */
export function isBinaryKind(kind: ArtifactKind): boolean {
  return kind === "image" || kind === "pdf" || kind === "video" || kind === "audio"
}

/** The file's bytes, fetched as the signed-in session. A picture or a PDF comes back as a Blob (the page shows it from
 *  an object URL); everything else is read as text here, once, so a reader never fetches twice. */
export async function fetchArtifact(file: ArtifactFile): Promise<{ blob: Blob | null; text: string | null }> {
  if (typeof file.inlineText === "string") {
    return { blob: null, text: file.inlineText }
  }
  const base = file.url.startsWith("http") ? file.url : `${MCP_ORIGIN}${file.url}`
  const url = `${base}${base.includes("?") ? "&" : "?"}mode=view`
  const token = await getAccessToken()
  let res: Response
  try {
    res = await fetch(url, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    })
  } catch {
    throw new Error(`could not reach ${MCP_ORIGIN} — the request never got an answer`)
  }
  if (res.status === 401) throw new Error("sign in again to read this file")
  if (res.status === 402) throw new Error("this Way has not been bought on this account")
  if (!res.ok) throw new Error(`the file could not be read (${res.status})`)
  const kind = artifactKind(file)
  if (isBinaryKind(kind)) return { blob: await res.blob(), text: null }
  return { blob: null, text: await res.text() }
}

// --- a JSON reply written into a document ---------------------------------------------------------
//
// A Way's step often asks for `Output JSON: {...}` *and* declares a prose file (`produces: evidence_ledger.md`).
// The server applies `as_document` to those files (backend/app/submissions/artifacts.py): keys become headings, a list
// of objects a table, a list of scalars bullets. This is the same rule in the page, for a server that has not applied
// it yet — a deployment older than that change still sends the JSON envelope, and the canvas showed it as text
// (measured 2026-12-06 on run eb831d0c's final_gate_report.md). Same shape decisions, same fixtures in the tests, so
// the two cannot drift silently. The stored file and a download are untouched: this only changes what is drawn.

const PROSE_EXT = /\.(md|markdown|txt)$/i;

const humanise = (key: string): string => {
  const spaced = key.replace(/[_-]+/g, " ").trim();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1).toLowerCase();
};

const cell = (value: unknown): string => {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value).replace(/\|/g, "\\|").replace(/\r/g, "").replace(/\n/g, " ");
};

const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

function table(rows: Record<string, unknown>[], md: boolean): string[] {
  const keys: string[] = [];
  for (const row of rows) for (const k of Object.keys(row)) if (!keys.includes(k)) keys.push(k);
  if (!keys.length) return [];
  if (!md) return rows.map((row) => `- ${keys.map((k) => `${humanise(k)}: ${cell(row[k])}`).join(", ")}`);
  const head = `| ${keys.map(humanise).join(" | ")} |`;
  const rule = `|${keys.map(() => " --- ").join("|")}|`;
  return [head, rule, ...rows.map((row) => `| ${keys.map((k) => cell(row[k])).join(" | ")} |`)];
}

/** A list of objects whose values are too long for a table: one block per item, every value kept. */
function sections(rows: Record<string, unknown>[], md: boolean): string[] {
  const out: string[] = [];
  rows.forEach((row, i) => {
    const label = Object.values(row).map(cell).find((v) => v.length > 0) || `Item ${i + 1}`;
    out.push(md ? `### ${label}` : label, "", ...block(row, md), "");
  });
  return out;
}

function block(value: unknown, md: boolean): string[] {
  if (typeof value === "string") return value.trim() ? [value.trim()] : [];
  if (isObject(value)) {
    return Object.entries(value).map(([k, v]) => (md ? `- **${humanise(k)}:** ${cell(v)}` : `- ${humanise(k)}: ${cell(v)}`));
  }
  if (Array.isArray(value)) {
    if (value.length && value.every(isObject)) {
      const wide = value.some((row) => Object.values(row).some((v) => typeof v === "string" && v.length > 120));
      return wide ? sections(value, md) : table(value, md);
    }
    return value.map((v) => `- ${cell(v)}`);
  }
  return [cell(value)];
}

/** The JSON in `text` as the prose the step declared, or null when it is not a non-empty object or list. */
function asMarkdown(text: string, ext: string): string | null {
  let body: unknown;
  try { body = JSON.parse(text.trim()); } catch { return null; }
  const md = ext !== ".txt";
  if (isObject(body) && Object.keys(body).length) {
    const lines: string[] = [];
    for (const [key, value] of Object.entries(body)) {
      lines.push(md ? `## ${humanise(key)}` : humanise(key), "", ...block(value, md), "");
    }
    return `${lines.join("\n").trim()}\n`;
  }
  if (Array.isArray(body) && body.length) return `${block(body, md).join("\n").trim()}\n`;
  return null;
}

const FIRST_FENCE = /^```[^\n]*\n([\s\S]*?)\n[ \t]*```[ \t]*(?:\n+|$)/;

/** What to draw for a document the server sent: the text itself, or a JSON reply written as prose. */
export function asDocument(text: string, name: string): string {
  const ext = (name.match(/\.[a-z0-9]+$/i)?.[0] || "").toLowerCase();
  if (!PROSE_EXT.test(name)) return text;
  const whole = asMarkdown(text, ext);
  if (whole !== null) return whole;
  const stripped = text.replace(/^\s+/, "");
  const fenced = FIRST_FENCE.exec(stripped);
  if (fenced) {
    const out = asMarkdown(fenced[1], ext);
    if (out !== null) {
      const rest = stripped.slice(fenced[0].length).trim();
      return `${out.trimEnd()}${rest ? `\n\n${rest}` : ""}\n`;
    }
  }
  return text;
}
