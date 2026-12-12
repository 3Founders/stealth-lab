"""Server-side LaTeX-to-PDF compilation service for Kell Canvas.

Compiles arbitrary LaTeX documents inside an isolated sandbox (`kell-latex` on Agent37,
with automatic failover to Modal's LaTeX image) using:
  1. Tectonic (modern XeTeX engine that auto-downloads missing CTAN bundles on the fly),
  2. Standard `latexmk` / `pdflatex` / `xelatex` (with `-no-shell-escape` strictly enforced),
  3. An automatic CTAN package fetcher that detects `! LaTeX Error: File '<pkg>.sty' not found`
     (or `.cls`) in the TeX log, downloads the missing style/class from CTAN mirrors (running
     `tex *.ins` when needed), and retries compilation up to 3 rounds.

Results are deduplicated via singleflight and cached in an in-memory SHA-256 LRU so repeat
opens in Canvas return in <50ms without spinning a sandbox.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from app.services.sandbox_providers import SandboxError, run as run_in_sandbox

MAX_SOURCE_BYTES = 512 * 1024  # 512 KiB
MAX_AUX_FILES = 16
MAX_TOTAL_AUX_BYTES = 1024 * 1024  # 1 MiB
CACHE_MAX_ENTRIES = 64
CACHE_MAX_BYTES = 100 * 1024 * 1024  # 100 MiB

EngineChoice = Literal["auto", "tectonic", "pdflatex", "xelatex"]

_SAFE_AUX_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
_DOC_CLASS_RE = re.compile(r"\\documentclass\b")
_BEGIN_DOC_RE = re.compile(r"\\begin\{document\}")
_PDFLATEX_HINT_RE = re.compile(
    r"\\pdfoutput\s*=\s*1|\\usepackage(?:\[[^\]]*\])?\{(?:neurips_\d+|icml\d+|aaai\d+|cvpr|iclr\d+|cmap)\}",
    re.IGNORECASE,
)
_MISSING_FILE_RE = re.compile(
    r"(?:! LaTeX Error: File [`']([^'`\s]+(?:\.(?:sty|cls|def|clo|bbx|cbx|lbx)))['`] not found"
    r"|! I can't find file [`']([^'`\s]+(?:\.(?:sty|cls|def|tex)))['`])",
    re.IGNORECASE,
)


@dataclass
class LatexCompileResult:
    ok: bool
    engine: str
    digest: str
    pdf_base64: Optional[str] = None
    pdf_url: Optional[str] = None
    provider: Optional[str] = None
    cached: bool = False
    packages_downloaded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: Optional[str] = None
    log_tail: str = ""
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "engine": self.engine,
            "digest": self.digest,
            "pdf_base64": self.pdf_base64,
            "pdf_url": self.pdf_url,
            "provider": self.provider,
            "cached": self.cached,
            "packages_downloaded": list(self.packages_downloaded),
            "warnings": list(self.warnings),
            "error": self.error,
            "log_tail": self.log_tail,
            "duration_ms": self.duration_ms,
        }


def _sanitize_texttt_blocks(seg: str) -> str:
    """Escape bare ^, ~, &, _, %, # and math-only \\sim inside every \\texttt{...} block."""
    out: list[str] = []
    i = 0
    n = len(seg)
    needle = r"\texttt{"
    while i < n:
        pos = seg.find(needle, i)
        if pos == -1:
            out.append(seg[i:])
            break
        out.append(seg[i:pos])
        out.append(needle)
        j = pos + len(needle)
        depth = 1
        inner_chars: list[str] = []
        while j < n and depth > 0:
            ch = seg[j]
            if ch == "\\" and j + 1 < n:
                inner_chars.append(seg[j : j + 2])
                j += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            inner_chars.append(ch)
            j += 1
        inner = "".join(inner_chars)
        fixed = re.sub(r"\\sim(?![A-Za-z])", r"\\textasciitilde{}", inner)
        fixed = re.sub(r"(?<!\\)\^", r"\\textasciicircum{}", fixed)
        fixed = re.sub(r"(?<!\\)~", r"\\textasciitilde{}", fixed)
        fixed = re.sub(r"(?<!\\)&", r"\\&", fixed)
        fixed = re.sub(r"(?<!\\)_", r"\\_", fixed)
        fixed = re.sub(r"(?<!\\)%", r"\\%", fixed)
        fixed = re.sub(r"(?<!\\)#", r"\\#", fixed)
        out.append(fixed)
        if depth == 0:
            out.append("}")
        i = j
    return "".join(out)


