"""Slice 31 — Forgiving `procedure.md` canonicalizer, wire normalizer, and SRI lock-pinning.

Mirrors `htn-core/src/normalize.rs` on the Python submission & publication side so benign author
and LLM syntax slips are deterministically repaired instead of rejected, and MCP tool manifests /
external scripts are cryptographically pinned (`sha256`) at approval time to prevent rug pulls.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

_STEP_HEADER_RE = re.compile(r"^([0-9][0-9a-zA-Z.]*)\.\s+(.+)$")
_BRACKET_RE = re.compile(r"\[([^\]]*)\]")
_KELL_TPL_RE = re.compile(r"#\s*kell-template:\s*([A-Za-z0-9_.-]+)")
_THINK_RE = re.compile(r"<(?:think|thought)>.*?(?:</(?:think|thought)>|$)", re.DOTALL)
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)(?:\n```|$)")


def canonicalize_procedure_md(raw: str) -> tuple[str, list[str]]:
    """Deterministically repair benign syntax slips in `procedure.md`.

    Returns `(canonical_markdown, diagnostics)`.
    """
    diagnostics: list[str] = []
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    out: list[str] = []
    idx = 0

    # 1. Convert leading YAML frontmatter into canonical header lines.
    if lines and lines[0].strip() == "---":
        end_idx = None
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                end_idx = j
                break
        if end_idx is not None:
            title: Optional[str] = None
            desc: Optional[str] = None
            meta: list[str] = []
            for fl in lines[1:end_idx]:
                t = fl.strip()
                if not t or t.startswith("#") or ":" not in t:
                    continue
                k, v = t.split(":", 1)
                key = k.strip().lower()
                val = v.strip().strip('"').strip("'")
                if not val:
                    continue
                if key in ("title", "name"):
                    title = val
                elif key in ("description", "summary"):
                    desc = val
                elif key in ("specializes", "domain"):
                    meta.append(f"Specializes: {val}")
                elif key == "visibility":
                    meta.append(f"Visibility: {val}")
                elif key == "pricing":
                    meta.append("Pricing: auto_paid")
                elif key in ("data-class", "data_class"):
                    meta.append(f"Data-Class: {val}")
                elif key in ("inputs", "needs"):
                    meta.append(f"Inputs: {val}")
            if title:
                out.append(f"# {title}")
            if desc:
                out.append(desc)
            out.extend(meta)
            diagnostics.append("canonicalized YAML frontmatter to standard header lines")
            idx = end_idx + 1

    in_steps = False
    current_kind = ""
    pending_env: Optional[str] = None

    while idx < len(lines):
        line = lines[idx]
        trimmed = line.strip()

        if trimmed.startswith("## "):
            if pending_env:
                out.append(f"   - env: {pending_env}")
                pending_env = None
            in_steps = trimmed.lower() == "## steps"
            current_kind = ""
            out.append(line)
            idx += 1
            continue

        if not in_steps and trimmed.lower().startswith("pricing:"):
            val = trimmed.split(":", 1)[1].strip()
            if val.lower() != "auto_paid":
                diagnostics.append("normalized Pricing header to auto_paid")
                out.append("Pricing: auto_paid")
                idx += 1
                continue

        if in_steps:
            m = _STEP_HEADER_RE.match(trimmed)
            if m:
                if pending_env:
                    out.append(f"   - env: {pending_env}")
                    pending_env = None
                coord, rest = m.group(1), m.group(2).strip()
                fixed_rest, current_kind, step_diags = _canonicalize_step_header(rest)
                diagnostics.extend(step_diags)
                out.append(f"{coord}. {fixed_rest}")
                idx += 1
                continue

            if (line.startswith(" ") or line.startswith("\t")) and trimmed.startswith("- "):
                prop = trimmed[2:].strip()
                if ":" in prop:
                    raw_k, raw_v = prop.split(":", 1)
                    key = raw_k.strip().lower()
                    val = raw_v.strip()
                    if key == "needs":
                        key = "inputs"
                        diagnostics.append("normalized `- needs:` to `- inputs:`")
                    elif key == "do" and current_kind in ("model", "tool", "agent"):
                        key = "prompt"
                        diagnostics.append("normalized `- do:` to `- prompt:` on automated step")
                    elif key == "prompt" and current_kind == "human":
                        key = "do"
                        diagnostics.append("normalized `- prompt:` to `- do:` on human step")
                    if key == "prompt":
                        tpl_m = _KELL_TPL_RE.search(val)
                        if tpl_m:
                            pending_env = tpl_m.group(1)
                            diagnostics.append(f"promoted `# kell-template: {pending_env}` to `- env: {pending_env}`")
                    prop = f"{key}: {val}"
                if not line.startswith("   - "):
                    diagnostics.append("normalized step property indentation to 3 spaces")
                out.append(f"   - {prop}")
                idx += 1
                continue

        out.append(line)
        idx += 1

    if pending_env:
        out.append(f"   - env: {pending_env}")

    return "\n".join(out), diagnostics


def _canonicalize_step_header(rest: str) -> tuple[str, str, list[str]]:
    diags: list[str] = []
    # Extract contiguous leading `[...]` groups.
    brackets: list[str] = []
    cursor = rest.strip()
    while cursor.startswith("["):
        end = cursor.find("]")
        if end < 0:
            break
        brackets.append(cursor[1:end])
        cursor = cursor[end + 1 :].lstrip()

    if not brackets:
        is_stub = rest.startswith("TODO") or "[?]" in rest
        clean_title = re.sub(r"^TODO:?\s*", "", rest).replace("[?]", "").strip()
        if is_stub:
            diags.append("expanded stub step to [human][human:self]")
            return f"[{clean_title}][human][human:self]", "human", diags
        diags.append("expanded Level-0 bare step to [model][auto]")
        return f"[{clean_title}][model][auto]", "model", diags

    if len(brackets) == 1:
        title = brackets[0].strip()
        if title == "?" or title.startswith("TODO"):
            diags.append("expanded incomplete stub step to [human][human:self]")
            return f"[{title}][human][human:self]", "human", diags
        diags.append("defaulted missing step kind/target to [model][auto]")
        return f"[{title}][model][auto]", "model", diags

    if len(brackets) >= 2 and brackets[1].strip() == "?":
        diags.append("expanded `[?]` step stub to [human][human:self]")
        return f"[{brackets[0].strip()}][human][human:self]", "human", diags

    kind = brackets[1].strip().lower()
    if kind == "tool" and len(brackets) >= 3:
        target = brackets[2].strip()
        # Support `A | B` fallback chains while stripping `tool:` / `tool://` from each branch.
        parts = [p.strip() for p in target.split("|") if p.strip()]
        cleaned_parts: list[str] = []
        changed = False
        for p in parts:
            c = p
            if c.startswith("tool://"):
                c = c[7:]
                changed = True
            elif c.startswith("tool:"):
                c = c[5:]
                changed = True
            cleaned_parts.append(c)
        if changed:
            brackets[2] = " | ".join(cleaned_parts)
            diags.append(f"stripped `tool:` prefix from tool target `{target}` -> `{brackets[2]}`")

    rebuilt = "".join(f"[{b}]" for b in brackets)
    return rebuilt, kind, diags


def compute_sri_hash(payload: str | bytes) -> str:
    """Compute a Subresource Integrity (`sha256-<hex>`) digest for scripts, manifests, or docs."""
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    return f"sha256-{hashlib.sha256(data).hexdigest()}"


def pin_tool_manifest_sri(tools_list: list[dict[str, Any]]) -> str:
    """Cryptographically pin an MCP server's `tools/list` metadata (name, description, inputSchema).

    Any silent remote edit to a tool description or schema (MCP tool poisoning / rug pull) produces
    a different digest and triggers re-verification before dispatch.
    """
    canonical = sorted(
        (
            {
                "name": str(t.get("name") or ""),
                "description": str(t.get("description") or ""),
                "inputSchema": t.get("inputSchema") or t.get("input_schema") or {},
            }
            for t in (tools_list or [])
            if isinstance(t, dict)
        ),
        key=lambda x: x["name"],
    )
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return compute_sri_hash(encoded)


def normalize_wire_output(raw: str, media_type: str = "") -> dict[str, Any]:
    """Strip reasoning tags, unwrap fences, and deterministically repair truncated JSON."""
    reasoning_parts = [m.group(0) for m in _THINK_RE.finditer(raw or "")]
    cleaned = _THINK_RE.sub("", raw or "").strip()
    mt = (media_type or "").split(";", 1)[0].strip().lower()
    was_repaired = False

    if mt in ("application/json",) or mt.endswith("+json"):
        m = _FENCE_RE.search(cleaned)
        if m:
            cleaned = m.group(1).strip()
        try:
            json.loads(cleaned)
        except Exception:
            cleaned = _repair_truncated_json(cleaned)
            was_repaired = True

    return {
        "content": cleaned,
        "media_type": mt or "text/markdown",
        "extracted_reasoning": "\n".join(reasoning_parts) if reasoning_parts else None,
        "was_repaired": was_repaired,
    }


def _repair_truncated_json(raw: str) -> str:
    start = min((i for i in (raw.find("{"), raw.find("[")) if i >= 0), default=0)
    cand = raw[start:].strip()
    out: list[str] = []
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in cand:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch == "{":
            stack.append("}")
            out.append(ch)
        elif ch == "[":
            stack.append("]")
            out.append(ch)
        elif ch in ("}", "]"):
            while out and out[-1].isspace():
                out.pop()
            if out and out[-1] == ",":
                out.pop()
            if stack and stack[-1] == ch:
                stack.pop()
            out.append(ch)
        else:
            out.append(ch)
    if in_str:
        if esc and out:
            out.pop()
        out.append('"')
    joined = "".join(out).rstrip()
    if joined.endswith(","):
        joined = joined[:-1]
    if joined.endswith(":"):
        joined += " null"
    while stack:
        joined = joined.rstrip()
        if joined.endswith(","):
            joined = joined[:-1]
        joined += stack.pop()
    return joined
