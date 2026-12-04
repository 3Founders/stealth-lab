// Reading a run's output file in the page (the right-hand canvas, and the deck's own "View").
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
}

export type ArtifactKind = "image" | "pdf" | "html" | "markdown" | "latex" | "csv" | "json" | "text" | "binary"

/** Extensions that are text even when the server sends no media type (outputs are often `octet-stream`). */
const TEXT_EXT = new Set([
  "txt", "log", "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "json", "yaml", "yml", "toml", "ini", "cfg",
  "sh", "ps1", "bat", "sql", "css", "xml", "svg", "r", "rb", "go", "rs", "java", "kt", "c", "h", "cpp", "hpp",
  "srt", "vtt", "bib", "ris", "org", "rst", "adoc",
])

/** What to render a file as. The name is the fallback: a Way can write a `.tex` and store it as octet-stream. */
export function artifactKind(file: Pick<ArtifactFile, "name" | "media_type" | "text">): ArtifactKind {
  const type = (file.media_type || "").toLowerCase().split(";")[0].trim()
  const ext = (file.name.match(/\.([a-z0-9]+)$/i)?.[1] || "").toLowerCase()
  if (type.startsWith("image/")) return "image"
  if (type === "application/pdf" || ext === "pdf") return "pdf"
  if (type === "text/html" || ext === "html" || ext === "htm") return "html"
  if (type === "text/markdown" || ext === "md" || ext === "markdown") return "markdown"
  if (type === "text/csv" || ext === "csv" || ext === "tsv") return "csv"
  if (type === "application/json" || ext === "json") return "json"
  if (type.includes("latex") || type.includes("x-tex") || ext === "tex" || ext === "latex") return "latex"
  if (type.startsWith("text/") || file.text || TEXT_EXT.has(ext)) return "text"
  return "binary"
}

/** The file's bytes, fetched as the signed-in session. A picture or a PDF comes back as a Blob (the page shows it from
 *  an object URL); everything else is read as text here, once, so a reader never fetches twice. */
export async function fetchArtifact(file: ArtifactFile): Promise<{ blob: Blob | null; text: string | null }> {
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
  if (kind === "image" || kind === "pdf") return { blob: await res.blob(), text: null }
  return { blob: null, text: await res.text() }
}