def normalize_latex_source(source: str, title: Optional[str] = None) -> str:
    """Wrap bare LaTeX fragments in a clean article preamble; keep full documents intact."""
    text = _sanitize_texttt_blocks((source or "").replace("\r\n", "\n").replace("\r", "\n"))
    if _DOC_CLASS_RE.search(text):
        return text
    safe_title = re.sub(r"[\\{}$&#_%^~]", " ", (title or "").strip())
    title_block = f"\\title{{{safe_title}}}\n\\date{{}}\n" if safe_title else ""
    if _BEGIN_DOC_RE.search(text):
        return (
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,booktabs,hyperref,xcolor}\n"
            f"{title_block}"
            f"{text}\n"
        )
    maketitle = "\\maketitle\n\n" if safe_title else ""
    return (
        "\\documentclass[11pt]{article}\n"
        "\\usepackage[margin=1in]{geometry}\n"
        "\\usepackage{amsmath,amssymb,booktabs,hyperref,xcolor}\n"
        f"{title_block}"
        "\\begin{document}\n"
        f"{maketitle}"
        f"{text}\n"
        "\\end{document}\n"
    )


def parse_missing_packages(log: str) -> list[str]:
    """Extract unique missing `.sty`/`.cls`/`.def` filenames from a TeX compiler log."""
    seen: list[str] = []
    for match in _MISSING_FILE_RE.finditer(log or ""):
        name = (match.group(1) or match.group(2) or "").strip()
        if name and name not in seen and _SAFE_AUX_NAME.match(name):
            seen.append(name)
    return seen


def preferred_engine(source: str, engine: EngineChoice = "auto") -> str:
    if engine != "auto":
        return engine
    if _PDFLATEX_HINT_RE.search(source):
        return "pdflatex"
    return "tectonic"


def _validate_inputs(source: str, files: Optional[dict[str, str]]) -> dict[str, str]:
    if not source or not source.strip():
        raise ValueError("LaTeX source is empty.")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError(f"LaTeX source exceeds {MAX_SOURCE_BYTES // 1024} KiB limit.")
    clean_files: dict[str, str] = {}
    if files:
        if len(files) > MAX_AUX_FILES:
            raise ValueError(f"At most {MAX_AUX_FILES} auxiliary files are supported.")
        total = 0
        for name, content in files.items():
            if not isinstance(name, str) or not _SAFE_AUX_NAME.match(name) or ".." in name:
                raise ValueError(f"Invalid auxiliary filename: {name!r}")
            body = str(content or "")
            total += len(body.encode("utf-8"))
            if total > MAX_TOTAL_AUX_BYTES:
                raise ValueError(f"Auxiliary files exceed {MAX_TOTAL_AUX_BYTES // 1024} KiB limit.")
            clean_files[name] = body
    return clean_files


def _cache_key(source: str, engine: str, files: dict[str, str]) -> str:
    h = hashlib.sha256()
    h.update(engine.encode("utf-8"))
    h.update(b"\x00")
    h.update(source.encode("utf-8"))
    for k in sorted(files):
        h.update(b"\x00")
        h.update(k.encode("utf-8"))
        h.update(b"\x00")
        h.update(files[k].encode("utf-8"))
    return h.hexdigest()


