import { BASE_URL } from "@/lib/api";
import { getAccessToken } from "@/lib/session";

export type LatexEngine = "auto" | "tectonic" | "pdflatex" | "xelatex";

export interface CompiledLatexResult {
  ok: boolean;
  engine: string;
  digest?: string;
  pdfBlob: Blob | null;
  cached: boolean;
  packagesDownloaded: string[];
  warnings: string[];
  error: string | null;
  logTail: string;
  durationMs: number;
}

const CLIENT_CACHE_MAX = 24;
const clientCache = new Map<string, CompiledLatexResult>();

function base64ToPdfBlob(b64: string): Blob {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  return new Blob([bytes], { type: "application/pdf" });
}

function cacheKey(source: string, engine: LatexEngine): string {
  return `${engine}\0${source}`;
}

export function clearLatexCompileCache(): void {
  clientCache.clear();
}

export async function compileLatexToPdf(
  source: string,
  opts?: { engine?: LatexEngine; title?: string; signal?: AbortSignal; bypassCache?: boolean },
): Promise<CompiledLatexResult> {
  const engine: LatexEngine = opts?.engine ?? "auto";
  const key = cacheKey(source, engine);
  if (!opts?.bypassCache) {
    const hit = clientCache.get(key);
    if (hit) return { ...hit, cached: true };
  }

  if (!BASE_URL) {
    return {
      ok: false,
      engine,
      pdfBlob: null,
      cached: false,
      packagesDownloaded: [],
      warnings: [],
      error: "LaTeX compiler endpoint is not configured.",
      logTail: "",
      durationMs: 0,
    };
  }

  const token = await getAccessToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json",
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  const res = await fetch(`${BASE_URL}/v1/latex/compile`, {
    method: "POST",
    headers,
    signal: opts?.signal,
    body: JSON.stringify({
      source,
      engine,
      title: opts?.title,
    }),
  });

  if (!res.ok) {
    let detail = `Compiler answered ${res.status}.`;
    try {
      const errJson = (await res.json()) as { detail?: string };
      if (typeof errJson?.detail === "string" && errJson.detail) detail = errJson.detail;
    } catch {
      // ignore non-JSON error body
    }
    return {
      ok: false,
      engine,
      pdfBlob: null,
      cached: false,
      packagesDownloaded: [],
      warnings: [],
      error: detail,
      logTail: "",
      durationMs: 0,
    };
  }

  const data = (await res.json()) as {
    ok?: boolean;
    engine?: string;
    digest?: string;
    pdf_base64?: string | null;
    cached?: boolean;
    packages_downloaded?: string[];
    warnings?: string[];
    error?: string | null;
    log_tail?: string;
    duration_ms?: number;
  };

  const pdfBlob = data.ok && data.pdf_base64 ? base64ToPdfBlob(data.pdf_base64) : null;
  const result: CompiledLatexResult = {
    ok: Boolean(data.ok && pdfBlob),
    engine: data.engine || engine,
    digest: data.digest,
    pdfBlob,
    cached: Boolean(data.cached),
    packagesDownloaded: Array.isArray(data.packages_downloaded) ? data.packages_downloaded : [],
    warnings: Array.isArray(data.warnings) ? data.warnings : [],
    error: data.ok ? null : data.error || "LaTeX compilation failed.",
    logTail: data.log_tail || "",
    durationMs: Number(data.duration_ms || 0),
  };

  if (result.ok) {
    if (clientCache.size >= CLIENT_CACHE_MAX) {
      const oldest = clientCache.keys().next().value;
      if (oldest !== undefined) clientCache.delete(oldest);
    }
    clientCache.set(key, result);
  }
  return result;
}
