"""Slice 23 ("Mathlib for Ways"): Upload-time step-reuse & composition matcher.

Implements Lean 4 / Mathlib-inspired 3-tier retrieval over verified public Ways:
  - Tier 1 (`exact?`):     exact script URL/digest, tool handle, or normalized title.
  - Tier 2 (`Loogle`):     Hoogle/Loogle structural I/O subtyping lattice + reliability gate.
  - Tier 3 (`LeanSearch`): two-stage Reciprocal Rank Fusion (RRF, k=60) over Postgres `tsvector`
                           lexical rank + semantic token/trigram cosine rank, reranked by I/O
                           subtyping compatibility and Wilson lower-bound reliability.
  - `apply?`:              type-directed bipartite input/output binding suggestions + immutable
                           version pinning (`https://kell.org.in/way/<sub_id>@<proc_id_short>`).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from typing import Any, Iterable, Mapping, Optional, Sequence

log = logging.getLogger(__name__)

MIN_HEALTH_PASS_RATE = 0.75
MIN_RERANK_EQUIVALENCE = 0.45


def _bm25_scores(
    query_tokens: Counter[str],
    doc_tokens_list: Sequence[Counter[str]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    """Corpus-IDF BM25 over tokenized procedure signatures (Slice 29 Component A).

    Avoids the native Postgres `ts_rank` trap (no global IDF) while staying pure-Python
    and zero-dependency on standard Postgres deployments without `pg_search`.
    """
    n_docs = len(doc_tokens_list)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs
    doc_lens = [sum(d.values()) for d in doc_tokens_list]
    avgdl = max(1.0, sum(doc_lens) / n_docs)
    df: dict[str, int] = {}
    for term in query_tokens:
        df[term] = sum(1 for d in doc_tokens_list if d.get(term, 0) > 0)
    raw_scores: list[float] = []
    for doc_toks, dl in zip(doc_tokens_list, doc_lens):
        sc = 0.0
        for term in query_tokens:
            tf = doc_toks.get(term, 0)
            if tf <= 0:
                continue
            n_q = df[term]
            idf = math.log(((n_docs - n_q + 0.5) / (n_q + 0.5)) + 1.0)
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            sc += idf * ((tf * (k1 + 1.0)) / max(1e-9, denom))
        raw_scores.append(sc)
    max_sc = max(raw_scores) if raw_scores else 0.0
    if max_sc <= 0.0:
        return [0.0] * n_docs
    # Normalize smoothly into [0, 1] using saturating curve so single-doc corpora don't collapse.
    return [min(1.0, s / max(1.5, max_sc)) for s in raw_scores]


async def _voyage_rerank(
    query: str,
    documents: Sequence[str],
    *,
    model: str = "rerank-2-lite",
    timeout_s: float = 0.35,
) -> Optional[list[float]]:
    """Stage-3 cross-encoder reranking via Voyage `rerank-2-lite` (Slice 29 Component B).

    Returns a list of relevance scores in [0, 1] aligned to `documents`, or None if unconfigured/timed out.
    """
    api_key = (os.environ.get("VOYAGE_API_KEY") or "").strip()
    if not api_key or not query.strip() or not documents:
        return None
    try:
        import httpx

        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(
                "https://api.voyageai.com/v1/rerank",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "query": query[:2000], "documents": [d[:2000] for d in documents]},
            )
            if resp.status_code != 200:
                return None
            payload = resp.json()
            scores = [0.0] * len(documents)
            for item in payload.get("data") or []:
                idx = int(item.get("index", -1))
                if 0 <= idx < len(scores):
                    scores[idx] = float(item.get("relevance_score", 0.0))
            return scores
    except Exception:  # noqa: BLE001 -- timeout/network fallback must never block authoring
        return None

# ---------------------------------------------------------------------------
# Structural Subtyping Lattice (Hoogle / Loogle)
# child -> parent (transitive closure computed by `supertypes`)
# ---------------------------------------------------------------------------
SUBTYPE_PARENTS: dict[str, tuple[str, ...]] = {
    "pdf": ("document", "file"),
    "docx": ("document", "file"),
    "pptx": ("document", "file"),
    "document": ("file",),
    "csv": ("table", "file", "text"),
    "xlsx": ("table", "file"),
    "table": ("file",),
    "image": ("file",),
    "audio": ("file",),
    "video": ("file",),
    "latex": ("text", "document"),
    "markdown": ("text", "document"),
    "html": ("text", "document"),
    "json_array": ("json", "text"),
    "json": ("text",),
    "github_url": ("url", "text"),
    "youtube_url": ("url", "text"),
    "url": ("text",),
    "number": ("text",),
    "boolean": ("text",),
    "choice": ("text",),
}

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "it", "of", "on", "or", "that", "the", "this", "to", "use", "using",
    "via", "with", "step", "run", "way", "procedure", "output", "input", "data",
})

RRF_K = 60
MIN_PASS_RATE = 0.80
MIN_STEP_MATCH_SCORE = 0.52
MIN_WHOLE_WAY_SCORE = 0.82


def supertypes(t: str) -> set[str]:
    """Transitive closure of `t` in the structural subtyping lattice (including `t` and `any`)."""
    root = (t or "text").strip().lower() or "text"
    seen = {root, "any"}
    stack = [root]
    while stack:
        cur = stack.pop()
        for parent in SUBTYPE_PARENTS.get(cur, ()):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def is_subtype(sub: str, sup: str) -> bool:
    """True when `sub <: sup` (a value of type `sub` can safely satisfy an expectation of `sup`)."""
    sup_norm = (sup or "any").strip().lower() or "any"
    if sup_norm == "any":
        return True
    return sup_norm in supertypes(sub)


def io_compatibility(
    step_inputs: Sequence[str],
    step_outputs: Sequence[str],
    cand_inputs: Sequence[str],
    cand_outputs: Sequence[str],
) -> float:
    """Compute [0.0, 1.0] Hoogle/Loogle I/O subtyping score:
    - Outputs are covariant: candidate output `co <: step_out` satisfies the step.
    - Inputs are contravariant: step input `si <: cand_in` satisfies the candidate.
    """
    out_score = 0.5
    if step_outputs and cand_outputs:
        hits = sum(1 for so in step_outputs if any(is_subtype(co, so) for co in cand_outputs))
        out_score = hits / len(step_outputs)
    elif not step_outputs:
        out_score = 0.75

    in_score = 0.6
    if cand_inputs and step_inputs:
        hits = sum(1 for ci in cand_inputs if any(is_subtype(si, ci) for si in step_inputs))
        in_score = hits / len(cand_inputs)
    elif not cand_inputs:
        in_score = 0.85

    return round(0.65 * out_score + 0.35 * in_score, 4)


def wilson_lower_bound(successes: float, total: int, z: float = 1.96) -> float:
    """Wilson score interval lower bound: prevents 1/1 (100%) from beating 48/50 (96%)."""
    if total <= 0:
        return 0.0
    p = max(0.0, min(1.0, float(successes) / float(total)))
    denom = 1.0 + (z * z) / total
    center = p + (z * z) / (2.0 * total)
    margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
    return max(0.0, min(1.0, (center - margin) / denom))


def normalize_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")


def _locator_digest(raw: str) -> str:
    cleaned = (raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()[:24]


def _infer_type_from_name(name: str, kind: str = "", accept: str = "") -> list[str]:
    low_kind = (kind or "").strip().lower()
    low_name = (name or "").strip().lower()
    low_acc = (accept or "").strip().lower()
    found: set[str] = set()

    if low_kind in ("url", "link"):
        found.add("url")
    elif low_kind in ("github", "repo"):
        found.add("github_url")
    elif low_kind in ("number", "int", "float"):
        found.add("number")
    elif low_kind in ("bool", "boolean"):
        found.add("boolean")
    elif low_kind in ("choice", "select"):
        found.add("choice")
    elif low_kind in ("json",):
        found.add("json")

    for ext, typ in (
        (".pdf", "pdf"), (".docx", "docx"), (".pptx", "pptx"),
        (".csv", "csv"), (".xlsx", "xlsx"), (".tex", "latex"),
        (".md", "markdown"), (".html", "html"), (".json", "json"),
        (".png", "image"), (".jpg", "image"), (".jpeg", "image"),
    ):
        if ext in low_acc or low_name.endswith(ext):
            found.add(typ)

    for suffix, typ in (
        ("_pdf", "pdf"), ("_tex", "latex"), ("_latex", "latex"),
        ("_md", "markdown"), ("_html", "html"), ("_csv", "csv"),
        ("_json", "json"), ("_url", "url"), ("_urls", "url"),
        ("_image", "image"), ("_png", "image"),
    ):
        if low_name.endswith(suffix):
            found.add(typ)

    if not found:
        if low_kind in ("file", "files", "upload", "document"):
            found.add("file")
        elif "youtube" in low_name:
            found.add("youtube_url")
        elif "github" in low_name or "repo" in low_name:
            found.add("github_url")
        elif "url" in low_name or "link" in low_name:
            found.add("url")
        elif "pdf" in low_name:
            found.add("pdf")
        elif "latex" in low_name or "tex" in low_name:
            found.add("latex")
        elif "csv" in low_name:
            found.add("csv")
        else:
            found.add("text")
    return sorted(found)


def _tokenize(text: str) -> Counter[str]:
    words = [w for w in re.findall(r"[a-z0-9]{2,}", (text or "").lower()) if w not in _STOPWORDS]
    counts: Counter[str] = Counter(words)
    # Add light word bigrams for phrase fidelity (e.g. "latex pdf", "youtube playlist")
    for a, b in zip(words, words[1:]):
        counts[f"{a}_{b}"] += 1
    return counts


def _cosine_counter(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b[k] for k, v in a.items() if k in b)
    if dot <= 0:
        return 0.0
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def extract_signature(
    *,
    title: str,
    description: str = "",
    steps: Sequence[Mapping[str, Any]] = (),
    approval_status: str = "ai_approved",
    pass_rate: float = 0.0,
    verified_runs: int = 0,
    p50_latency_ms: Optional[int] = None,
    price_paise: Optional[int] = None,
) -> dict[str, Any]:
    """Extract a normalized `procedure_signatures` record from a Way's title, description, and steps."""
    in_types: set[str] = set()
    out_types: set[str] = set()
    in_keys: list[str] = []
    out_keys: list[str] = []
    tools: set[str] = set()
    locators: set[str] = set()
    summary_parts: list[str] = [description.strip()] if description and description.strip() else []

    for st in steps:
        if not isinstance(st, Mapping):
            continue
        st_title = str(st.get("title") or "").strip()
        if st_title:
            summary_parts.append(st_title)
        prompt = str(st.get("prompt") or st.get("description") or "").strip()
        if prompt:
            summary_parts.append(prompt[:240])

        # Locator / tool extraction
        loc = st.get("locator")
        if isinstance(loc, str) and loc.strip():
            raw_loc = loc.strip()
            if "/" in raw_loc and not raw_loc.startswith(("http://", "https://")):
                tools.add(raw_loc.removeprefix("tool:").lower())
            else:
                d = _locator_digest(raw_loc)
                if d:
                    locators.add(d)
        elif isinstance(loc, Mapping):
            ltype = str(loc.get("type") or "").lower()
            lval = str(loc.get("value") or "").strip()
            if lval:
                if ltype == "tool" or (not lval.startswith(("http://", "https://")) and "/" in lval):
                    tools.add(lval.removeprefix("tool:").lower())
                else:
                    d = _locator_digest(lval)
                    if d:
                        locators.add(d)

        # Inputs
        raw_inputs = st.get("inputs") or []
        if isinstance(raw_inputs, str):
            try:
                raw_inputs = json.loads(raw_inputs)
            except ValueError:
                raw_inputs = []
        if isinstance(raw_inputs, list):
            for inp in raw_inputs:
                if not isinstance(inp, Mapping):
                    continue
                key = str(inp.get("key") or inp.get("name") or _slug(str(inp.get("label") or ""))).strip()
                if key and key not in in_keys:
                    in_keys.append(key)
                in_types.update(
                    _infer_type_from_name(
                        key or str(inp.get("label") or ""),
                        str(inp.get("kind") or inp.get("type") or ""),
                        str(inp.get("accept") or ""),
                    )
                )

        # Outputs & produces
        raw_outputs = st.get("outputs") or []
        if isinstance(raw_outputs, str):
            raw_outputs = [x.strip() for x in raw_outputs.split(",") if x.strip()]
        if isinstance(raw_outputs, list):
            for ok in raw_outputs:
                k = str(ok or "").strip()
                if k and k not in out_keys:
                    out_keys.append(k)
                if k:
                    out_types.update(_infer_type_from_name(k))
        produces = st.get("produces")
        if isinstance(produces, str):
            try:
                produces = json.loads(produces)
            except ValueError:
                produces = [produces] if produces.strip() else []
        if isinstance(produces, list):
            for p in produces:
                pname = str(p.get("name") if isinstance(p, Mapping) else p or "").strip()
                if pname:
                    out_types.update(_infer_type_from_name(pname))
                    slug_p = _slug(pname)
                    if slug_p and slug_p not in out_keys:
                        out_keys.append(slug_p)

    # Infer fallback types from title/summary if no explicit I/O annotations were present
    combined_text = f"{title} {' '.join(summary_parts)}".lower()
    if not out_types:
        for kw, typ in (
            ("pdf", "pdf"), ("latex", "latex"), ("csv", "csv"),
            ("json", "json"), ("html", "html"), ("deck", "html"),
            ("markdown", "markdown"), ("report", "markdown"),
        ):
            if kw in combined_text:
                out_types.add(typ)
        if not out_types:
            out_types.add("text")
    if not in_types:
        for kw, typ in (("pdf", "pdf"), ("csv", "csv"), ("github", "github_url"), ("url", "url")):
            if kw in combined_text:
                in_types.add(typ)
        if not in_types:
            in_types.add("text")

    return {
        "title": (title or "").strip()[:300],
        "normalized_title": normalize_title(title),
        "approval_status": approval_status,
        "input_types": sorted(in_types),
        "output_types": sorted(out_types),
        "input_keys": in_keys[:24],
        "output_keys": out_keys[:24],
        "tool_handles": sorted(tools)[:24],
        "locator_digests": sorted(locators)[:24],
        "step_count": max(1, len(steps)),
        "pass_rate": float(pass_rate or 0.0),
        "verified_runs": int(verified_runs or 0),
        "p50_latency_ms": p50_latency_ms,
        "price_paise": price_paise,
        "summary_text": " ".join(summary_parts)[:3000],
    }