# Self-contained compiler script executed inside the `kell-latex` sandbox.
# NOTE: Contains `tectonic`, `pdflatex`, `xelatex`, and `latexmk` tokens so
# `sandbox_providers._needs_latex()` routes it to the `kell-latex` template / Modal LaTeX image.
_LATEX_SANDBOX_SCRIPT = r'''
import json, os, re, shutil, subprocess, sys, urllib.parse, urllib.request

WORKDIR = "/workspace/tex_build"
OUTDIR = "/out"
os.makedirs(WORKDIR, exist_ok=True)
os.makedirs(OUTDIR, exist_ok=True)

payload = json.loads(sys.stdin.read() or "{}")
source = payload.get("source", "")
preferred = payload.get("preferred_engine", "tectonic")
allow_fallback = bool(payload.get("allow_fallback", True))
aux_files = payload.get("files") or {}

main_tex = os.path.join(WORKDIR, "main.tex")
with open(main_tex, "w", encoding="utf-8") as f:
    f.write(source)
for fname, fcontent in aux_files.items():
    if "/" not in fname and "\\" not in fname and ".." not in fname:
        with open(os.path.join(WORKDIR, fname), "w", encoding="utf-8") as f:
            f.write(fcontent)

MISSING_RE = re.compile(
    r"(?:! LaTeX Error: File [`']([^'`\s]+(?:\.(?:sty|cls|def|clo|bbx|cbx|lbx)))['`] not found"
    r"|! I can't find file [`']([^'`\s]+(?:\.(?:sty|cls|def|tex)))['`])",
    re.IGNORECASE,
)
WARNING_RE = re.compile(r"^(?:LaTeX|Package|Class)[^\n]*Warning:[^\n]*", re.MULTILINE)
CTAN_BASE = "https://mirrors.ctan.org"
CTAN_JSON = "https://ctan.org/json/2.0"

packages_downloaded = []
attempted_pkgs = set()


def parse_missing(log_text):
    out = []
    for m in MISSING_RE.finditer(log_text or ""):
        name = (m.group(1) or m.group(2) or "").strip()
        if name and name not in out and "/" not in name and ".." not in name:
            out.append(name)
    return out


def fetch_url(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "kell-latex-compiler/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            return None
        return resp.read()


def fetch_missing_from_ctan(filename):
    """Best-effort download of a missing .sty/.cls file from CTAN into WORKDIR."""
    if filename in attempted_pkgs or len(packages_downloaded) >= 6:
        return False
    attempted_pkgs.add(filename)
    stem = filename.rsplit(".", 1)[0]

    candidate_paths = []
    # 1. Direct CTAN package JSON lookup by stem
    try:
        raw = fetch_url(f"{CTAN_JSON}/pkg/{urllib.parse.quote(stem)}", timeout=12)
        if raw:
            info = json.loads(raw.decode("utf-8", errors="replace"))
            ctan = info.get("ctan") or {}
            path = ctan.get("path")
            if isinstance(path, str) and path.startswith("/"):
                candidate_paths.append(path.rstrip("/"))
    except Exception:
        pass

    # 2. CTAN search API fallback when stem != package name
    if not candidate_paths:
        try:
            q = urllib.parse.urlencode({"phrase": filename, "PKG": "true", "max": "3"})
            raw = fetch_url(f"{CTAN_JSON}/search?{q}", timeout=12)
            if raw:
                data = json.loads(raw.decode("utf-8", errors="replace"))
                for hit in (data.get("hits") or [])[:3]:
                    path = hit.get("path") or ""
                    if "/pkg/" in path:
                        pkg_id = path.split("/pkg/", 1)[1].strip("/")
                        p_raw = fetch_url(f"{CTAN_JSON}/pkg/{urllib.parse.quote(pkg_id)}", timeout=10)
                        if p_raw:
                            p_info = json.loads(p_raw.decode("utf-8", errors="replace"))
                            cpath = (p_info.get("ctan") or {}).get("path")
                            if isinstance(cpath, str) and cpath.startswith("/"):
                                candidate_paths.append(cpath.rstrip("/"))
        except Exception:
            pass

    for cpath in candidate_paths:
        # Try direct file download first
        for rel in (f"{cpath}/{filename}", f"{cpath}/tex/{filename}"):
            try:
                content = fetch_url(f"{CTAN_BASE}{rel}", timeout=15)
                if content and len(content) < 2 * 1024 * 1024:
                    with open(os.path.join(WORKDIR, filename), "wb") as f:
                        f.write(content)
                    packages_downloaded.append(filename)
                    return True
            except Exception:
                pass
        # Try .ins + .dtx generation when package ships only as dtx
        try:
            ins_bytes = fetch_url(f"{CTAN_BASE}{cpath}/{stem}.ins", timeout=12)
            dtx_bytes = fetch_url(f"{CTAN_BASE}{cpath}/{stem}.dtx", timeout=15)
            if ins_bytes and dtx_bytes:
                with open(os.path.join(WORKDIR, f"{stem}.ins"), "wb") as f:
                    f.write(ins_bytes)
                with open(os.path.join(WORKDIR, f"{stem}.dtx"), "wb") as f:
                    f.write(dtx_bytes)
                subprocess.run(
                    ["tex", "-interaction=nonstopmode", f"{stem}.ins"],
                    cwd=WORKDIR,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=20,
                    check=False,
                )
                if os.path.isfile(os.path.join(WORKDIR, filename)):
                    packages_downloaded.append(filename)
                    return True
        except Exception:
            pass

    return False


def run_engine(engine_name):
    pdf_path = os.path.join(WORKDIR, "main.pdf")
    if os.path.exists(pdf_path):
        os.remove(pdf_path)

    if engine_name == "tectonic":
        if not shutil.which("tectonic"):
            return False, "tectonic binary not installed in sandbox"
        cmd = ["tectonic", "--outdir", WORKDIR, main_tex]
    elif engine_name == "xelatex":
        if shutil.which("latexmk"):
            cmd = ["latexmk", "-xelatex", "-no-shell-escape", "-interaction=nonstopmode", "-file-line-error", "main.tex"]
        elif shutil.which("xelatex"):
            cmd = ["xelatex", "-no-shell-escape", "-interaction=nonstopmode", "-file-line-error", "main.tex"]
        else:
            return False, "xelatex binary not installed in sandbox"
    else:  # pdflatex
        if shutil.which("latexmk"):
            cmd = ["latexmk", "-pdf", "-no-shell-escape", "-interaction=nonstopmode", "-file-line-error", "main.tex"]
        elif shutil.which("pdflatex"):
            cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-file-line-error", "main.tex"]
        else:
            return False, "pdflatex binary not installed in sandbox"

    combined_log = ""
    for _round in range(4):
        try:
            proc = subprocess.run(
                cmd,
                cwd=WORKDIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=75,
                check=False,
            )
            out = (proc.stdout or b"").decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            out = f"LaTeX compilation timed out after 75s ({exc})"
            return False, out

        log_file = os.path.join(WORKDIR, "main.log")
        disk_log = ""
        if os.path.isfile(log_file):
            try:
                with open(log_file, "r", encoding="utf-8", errors="replace") as lf:
                    disk_log = lf.read()
            except Exception:
                pass
        combined_log = out + ("\n" + disk_log[-8000:] if disk_log else "")

        if os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 0:
            # If latexmk wasn't available, run a second pass for cross-references
            if engine_name in ("pdflatex", "xelatex") and cmd[0] != "latexmk":
                subprocess.run(cmd, cwd=WORKDIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45, check=False)
            return True, combined_log

        missing = parse_missing(combined_log)
        fetched_any = False
        for mfile in missing:
            if fetch_missing_from_ctan(mfile):
                fetched_any = True
        if not fetched_any:
            return False, combined_log

    return False, combined_log


engines = [preferred]
if allow_fallback:
    for alt in ("tectonic", "pdflatex", "xelatex"):
        if alt not in engines:
            engines.append(alt)

final_ok = False
final_engine = preferred
final_log = ""
for eng in engines:
    ok, log_text = run_engine(eng)
    final_engine = eng
    final_log = log_text
    if ok:
        final_ok = True
        break

if final_ok:
    shutil.copyfile(os.path.join(WORKDIR, "main.pdf"), os.path.join(OUTDIR, "document.pdf"))

warnings = []
for w in WARNING_RE.findall(final_log):
    w_clean = w.strip()
    if w_clean and w_clean not in warnings:
        warnings.append(w_clean[:240])
    if len(warnings) >= 12:
        break

error_msg = None
if not final_ok:
    err_lines = [ln.strip() for ln in final_log.splitlines() if ln.strip().startswith("!") or "error:" in ln.lower()]
    error_msg = "\n".join(err_lines[:6]) if err_lines else "LaTeX compilation failed; inspect the compiler log."

print(json.dumps({
    "ok": final_ok,
    "engine": final_engine,
    "packages_downloaded": packages_downloaded,
    "warnings": warnings,
    "error": error_msg,
    "log_tail": final_log[-6000:],
}))
'''


