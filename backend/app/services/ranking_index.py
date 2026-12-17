"""Slice 28 — Shared contract extraction, sealed-safe indexing, and lexical fallback.

Strictly enforces sealing:
- Extracts ONLY public metadata from authoritative `procedure.md` + validated goal contract:
  title, description, declared inputs/outputs, step types, conditions, sweep bounds, human
  checkpoints, and `/proc/` or `/way/` dependency IDs.
- NEVER exports sealed step prompts, private drafts, raw uploaded files, credentials, or
  private examples into public features, lexical indexes, embeddings, or logs.
- Distinguishes intentionally empty input contracts (`inputs_declared_empty=True`) from
  incomplete/failed saves (`completeness_state='incomplete_save'`).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Optional

_STEP_RE = re.compile(
    r"^\s*(\d+[a-z]?)\.\s+\[([^\]]+)\](?:\[([^\]]+)\])?(?:\[([^\]]+)\])?(?:\[([^\]]+)\])?(?:\(([^)]+)\))?"
)
_DEP_LOCATOR_RE = re.compile(r"(?:/proc/|/way/|proc:|way:)([a-zA-Z0-9_-]{4,64})")
_TOKEN_RE = re.compile(r"[a-z0-9_]+")

# Fields that must NEVER appear in public ranking features or logs.
SEALED_KEYS = frozenset({
    "prompt",
    "system_prompt",
    "sealed_instructions",
    "private_draft",
    "raw_file",
    "raw_bytes",
    "credentials",
    "api_key",
    "secret",
    "private_examples",
    "token",
})


def tokenize_lexical(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((text or "").lower()) if len(t) >= 2]


def lexical_bm25_score(query: str, document: str, *, avg_doc_len: float = 45.0, k1: float = 1.5, b: float = 0.75) -> float:
    """Zero-model lexical BM25-like relevance score normalized to [0, 1]."""
    q_tokens = tokenize_lexical(query)
    d_tokens = tokenize_lexical(document)
    if not q_tokens or not d_tokens:
        return 0.0
    tf = Counter(d_tokens)
    dl = len(d_tokens)
    raw = 0.0
    for qt in set(q_tokens):
        f = tf.get(qt, 0)
        if f <= 0:
            continue
        denom = f + k1 * (1.0 - b + b * (dl / max(1.0, avg_doc_len)))
        raw += (f * (k1 + 1.0)) / denom
    # Smooth monotone saturation into [0, 1]
    return min(1.0, raw / (raw + 2.0))


def serialize_child_locator(child_id: str, scheme: str = "proc") -> str:
    """Authoritative `/proc/` or `/way/` locator serializer for Creator Studio round-trip."""
    clean = str(child_id or "").strip()
    if not clean or "/" in clean or " " in clean:
        raise ValueError(f"invalid child procedure id: {child_id!r}")
    prefix = "/way/" if scheme == "way" else "/proc/"
    return f"{prefix}{clean}"


def parse_child_locator(locator: str) -> Optional[tuple[str, str]]:
    """Parse `/proc/<id>` or `/way/<id>` locator back into `(scheme, child_id)`."""
    s = str(locator or "").strip()
    if s.startswith("/proc/"):
        cid = s[len("/proc/"):].strip()
        return ("proc", cid) if cid and "/" not in cid else None
    if s.startswith("/way/"):
        cid = s[len("/way/"):].strip()
        return ("way", cid) if cid and "/" not in cid else None
    return None


def extract_public_contract_features(
    *,
    procedure_id: str,
    version_id: str,
    goal_id: Optional[str],
    markdown: str,
    visibility: str = "public",
    status: str = "active",
    persisted_inputs: Optional[list[dict[str, Any]]] = None,
    inputs_declared_empty: bool = False,
    sealed_blobs_present: bool = False,
) -> dict[str, Any]:
    """Parse authoritative `procedure.md` into a sealed-safe public feature snapshot.

    Note: Step `- prompt:` bodies are deliberately NEVER copied into the returned dictionary.
    Private drafts (`visibility != 'public'`) return `indexable_public=False` so callers never
    write them to shared public indexes or embeddings.
    """
    lines = (markdown or "").splitlines()
    title = ""
    desc_lines: list[str] = []
    declared_inputs: list[str] = []
    declared_outputs: list[str] = []
    step_types: list[str] = []
    conditions: list[str] = []
    dependency_ids: list[str] = []
    has_human_checkpoint = False
    has_sweep = False
    max_sweep_bound: Optional[int] = None
    has_side_effect_commit = False
    in_steps = False

    for raw in lines:
        s = raw.strip()
        if not in_steps:
            if s.startswith("# ") and not title:
                title = s[2:].strip()
            elif s.startswith("## Steps"):
                in_steps = True
            elif s.lower().startswith("inputs:"):
                raw_in = s.split(":", 1)[1].strip()
                if raw_in.lower() in ("none", "[]", ""):
                    inputs_declared_empty = True
                else:
                    declared_inputs.extend(
                        [p.strip() for p in raw_in.split(",") if p.strip()]
                    )
            elif s.lower().startswith(("specializes:", "visibility:", "pricing:", "data-class:")):
                continue
            elif s and not s.startswith("---"):
                desc_lines.append(s)
            continue

        m = _STEP_RE.match(raw)
        if m:
            _coord, _stitle, exec_type, arg1, _arg2, paren_target = m.groups()
            et = (exec_type or "automated").strip().lower()
            step_types.append(et)
            if et == "human" or (paren_target and paren_target.startswith("human:")):
                has_human_checkpoint = True
            for candidate in (arg1, paren_target):
                if candidate:
                    for dep_m in _DEP_LOCATOR_RE.finditer(candidate):
                        dep_id = dep_m.group(1)
                        if dep_id not in dependency_ids:
                            dependency_ids.append(dep_id)
            continue

        if s.startswith("- "):
            kv = s[2:]
            if ":" in kv:
                k, v = kv.split(":", 1)
                k_l = k.strip().lower()
                v_s = v.strip()
                # NEVER index sealed prompt text, credentials, or private examples
                if k_l in SEALED_KEYS:
                    continue
                if k_l == "outputs":
                    for o in v_s.split(","):
                        oc = o.strip()
                        if oc and oc not in declared_outputs:
                            declared_outputs.append(oc)
                elif k_l == "when":
                    conditions.append(v_s)
                elif k_l == "sweep":
                    has_sweep = True
                elif k_l in ("max_sweep", "sweep_limit"):
                    try:
                        b_val = int(v_s)
                        max_sweep_bound = max(max_sweep_bound or 0, b_val)
                    except ValueError:
                        pass
                elif k_l == "commit" and v_s.lower() == "true":
                    has_side_effect_commit = True
                elif k_l in ("locator", "procedure", "way"):
                    for dep_m in _DEP_LOCATOR_RE.finditer(v_s):
                        dep_id = dep_m.group(1)
                        if dep_id not in dependency_ids:
                            dependency_ids.append(dep_id)

    # Verify declared inputs actually persisted (distinguish intentionally empty vs failed save)
    if status == "withdrawn":
        completeness_state = "withdrawn"
    elif declared_inputs and persisted_inputs is not None and len(persisted_inputs) == 0 and not inputs_declared_empty:
        completeness_state = "incomplete_save"
    elif not title or not step_types:
        completeness_state = "incomplete_save"
    else:
        completeness_state = "complete"

    public_desc = " ".join(desc_lines)[:1000]
    is_public = visibility == "public" and status == "active"

    return {
        "procedure_id": procedure_id,
        "current_version_id": version_id,
        "goal_id": goal_id,
        "visibility": visibility,
        "status": status,
        "indexable_public": is_public,
        "completeness_state": completeness_state,
        "inputs_declared_empty": bool(inputs_declared_empty),
        "title": title if is_public else "",
        "description": public_desc if is_public else "",
        "declared_inputs": declared_inputs if is_public else [],
        "declared_outputs": declared_outputs if is_public else [],
        "step_types": sorted(set(step_types)) if is_public else [],
        "conditions_count": len(conditions),
        "has_human_checkpoint": has_human_checkpoint,
        "has_sweep": has_sweep,
        "max_sweep_bound": max_sweep_bound,
        "has_side_effect_commit": has_side_effect_commit,
        "dependency_ids": dependency_ids if is_public else [],
        "lexical_text": f"{title} {public_desc} {' '.join(declared_outputs)}" if is_public else "",
        "sealed_excluded": bool(sealed_blobs_present or True),
    }