def compute_io_bindings(
    available_inputs: Sequence[str],
    step_outputs: Sequence[str],
    cand_input_keys: Sequence[str],
    cand_output_keys: Sequence[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Type- & name-directed greedy bipartite matching between parent fields and reused Way keys."""
    input_bindings: dict[str, str] = {}
    used_sources: set[str] = set()
    avail_clean = [str(k).strip() for k in available_inputs if str(k).strip()]

    for ck in cand_input_keys:
        ck_s = str(ck).strip()
        if not ck_s:
            continue
        ck_toks = _tokenize(ck_s.replace("_", " "))
        ck_types = _infer_type_from_name(ck_s)
        best_src: Optional[str] = None
        best_score = 0.0
        for src in avail_clean:
            if src in used_sources:
                continue
            bare = src.split(".", 1)[-1]
            if bare.lower() == ck_s.lower():
                best_src, best_score = bare, 1.0
                break
            sim = _cosine_counter(_tokenize(bare.replace("_", " ")), ck_toks)
            src_types = _infer_type_from_name(bare)
            type_bonus = 0.25 if any(is_subtype(st, ct) for st in src_types for ct in ck_types) else 0.0
            sc = sim + type_bonus
            if sc > best_score and sc >= 0.35:
                best_src, best_score = bare, sc
        if best_src:
            input_bindings[ck_s] = f"$.{best_src}"
            used_sources.add(best_src)

    output_bindings: dict[str, str] = {}
    cand_outs = [str(k).strip() for k in cand_output_keys if str(k).strip()]
    for idx, so in enumerate(step_outputs):
        so_s = str(so).strip()
        if not so_s:
            continue
        if so_s in cand_outs:
            output_bindings[so_s] = so_s
        elif idx < len(cand_outs):
            output_bindings[so_s] = cand_outs[idx]
    return input_bindings, output_bindings


async def sync_signature(
    pool: Any,
    procedure_row_id: str,
    *,
    embedder: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    """Compute and upsert the `procedure_signatures` row (plus optional pgvector embedding) for one Way."""
    if pool is None or not procedure_row_id:
        return None
    row = await pool.fetchrow(
        """SELECT p.id::text AS id, p.name, p.goal, p.approval_status, p.availability,
                  p.t_invalid, p.price_paise, p.owner_id AS creator_user_id,
                  g.id::text AS submission_id, g.goal_name, g.description, g.status AS sub_status
             FROM procedures p
             LEFT JOIN goal_submissions g ON g.parent_procedure_id = p.id
            WHERE p.id = $1::uuid""",
        str(procedure_row_id),
    )
    if not row:
        return None
    if row["t_invalid"] is not None or row["availability"] != "active" or row["approval_status"] not in ("approved", "ai_approved") or row["sub_status"] in ("withdrawn", "rejected"):
        await yank_signature(pool, str(procedure_row_id))
        return None

    steps: list[dict[str, Any]] = []
    if row["submission_id"]:
        st_rows = await pool.fetch(
            """SELECT step_order, step_coord, kind, title, description, prompt, locator, inputs, produces
                 FROM goal_submission_steps
                WHERE submission_id = $1::uuid
                ORDER BY step_order""",
            row["submission_id"],
        )
        steps = [dict(r) for r in st_rows]

    stats = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE status IN ('done', 'verified')) AS wins,
                  count(*) FILTER (WHERE status IN ('done', 'verified', 'failed')) AS total
             FROM way_runs
            WHERE procedure_row_id = $1::uuid""",
        str(procedure_row_id),
    )
    wins = int((stats["wins"] if stats else 0) or 0)
    total = int((stats["total"] if stats else 0) or 0)
    pass_rate = (wins / total) if total > 0 else 0.0

    sig = extract_signature(
        title=str(row["goal_name"] or row["name"] or ""),
        description=str(row["description"] or row["goal"] or ""),
        steps=steps,
        approval_status=str(row["approval_status"] or "ai_approved"),
        pass_rate=pass_rate,
        verified_runs=wins,
        price_paise=row["price_paise"],
    )

    embedding_vec_str: Optional[str] = None
    embedding_model_id: Optional[str] = None
    if embedder is not None:
        try:
            from app.services.embeddings import to_pgvector

            doc_text = f"{sig['title']}\n{sig['summary_text']}\nInputs: {', '.join(sig['input_types'])}\nOutputs: {', '.join(sig['output_types'])}"
            if hasattr(embedder, "embed_one_with_metadata"):
                vec, meta = await asyncio.wait_for(
                    embedder.embed_one_with_metadata(doc_text, input_type="document"),
                    timeout=2.0,
                )
                embedding_vec_str = to_pgvector(vec)
                embedding_model_id = getattr(meta, "model_id", None) or getattr(meta, "model", None)
            elif hasattr(embedder, "embed_one"):
                vec = await asyncio.wait_for(
                    embedder.embed_one(doc_text, input_type="document"),
                    timeout=2.0,
                )
                embedding_vec_str = to_pgvector(vec)
                embedding_model_id = str(getattr(embedder, "model", "default"))
        except Exception:  # noqa: BLE001 -- never fail signature sync on embedding outage
            log.debug("sync_signature: embedding skipped for %s", str(procedure_row_id)[:8], exc_info=True)

    creator_user_id = str(row.get("creator_user_id") or "") if hasattr(row, "get") else None
    try:
        await pool.execute(
            """INSERT INTO procedure_signatures (
                   procedure_row_id, submission_id, title, normalized_title, approval_status,
                   input_types, output_types, input_keys, output_keys, tool_handles, locator_digests,
                   step_count, pass_rate, verified_runs, p50_latency_ms, price_paise, summary_text,
                   embedding, embedding_model, creator_user_id,
                   yanked_at, updated_at
               ) VALUES (
                   $1::uuid, $2::uuid, $3, $4, $5,
                   $6::text[], $7::text[], $8::text[], $9::text[], $10::text[], $11::text[],
                   $12, $13, $14, $15, $16, $17,
                   $18::vector, $19, $20,
                   NULL, now()
               )
               ON CONFLICT (procedure_row_id) DO UPDATE SET
                   submission_id = EXCLUDED.submission_id,
                   title = EXCLUDED.title,
                   normalized_title = EXCLUDED.normalized_title,
                   approval_status = EXCLUDED.approval_status,
                   input_types = EXCLUDED.input_types,
                   output_types = EXCLUDED.output_types,
                   input_keys = EXCLUDED.input_keys,
                   output_keys = EXCLUDED.output_keys,
                   tool_handles = EXCLUDED.tool_handles,
                   locator_digests = EXCLUDED.locator_digests,
                   step_count = EXCLUDED.step_count,
                   pass_rate = EXCLUDED.pass_rate,
                   verified_runs = EXCLUDED.verified_runs,
                   p50_latency_ms = EXCLUDED.p50_latency_ms,
                   price_paise = EXCLUDED.price_paise,
                   summary_text = EXCLUDED.summary_text,
                   embedding = COALESCE(EXCLUDED.embedding, procedure_signatures.embedding),
                   embedding_model = COALESCE(EXCLUDED.embedding_model, procedure_signatures.embedding_model),
                   creator_user_id = COALESCE(EXCLUDED.creator_user_id, procedure_signatures.creator_user_id),
                   yanked_at = NULL,
                   updated_at = now()""",
            str(procedure_row_id),
            row["submission_id"],
            sig["title"],
            sig["normalized_title"],
            sig["approval_status"],
            sig["input_types"],
            sig["output_types"],
            sig["input_keys"],
            sig["output_keys"],
            sig["tool_handles"],
            sig["locator_digests"],
            sig["step_count"],
            sig["pass_rate"],
            sig["verified_runs"],
            sig["p50_latency_ms"],
            sig["price_paise"],
            sig["summary_text"],
            embedding_vec_str,
            embedding_model_id,
            creator_user_id,
        )
    except Exception:  # noqa: BLE001 -- fallback when migration 282 has not been applied yet
        await pool.execute(
            """INSERT INTO procedure_signatures (
                   procedure_row_id, submission_id, title, normalized_title, approval_status,
                   input_types, output_types, input_keys, output_keys, tool_handles, locator_digests,
                   step_count, pass_rate, verified_runs, p50_latency_ms, price_paise, summary_text,
                   yanked_at, updated_at
               ) VALUES (
                   $1::uuid, $2::uuid, $3, $4, $5,
                   $6::text[], $7::text[], $8::text[], $9::text[], $10::text[], $11::text[],
                   $12, $13, $14, $15, $16, $17,
                   NULL, now()
               )
               ON CONFLICT (procedure_row_id) DO UPDATE SET
                   submission_id = EXCLUDED.submission_id,
                   title = EXCLUDED.title,
                   normalized_title = EXCLUDED.normalized_title,
                   approval_status = EXCLUDED.approval_status,
                   input_types = EXCLUDED.input_types,
                   output_types = EXCLUDED.output_types,
                   input_keys = EXCLUDED.input_keys,
                   output_keys = EXCLUDED.output_keys,
                   tool_handles = EXCLUDED.tool_handles,
                   locator_digests = EXCLUDED.locator_digests,
                   step_count = EXCLUDED.step_count,
                   pass_rate = EXCLUDED.pass_rate,
                   verified_runs = EXCLUDED.verified_runs,
                   p50_latency_ms = EXCLUDED.p50_latency_ms,
                   price_paise = EXCLUDED.price_paise,
                   summary_text = EXCLUDED.summary_text,
                   yanked_at = NULL,
                   updated_at = now()""",
            str(procedure_row_id),
            row["submission_id"],
            sig["title"],
            sig["normalized_title"],
            sig["approval_status"],
            sig["input_types"],
            sig["output_types"],
            sig["input_keys"],
            sig["output_keys"],
            sig["tool_handles"],
            sig["locator_digests"],
            sig["step_count"],
            sig["pass_rate"],
            sig["verified_runs"],
            sig["p50_latency_ms"],
            sig["price_paise"],
            sig["summary_text"],
        )
    return sig


async def yank_signature(pool: Any, procedure_row_id: str) -> None:
    """Yank-not-delete: hide from new library suggestions while preserving existing pinned parents."""
    if pool is None or not procedure_row_id:
        return
    try:
        await pool.execute(
            "UPDATE procedure_signatures SET yanked_at = now(), updated_at = now() WHERE procedure_row_id = $1::uuid",
            str(procedure_row_id),
        )
    except Exception:  # noqa: BLE001
        log.debug("yank_signature skipped for %s", str(procedure_row_id)[:8], exc_info=True)


async def backfill_signatures(pool: Any, *, limit: int = 500) -> dict[str, int]:
    """Index all active approved public Ways into `procedure_signatures`."""
    rows = await pool.fetch(
        """SELECT p.id::text AS id
             FROM procedures p
             JOIN goal_submissions g ON g.parent_procedure_id = p.id
            WHERE p.t_invalid IS NULL
              AND p.availability = 'active'
              AND p.approval_status IN ('approved', 'ai_approved')
              AND g.status IN ('approved', 'ai_approved')
            ORDER BY p.created_at DESC
            LIMIT $1""",
        int(limit),
    )
    indexed = 0
    failed = 0
    for r in rows or []:
        try:
            if await sync_signature(pool, str(r["id"])):
                indexed += 1
        except Exception:  # noqa: BLE001
            failed += 1
            log.warning("backfill_signatures: failed for %s", str(r["id"])[:8], exc_info=True)
    return {"indexed": indexed, "failed": failed}


def _score_candidate_list(
    *,
    query_title: str,
    query_text: str,
    query_in_types: Sequence[str],
    query_out_types: Sequence[str],
    query_tools: Sequence[str],
    query_locators: Sequence[str],
    available_inputs: Sequence[str],
    step_outputs: Sequence[str],
    candidates: Sequence[Mapping[str, Any]],
    limit: int = 2,
    min_score: float = MIN_STEP_MATCH_SCORE,
) -> list[dict[str, Any]]:
    """Pure 3-tier scorer (exact? -> Loogle I/O subtyping -> LeanSearch RRF k=60 + Wilson rerank)."""
    norm_q = normalize_title(query_title)
    q_toks = _tokenize(f"{query_title} {query_text}")
    q_tool_set = {t.lower() for t in query_tools if t}
    q_loc_set = {d for d in query_locators if d}

    # Filter quality & SkillOps rolling health gate first
    eligible: list[Mapping[str, Any]] = []
    for c in candidates:
        if c.get("yanked_at") is not None:
            continue
        runs = int(c.get("verified_runs") or 0)
        pr = float(c.get("pass_rate") or 0.0)
        health_floor = MIN_HEALTH_PASS_RATE if runs >= 3 else MIN_PASS_RATE
        if runs > 0 and pr < health_floor:
            continue
        eligible.append(c)

    if not eligible:
        return []

    # Stage 1: Hybrid retrieval — True corpus-IDF BM25 (sparse) + Dense pgvector cosine (or token cosine fallback)
    cand_toks_list = [
        _tokenize(f"{c.get('title') or ''} {c.get('summary_text') or ''}")
        for c in eligible
    ]
    bm25_list = _bm25_scores(q_toks, cand_toks_list)
    sem_scored: list[tuple[int, float]] = []
    lex_scored: list[tuple[int, float]] = []
    for idx, c in enumerate(eligible):
        dense = c.get("dense_score")
        if dense is not None and float(dense) > 0.0:
            sem = max(0.0, min(1.0, float(dense)))
        else:
            sem = _cosine_counter(q_toks, cand_toks_list[idx])
        lex = max(bm25_list[idx], float(c.get("lex_score") or 0.0))
        if lex <= 0.0:
            qt = set(norm_q.split())
            ct = set(str(c.get("normalized_title") or "").split())
            lex = (len(qt & ct) / len(qt | ct)) if (qt and ct) else 0.0
        sem_scored.append((idx, sem))
        lex_scored.append((idx, lex))

    sem_order = {idx: rnk for rnk, (idx, _) in enumerate(sorted(sem_scored, key=lambda x: x[1], reverse=True), start=1)}
    lex_order = {idx: rnk for rnk, (idx, _) in enumerate(sorted(lex_scored, key=lambda x: x[1], reverse=True), start=1)}
    sem_map = dict(sem_scored)
    lex_map = dict(lex_scored)
    max_rrf = 2.0 / (RRF_K + 1)

    results: list[dict[str, Any]] = []
    for idx, c in enumerate(eligible):
        c_norm = str(c.get("normalized_title") or "")
        c_locs = set(c.get("locator_digests") or [])
        c_tools = {str(t).lower() for t in (c.get("tool_handles") or [])}
        io_sc = io_compatibility(
            query_in_types,
            query_out_types,
            c.get("input_types") or [],
            c.get("output_types") or [],
        )
        runs = int(c.get("verified_runs") or 0)
        pr = float(c.get("pass_rate") or 0.0)
        wilson = wilson_lower_bound(pr * runs, runs) if runs > 0 else 0.55

        # Tier 1: exact?
        exact_reason: Optional[str] = None
        if q_loc_set and (q_loc_set & c_locs):
            exact_reason = "Exact script/locator match"
        elif norm_q and c_norm and norm_q == c_norm:
            exact_reason = "Exact goal title match"
        elif q_tool_set and c_tools == q_tool_set and int(c.get("step_count") or 1) == 1 and sem_map[idx] >= 0.45:
            exact_reason = f"Exact tool match ({next(iter(q_tool_set))})"

        if exact_reason:
            final_score = 1.0
            confidence = "exact"
            reason = exact_reason
        else:
            # Stage 1 RRF (scale-free) gated by real semantic/lexical overlap so unrelated items never pass
            raw_overlap = max(sem_map[idx], lex_map[idx])
            if raw_overlap < 0.22:
                continue
            rrf = (1.0 / (RRF_K + sem_order[idx])) + (1.0 / (RRF_K + lex_order[idx]))
            rrf_norm = min(1.0, rrf / max_rrf)
            # Stage 2 rerank: raw relevance + RRF + Hoogle/Loogle I/O subtyping + Wilson lower bound
            final_score = round(
                0.42 * raw_overlap + 0.28 * rrf_norm + 0.20 * io_sc + 0.10 * wilson,
                4,
            )
            if final_score < min_score:
                continue
            confidence = "strong" if final_score >= 0.72 else "possible"
            in_lbl = ", ".join((c.get("input_types") or ["text"])[:2])
            out_lbl = ", ".join((c.get("output_types") or ["text"])[:2])
            reason = f"Matches I/O ({in_lbl} → {out_lbl}) and step intent"

        sub_id = str(c.get("submission_id") or c.get("procedure_row_id") or "")
        proc_id = str(c.get("procedure_row_id") or "")
        pinned_ref = f"https://kell.org.in/proc/{sub_id}@{proc_id[:8]}" if (sub_id and proc_id) else f"https://kell.org.in/proc/{sub_id}"
        in_bind, out_bind = compute_io_bindings(
            available_inputs,
            step_outputs,
            c.get("input_keys") or [],
            c.get("output_keys") or [],
        )
        results.append({
            "id": proc_id,
            "submission_id": sub_id,
            "procedure_row_id": proc_id,
            "creator_user_id": str(c.get("creator_user_id") or ""),
            "title": str(c.get("title") or ""),
            "summary_text": str(c.get("summary_text") or ""),
            "confidence": confidence,
            "score": final_score,
            "base_score": final_score,
            "match_reason": reason,
            "pass_rate": round(pr, 3),
            "verified_runs": runs,
            "verified": str(c.get("approval_status") or "") in ("approved", "ai_approved"),
            "wilson_score": round(wilson, 3),
            "price_paise": c.get("price_paise"),
            "p50_latency_ms": c.get("p50_latency_ms"),
            "shown": int(c.get("shown") or 0),
            "started": int(c.get("reused") or c.get("started") or 0),
            "avg_position": float(c.get("avg_position") or 0.0),
            "input_types": list(c.get("input_types") or []),
            "output_types": list(c.get("output_types") or []),
            "input_keys": list(c.get("input_keys") or []),
            "output_keys": list(c.get("output_keys") or []),
            "input_bindings": in_bind,
            "output_bindings": out_bind,
            "way_url": f"https://kell.org.in/proc/{sub_id}" if sub_id else "",
            "pinned_way_url": pinned_ref,
        })

    results.sort(key=lambda r: (r["score"], r["wilson_score"], r["verified_runs"]), reverse=True)
    return results[:limit]


async def _rerank_and_bandit_order(
    query_text: str,
    hits: list[dict[str, Any]],
    *,
    limit: int = 2,
    use_rerank: bool = True,
    use_bandit: bool = True,
    seed: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Stage 3 (Voyage cross-encoder rerank) + Stage 4 (Thompson Sampling + creator diversity)."""
    if not hits:
        return []
    exact_hits = [h for h in hits if h.get("confidence") == "exact"]
    fuzzy_hits = [h for h in hits if h.get("confidence") != "exact"]

    if use_rerank and fuzzy_hits:
        docs = [
            f"{h.get('title', '')}. {h.get('summary_text', '')} "
            f"Inputs: {', '.join(h.get('input_types') or [])}. Outputs: {', '.join(h.get('output_types') or [])}."
            for h in fuzzy_hits
        ]
        rr_scores = await _voyage_rerank(query_text, docs)
        if rr_scores is not None:
            kept: list[dict[str, Any]] = []
            for h, rr in zip(fuzzy_hits, rr_scores):
                if rr < MIN_RERANK_EQUIVALENCE:
                    continue
                blended = round(0.55 * rr + 0.45 * float(h.get("score") or 0.0), 4)
                h["score"] = blended
                h["base_score"] = blended
                h["rerank_score"] = round(rr, 4)
                h["confidence"] = "strong" if blended >= 0.72 else "possible"
                kept.append(h)
            fuzzy_hits = kept

    combined = exact_hits + fuzzy_hits
    if not combined:
        return []
    if use_bandit and len(combined) > 1:
        from app.services import recommendations as rec_svc

        ranked = rec_svc.rank(
            combined,
            limit=limit,
            exploration=1 if limit >= 2 else 0,
            allow_repeat_creators=True,
            use_thompson=True,
            seed=seed,
        )
    else:
        combined.sort(key=lambda r: (r["score"], r["wilson_score"], r["verified_runs"]), reverse=True)
        ranked = combined[:limit]

    for item in ranked:
        item.pop("summary_text", None)
        item.pop("base_score", None)
        item.pop("avg_position", None)
        item.pop("shown", None)
        item.pop("started", None)
        item.pop("verified", None)
    return ranked


async def match_steps(
    pool: Any,
    *,
    title: str,
    description: str = "",
    steps: Sequence[Mapping[str, Any]] = (),
    exclude_submission_id: Optional[str] = None,
    embedder: Optional[Any] = None,
    use_rerank: bool = True,
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Match an uploaded/drafted procedure's steps via Slice 29 4-stage hybrid + bandit engine."""
    if pool is None or not hasattr(pool, "fetch"):
        return {"whole_way_match": None, "step_matches": {}}

    # Fetch active non-yanked catalog signatures + studio_step_reuse bandit telemetry.
    excl = str(exclude_submission_id).strip() if exclude_submission_id else None
    try:
        rows = await pool.fetch(
            """SELECT ps.procedure_row_id::text AS procedure_row_id,
                      ps.submission_id::text AS submission_id,
                      ps.title, ps.normalized_title, ps.approval_status,
                      ps.input_types, ps.output_types, ps.input_keys, ps.output_keys,
                      ps.tool_handles, ps.locator_digests, ps.step_count,
                      ps.pass_rate, ps.verified_runs, ps.p50_latency_ms, ps.price_paise,
                      ps.summary_text, ps.yanked_at,
                      COALESCE(ps.creator_user_id, '') AS creator_user_id,
                      COALESCE(e.shown, 0) AS shown,
                      COALESCE(e.reused, 0) AS reused,
                      COALESCE(e.avg_pos, 0.0) AS avg_position
                 FROM procedure_signatures ps
                 LEFT JOIN (
                      SELECT recommended_id,
                             count(*) FILTER (WHERE event_kind = 'shown') AS shown,
                             count(*) FILTER (WHERE event_kind = 'reused') AS reused,
                             AVG(COALESCE(position, 0)) FILTER (WHERE event_kind = 'shown') AS avg_pos
                        FROM way_recommendation_events
                       WHERE surface = 'studio_step_reuse'
                       GROUP BY recommended_id
                 ) e ON e.recommended_id = ps.procedure_row_id
                WHERE ps.yanked_at IS NULL
                  AND ($1::text IS NULL OR ps.submission_id::text <> $1)
                ORDER BY ps.verified_runs DESC, ps.updated_at DESC
                LIMIT 300""",
            excl,
        )
    except Exception:  # noqa: BLE001 -- fallback if migration 282 columns are not yet present
        try:
            rows = await pool.fetch(
                """SELECT procedure_row_id::text AS procedure_row_id,
                          submission_id::text AS submission_id,
                          title, normalized_title, approval_status,
                          input_types, output_types, input_keys, output_keys,
                          tool_handles, locator_digests, step_count,
                          pass_rate, verified_runs, p50_latency_ms, price_paise,
                          summary_text, yanked_at
                     FROM procedure_signatures
                    WHERE yanked_at IS NULL
                      AND ($1::text IS NULL OR submission_id::text <> $1)
                    ORDER BY verified_runs DESC, updated_at DESC
                    LIMIT 300""",
                excl,
            )
        except Exception:  # noqa: BLE001 -- table may not exist in older local test DBs
            log.debug("match_steps: procedure_signatures unavailable", exc_info=True)
            return {"whole_way_match": None, "step_matches": {}}

    candidates = [dict(r) for r in (rows or [])]
    if not candidates:
        return {"whole_way_match": None, "step_matches": {}}

    async def _attach_dense_scores(query_text: str, base_cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if embedder is None or not query_text.strip():
            return base_cands
        try:
            from app.services.embeddings import to_pgvector

            if hasattr(embedder, "embed_one_with_metadata"):
                vec, meta = await asyncio.wait_for(
                    embedder.embed_one_with_metadata(query_text, input_type="query"),
                    timeout=0.8,
                )
                model_id = getattr(meta, "model_id", None) or getattr(meta, "model", None)
            elif hasattr(embedder, "embed_one"):
                vec = await asyncio.wait_for(embedder.embed_one(query_text, input_type="query"), timeout=0.8)
                model_id = str(getattr(embedder, "model", "default"))
            else:
                return base_cands
            vec_rows = await pool.fetch(
                """SELECT procedure_row_id::text AS procedure_row_id,
                          1.0 - (embedding <=> $1::vector) AS dense_score
                     FROM procedure_signatures
                    WHERE yanked_at IS NULL
                      AND embedding IS NOT NULL
                      AND ($2::text IS NULL OR embedding_model = $2)
                      AND ($3::text IS NULL OR submission_id::text <> $3)
                    ORDER BY embedding <=> $1::vector
                    LIMIT 40""",
                to_pgvector(vec),
                model_id,
                excl,
            )
            score_map = {str(r["procedure_row_id"]): float(r["dense_score"] or 0.0) for r in (vec_rows or [])}
            if not score_map:
                return base_cands
            return [{**c, "dense_score": score_map.get(str(c.get("procedure_row_id") or ""))} for c in base_cands]
        except Exception:  # noqa: BLE001 -- graceful degradation to BM25 + token cosine
            return base_cands

    # Whole-procedure duplicate check
    whole_sig = extract_signature(title=title, description=description, steps=steps)
    whole_cands = await _attach_dense_scores(f"{title}\n{whole_sig['summary_text']}", candidates)
    whole_hits = _score_candidate_list(
        query_title=title,
        query_text=whole_sig["summary_text"],
        query_in_types=whole_sig["input_types"],
        query_out_types=whole_sig["output_types"],
        query_tools=whole_sig["tool_handles"],
        query_locators=whole_sig["locator_digests"],
        available_inputs=whole_sig["input_keys"],
        step_outputs=whole_sig["output_keys"],
        candidates=whole_cands,
        limit=4,
        min_score=MIN_WHOLE_WAY_SCORE,
    )
    whole_ranked = await _rerank_and_bandit_order(
        f"{title} {whole_sig['summary_text']}",
        whole_hits,
        limit=1,
        use_rerank=use_rerank,
        use_bandit=False,
        seed=seed,
    )
    whole_way_match = whole_ranked[0] if whole_ranked else None

    # Per-step matching (tracking upstream available keys for bipartite binding)
    available_keys: list[str] = []
    step_matches: dict[str, list[dict[str, Any]]] = {}
    for idx, st in enumerate(steps, start=1):
        if not isinstance(st, Mapping):
            continue
        coord = str(st.get("coord") or st.get("step_coord") or st.get("order") or idx)
        kind = str(st.get("kind") or "automated").lower()
        st_sig = extract_signature(
            title=str(st.get("title") or ""),
            description=str(st.get("prompt") or st.get("description") or ""),
            steps=[st],
        )
        # Skip human intake steps (no library Way replaces a person filling inputs)
        if kind != "human" and st_sig["title"]:
            step_query = f"{st_sig['title']}\n{st_sig['summary_text']}"
            st_cands = await _attach_dense_scores(step_query, candidates)
            hits = _score_candidate_list(
                query_title=st_sig["title"],
                query_text=st_sig["summary_text"],
                query_in_types=st_sig["input_types"],
                query_out_types=st_sig["output_types"],
                query_tools=st_sig["tool_handles"],
                query_locators=st_sig["locator_digests"],
                available_inputs=available_keys or st_sig["input_keys"],
                step_outputs=st_sig["output_keys"],
                candidates=st_cands,
                limit=8,
                min_score=MIN_STEP_MATCH_SCORE,
            )
            ranked_hits = await _rerank_and_bandit_order(
                step_query,
                hits,
                limit=2,
                use_rerank=use_rerank,
                use_bandit=True,
                seed=seed,
            )
            if ranked_hits:
                step_matches[coord] = ranked_hits
        for k in (*st_sig["input_keys"], *st_sig["output_keys"]):
            if k not in available_keys:
                available_keys.append(k)

    return {"whole_way_match": whole_way_match, "step_matches": step_matches}


async def audit_duplicates(
    pool: Any,
    *,
    cosine_threshold: float = 0.92,
    io_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """SkillOps offline near-duplicate clustering (Slice 29 Component E).

    Surfaces candidate near-duplicate public procedures for curator/author review and
    yank-not-delete consolidation. Never auto-deletes anything.
    """
    if pool is None or not hasattr(pool, "fetch"):
        return []
    rows = await pool.fetch(
        """SELECT procedure_row_id::text AS id, submission_id::text AS submission_id,
                  title, normalized_title, input_types, output_types,
                  pass_rate, verified_runs, summary_text
             FROM procedure_signatures
            WHERE yanked_at IS NULL
            ORDER BY verified_runs DESC, updated_at DESC
            LIMIT 500"""
    )
    items = [dict(r) for r in (rows or [])]
    toks = [_tokenize(f"{r.get('title') or ''} {r.get('summary_text') or ''}") for r in items]
    clusters: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            pair_key = (str(a["id"]), str(b["id"]))
            if pair_key in seen_pairs:
                continue
            sim = _cosine_counter(toks[i], toks[j])
            io_sc = io_compatibility(
                a.get("input_types") or [],
                a.get("output_types") or [],
                b.get("input_types") or [],
                b.get("output_types") or [],
            )
            if sim >= cosine_threshold and io_sc >= io_threshold:
                seen_pairs.add(pair_key)
                clusters.append({
                    "canonical_id": a["id"],
                    "canonical_title": a["title"],
                    "duplicate_id": b["id"],
                    "duplicate_title": b["title"],
                    "similarity": round(sim, 4),
                    "io_compatibility": round(io_sc, 4),
                })
    return clusters


def main() -> None:
    import argparse
    import asyncio
    import os

    ap = argparse.ArgumentParser(description="Slice 23: procedure_signatures backfill")
    ap.add_argument("--backfill", action="store_true")
    args = ap.parse_args()

    async def go() -> None:
        from app.db.session import create_pool

        pool = await create_pool(os.environ["DATABASE_URL"], min_size=0, max_size=4)
        try:
            if args.backfill:
                res = await backfill_signatures(pool)
                print(json.dumps(res, indent=2), flush=True)
        finally:
            await pool.close()

    asyncio.run(go())


if __name__ == "__main__":
    main()