class _LatexCache:
    """Bounded in-memory SHA-256 LRU cache for compiled PDFs."""

    def __init__(self, max_entries: int = CACHE_MAX_ENTRIES, max_bytes: int = CACHE_MAX_BYTES) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._entries: OrderedDict[str, tuple[LatexCompileResult, int]] = OrderedDict()
        self._total_bytes = 0

    def get(self, key: str) -> Optional[LatexCompileResult]:
        hit = self._entries.get(key)
        if hit is None:
            return None
        self._entries.move_to_end(key)
        res, _ = hit
        return LatexCompileResult(
            ok=res.ok,
            engine=res.engine,
            digest=res.digest,
            pdf_base64=res.pdf_base64,
            provider=res.provider,
            cached=True,
            packages_downloaded=list(res.packages_downloaded),
            warnings=list(res.warnings),
            error=res.error,
            log_tail=res.log_tail,
            duration_ms=0,
        )

    def put(self, key: str, res: LatexCompileResult) -> None:
        if not res.ok or not res.pdf_base64:
            return
        size = len(res.pdf_base64)
        if size > self._max_bytes:
            return
        if key in self._entries:
            _, old_size = self._entries.pop(key)
            self._total_bytes -= old_size
        while (len(self._entries) >= self._max_entries or self._total_bytes + size > self._max_bytes) and self._entries:
            _, (_, evicted_size) = self._entries.popitem(last=False)
            self._total_bytes -= evicted_size
        self._entries[key] = (res, size)
        self._total_bytes += size

    def clear(self) -> None:
        self._entries.clear()
        self._total_bytes = 0


