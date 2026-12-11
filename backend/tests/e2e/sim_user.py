"""Slice 15.4 — Live Production-Tool AI User Simulator (tau-bench / tau^2-bench style).

Executes full Kell procedures against live `kell-kernel` and real production tools
(no mocked tools), automatically intercepts mid-run `SUSPENDED` human checkpoints,
submits persona-driven `human-callback` payloads, and evaluates Trajectory +
Tool Health + Deliverable Provenance via `judge.py`.

Usage:
    python -u backend/tests/e2e/sim_user.py --persona impatient_changer
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from judge import evaluate_run  # noqa: E402

KERNEL_SERVICE_ID = "7afd3e7d-17a9-4496-baa1-5c116a70ea08"
OWNER_ID = "0e2a3067-4ddd-4fef-831b-0bdb68343104"

# Full Procedure 9 including real mid-run HITL checkpoint (Step 6) + parallel 7a/7b + Step 8 audit
PROCEDURE9_WITH_HITL = """---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 150
---
# Full-Capability Edge-Case Torture Test (Live AI User-Sim + Mid-Run HITL)

## Steps

2a. [Search public web via keyless Kell Web](tool://web/web_search)
   - trust: PinnedDomain
   - max_cost_inr: 5
   - inputs: { query: $.research_question }
   - outputs: { step_2a: $.body, kell_web_results: $.body }

2b. [Run semantic web search via Exa MCP](tool://exa/web_search_exa)
   - trust: PinnedDomain
   - max_cost_inr: 5
   - inputs: { query: $.research_question }
   - outputs: { step_2b: $.body, exa_web_results: $.body }

3. [Plan structured sub-queries for parallel sweep][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 10
   - model_name: glm-5.3-flash
   - prompt: "From the research question and sub-topics, output ONLY a valid JSON array of 2 crisp sub-question strings. No markdown fences.\\n\\nQuestion: {{research_question}}\\nSub-topics: {{sub_topics}}"
   - inputs: { research_question: $.research_question, sub_topics: $.sub_topics, optional_notes: $.optional_notes? }
   - outputs: { step_3: $.text, sweep_queries: $.text }

4. [Analyze each sub-question in parallel sweep][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 15
   - model_name: glm-5.3-flash
   - sweep: $.step_3
   - prompt: "Answer this sub-question in 3 crisp cited bullets using the search results below: {{item}}\\n\\nKell Web:\\n{{step_2a}}\\n\\nExa:\\n{{step_2b}}"
   - inputs: { step_2a: $.step_2a, step_2b: $.step_2b }
   - outputs: { step_4: $.text, sweep_findings: $.text }

5. [Fetch live GitHub repository & primary web link via keyless Kell Web](tool://web/web_fetch)
   - trust: PinnedDomain
   - max_cost_inr: 5
   - inputs: { url: $.seed_url }
   - outputs: { step_5: $.body, primary_source_md: $.body }

6. [Confirm scope and headline angle before final deliverables][human][human:self]
   - assignee: buyer
   - outputs: { confirmed_headline: $.confirmed_headline, step_6: $.text }

7a. [Build interactive HTML executive slide deck][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 15
   - model_name: glm-5.3-flash
   - prompt: "Using the sweep findings, primary source, and the user's confirmed headline below, build a compact zero-dependency 5-slide HTML deck (<!DOCTYPE html>...</html>) with inline CSS and Prev/Next buttons. Reflect the user's confirmed headline prominently.\\n\\nConfirmed headline: {{confirmed_headline}}\\n\\nSweep findings:\\n{{step_4}}\\n\\nPrimary source:\\n{{step_5}}"
   - inputs: { confirmed_headline: $.confirmed_headline, step_4: $.step_4, step_5: $.step_5 }
   - outputs: { step_7a: $.text, executive_deck_html: $.text }

7b. [Build publication-grade LaTeX Beamer deck][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 15
   - model_name: glm-5.3-flash
   - prompt: "Using the sweep findings and confirmed headline below, write a concise compilable LaTeX Beamer deck starting with \\\\documentclass[aspectratio=169]{beamer} and ending with \\\\end{document}. Reflect the user's confirmed headline.\\n\\nConfirmed headline: {{confirmed_headline}}\\n\\nSweep findings:\\n{{step_4}}"
   - inputs: { confirmed_headline: $.confirmed_headline, step_4: $.step_4 }
   - outputs: { step_7b: $.text, presentation_tex: $.text }

8. [Run final rigor and citation audit][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 10
   - model_name: glm-5.3-flash
   - prompt: "Audit step_7a (HTML deck) and step_7b (LaTeX deck) against step_4 (sweep findings) and confirmed_headline ({{confirmed_headline}}). Verify the user's mid-run override was respected. Output a concise Pass/Needs-Revision verdict.\\n\\nfindings:\\n{{step_4}}\\n\\nhtml:\\n{{step_7a}}\\n\\nlatex:\\n{{step_7b}}"
   - inputs: { confirmed_headline: $.confirmed_headline, step_4: $.step_4, step_7a: $.step_7a, step_7b: $.step_7b }
   - outputs: { step_8: $.text, rigor_audit_md: $.text }
"""


def _load_kernel_auth() -> tuple[str, dict[str, str]]:
    kernel_url = (os.environ.get("HTN_KERNEL_URL") or "https://kell-kernel-production.up.railway.app").rstrip("/")
    if not os.environ.get("HTN_INTERNAL_TOKEN") or not os.environ.get("HTN_SUBJECT_SECRET"):
        raw = subprocess.check_output(
            ["railway", "variables", "-s", KERNEL_SERVICE_ID, "-e", "production", "--json"],
            shell=True,
        )
        rw = json.loads(raw)
        os.environ.update({k: str(v) for k, v in rw.items()})

    from app.api import room_canvas  # noqa: E402

    headers = {
        "content-type": "application/json",
        "X-HTN-Internal-Token": os.environ["HTN_INTERNAL_TOKEN"],
        "X-HTN-Subject": OWNER_ID,
        "X-HTN-Subject-Token": room_canvas.subject_token(OWNER_ID, None) or "",
    }
    return kernel_url, headers


def _load_persona(name: str) -> dict[str, Any]:
    path = Path(__file__).resolve().parent / "personas.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    personas = data.get("personas") or {}
    if name not in personas:
        raise ValueError(f"Unknown persona {name!r}; choose from {sorted(personas.keys())}")
    return personas[name]


async def run_simulated_hitl(persona_name: str = "impatient_changer") -> int:
    persona = _load_persona(persona_name)
    kernel_url, headers = _load_kernel_auth()
    room_id = f"run-{uuid.uuid4()}"

    initial_fields: dict[str, Any] = {
        "research_question": "Firecracker microVMs vs gVisor containers for multi-tenant AI agent sandboxes 2026",
        "sub_topics": "Cold-start latency, Syscall & kernel isolation security",
        "seed_url": "https://github.com/abhaychandra123/CS6007-proj",
    }
    if not persona.get("omit_optional", True):
        initial_fields["optional_notes"] = "Focus on production Kubernetes and microVM density metrics."

    payload = {
        "room_id": room_id,
        "procedure": PROCEDURE9_WITH_HITL,
        "inputs": {},
        "initial_fields": initial_fields,
        "auto_complete_intake": True,
        "owner_id": OWNER_ID,
    }

    t0 = time.monotonic()
    hitl_resumed = False
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(f"{kernel_url}/api/rooms", json=payload, headers=headers)
        print(f"[SIM:{persona_name}] POST /api/rooms -> HTTP {r.status_code} ({room_id})", flush=True)
        if r.status_code >= 400:
            print("REFUSED:", r.text[:500], flush=True)
            return 1

        final_snap: dict[str, Any] = {}
        for _ in range(90):
            await asyncio.sleep(3)
            g = await client.get(f"{kernel_url}/api/rooms/{room_id}", headers=headers)
            if g.status_code != 200:
                print(f"poll HTTP {g.status_code}: {g.text[:200]}", flush=True)
                continue
            snap = g.json()
            final_snap = snap
            status = str(snap.get("status") or snap.get("room_status") or "").upper()
            elapsed = int(time.monotonic() - t0)
            steps_summary = [
                (s.get("coord") or s.get("id"), s.get("state") or s.get("status"))
                for s in (snap.get("steps") or [])
            ]
            print(f"[{elapsed:3d}s] status={status} steps={steps_summary}", flush=True)

            # Intercept mid-run SUSPENDED HITL checkpoint and answer as the simulated human persona!
            pause = snap.get("pause")
            if not hitl_resumed and (status == "SUSPENDED" or snap.get("suspended") or isinstance(pause, dict)):
                coord = "6"
                callback_id = ""
                if isinstance(pause, dict):
                    coord = str(pause.get("coord") or coord)
                    callback_id = str(pause.get("callback_id") or "")
                if not callback_id:
                    for st in snap.get("steps") or []:
                        if str(st.get("state") or st.get("status") or "").upper() == "SUSPENDED":
                            coord = str(st.get("coord") or st.get("id") or coord)
                            callback_id = str(st.get("callback_id") or "")
                            break
                override_text = str(persona.get("mid_run_override") or "Approved")
                cb_body = {
                    "callback_id": callback_id,
                    "payload": {
                        "confirmed_headline": override_text,
                        "text": override_text,
                    },
                }
                cb_resp = await client.post(
                    f"{kernel_url}/api/rooms/{room_id}/steps/{coord}/human-callback",
                    json=cb_body,
                    headers=headers,
                )
                print(
                    f"[{elapsed:3d}s] [AI-USER-SIM] Resumed HITL step {coord} -> HTTP {cb_resp.status_code} ({cb_resp.text[:160]})",
                    flush=True,
                )
                if cb_resp.status_code < 300:
                    hitl_resumed = True

            if status in ("VERIFIED", "DONE", "FAILED", "ROLLED_BACK", "CANCELLED", "HALTED"):
                break

    report = evaluate_run(
        final_snap,
        expect_html_key="executive_deck_html",
        expect_tex_key="presentation_tex",
        expect_audit_key="rigor_audit_md",
        omitted_optional_keys=("optional_notes",) if persona.get("omit_optional", True) else (),
        tool_step_keys=("step_2a", "step_2b", "step_5"),
        expect_sweep_key="step_4",
        expect_hitl_resumed=True,
        hitl_was_resumed=hitl_resumed,
    )
    print("\n=== SLICE 15 AI USER-SIMULATOR AUDIT REPORT ===", flush=True)
    for chk in report.checks:
        icon = "PASS" if chk["passed"] else "FAIL"
        print(f"  [{icon}] {chk['name']}: {chk['detail']}", flush=True)
    for w in report.warnings:
        print(f"  [WARN] {w}", flush=True)
    if report.failures:
        print("FAILURES:", report.failures, flush=True)
        return 2
    print(f"OVERALL: PASS ({int(time.monotonic() - t0)}s, persona={persona_name})", flush=True)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Kell AI User Simulator against live production kernel")
    parser.add_argument("--persona", default="impatient_changer")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_simulated_hitl(args.persona)))


if __name__ == "__main__":
    main()