_CACHE = _LatexCache()
_IN_FLIGHT: dict[str, asyncio.Future[LatexCompileResult]] = {}


def clear_latex_cache() -> None:
    _CACHE.clear()


def get_cached_pdf_bytes(digest: str) -> Optional[bytes]:
    """Return raw PDF bytes for a compiled LaTeX digest if cached in memory."""
    clean = re.sub(r"[^a-fA-F0-9]", "", str(digest or ""))
    if len(clean) != 64:
        return None
    hit = _CACHE.get(clean.lower())
    if hit is None or not hit.ok or not hit.pdf_base64:
        return None
    try:
        return base64.b64decode(hit.pdf_base64)
    except Exception:
        return None


def cached_pdf_url_for_source(source: str, *, title: Optional[str] = None, engine: EngineChoice = "auto") -> Optional[str]:
    """Return the persisted/cached PDF URL for a LaTeX source if already compiled, without triggering a compile."""
    try:
        normalized = normalize_latex_source(source, title=title)
        digest = _cache_key(normalized, engine, {})
        hit = _CACHE.get(digest)
        if hit is not None and hit.ok and hit.pdf_url:
            return hit.pdf_url
    except Exception:
        pass
    return None


async def _persist_pdf_url(digest: str, pdf_b64: str) -> str:
    """Persist compiled PDF bytes to object storage (if configured) and return a directly-fetchable URL."""
    fallback = f"/v1/latex/pdf/{digest}.pdf"
    try:
        from app.services import object_storage

        store = object_storage.get_public_store()
        if store is not None:
            pdf_bytes = base64.b64decode(pdf_b64)
            sha, _locator = await store.put(pdf_bytes, content_type="application/pdf")
            pub = store.public_url(key=object_storage._key(sha))
            if pub:
                return pub
    except Exception:  # noqa: BLE001 -- fall back cleanly to the API route
        pass
    return fallback


async def compile_latex(
    source: str,
    *,
    engine: EngineChoice = "auto",
    title: Optional[str] = None,
    files: Optional[dict[str, str]] = None,
    timeout_s: int = 120,
) -> LatexCompileResult:
    """Compile LaTeX source to a standard PDF inside the isolated LaTeX sandbox."""
    clean_files = _validate_inputs(source, files)
    normalized = normalize_latex_source(source, title=title)
    chosen_engine = preferred_engine(normalized, engine)
    digest = _cache_key(normalized, engine, clean_files)

    cached = _CACHE.get(digest)
    if cached is not None:
        return cached

    inflight = _IN_FLIGHT.get(digest)
    if inflight is not None:
        return await asyncio.shield(inflight)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[LatexCompileResult] = loop.create_future()
    _IN_FLIGHT[digest] = fut
    started = time.monotonic()

    try:
        raw = await run_in_sandbox(
            language="python",
            script=_LATEX_SANDBOX_SCRIPT,
            stdin={
                "source": normalized,
                "preferred_engine": chosen_engine,
                "allow_fallback": engine == "auto",
                "files": clean_files,
            },
            network="public_only",
            data_class="public",
            timeout_s=timeout_s,
        )
        duration_ms = int((time.monotonic() - started) * 1000)

        stdout = (raw.get("stdout") or "").strip()
        meta: dict[str, Any] = {}
        if stdout:
            # Parse the last JSON line printed by the sandbox runner.
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        meta = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue

        pdf_b64: Optional[str] = None
        for art in raw.get("artifacts") or []:
            art_name = art.get("filename") or art.get("name")
            art_b64 = art.get("b64") or art.get("content_base64")
            if art_name == "document.pdf" and art_b64:
                pdf_b64 = str(art_b64)
                break

        ok = bool(meta.get("ok")) and bool(pdf_b64)
        # Validate base64 PDF header if present
        if ok and pdf_b64:
            try:
                head = base64.b64decode(pdf_b64[:32], validate=False)
                if not head.startswith(b"%PDF"):
                    ok = False
            except Exception:
                ok = False

        pdf_url = await _persist_pdf_url(digest, pdf_b64) if (ok and pdf_b64) else None
        res = LatexCompileResult(
            ok=ok,
            engine=str(meta.get("engine") or chosen_engine),
            digest=digest,
            pdf_base64=pdf_b64 if ok else None,
            pdf_url=pdf_url,
            provider=str(raw.get("provider") or ""),
            cached=False,
            packages_downloaded=list(meta.get("packages_downloaded") or []),
            warnings=list(meta.get("warnings") or []),
            error=None if ok else str(meta.get("error") or raw.get("stderr") or "LaTeX compilation failed."),
            log_tail=str(meta.get("log_tail") or raw.get("stderr") or ""),
            duration_ms=duration_ms,
        )
        if res.ok:
            _CACHE.put(digest, res)
        fut.set_result(res)
        return res
    except SandboxError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        res = LatexCompileResult(
            ok=False,
            engine=chosen_engine,
            digest=digest,
            error=f"LaTeX sandbox unavailable: {exc.detail}",
            duration_ms=duration_ms,
        )
        fut.set_result(res)
        return res
    except Exception as exc:  # noqa: BLE001
        if not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        _IN_FLIGHT.pop(digest, None)
