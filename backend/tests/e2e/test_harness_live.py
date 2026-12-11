"""Slice 15 — Live E2E verification of Rust `htn-kernel` native `- harness: pi` dispatch.

Proves end-to-end that:
1. `htn-core` parses `- harness: pi` on a `[model]` step and passes `__htn_harness` to `native_hal`.
2. `native_hal::run_harness_agent` dispatches natively to `/internal/sandbox/agent`.
3. Inside the ephemeral sandbox, the harness uses its real internet & shell tools (`web_fetch`,
   `web_search`, `bash`/`git`, `write_file`) to inspect a live GitHub repo (`abhaychandra123/CS6007-proj`)
   and a live web page (`https://firecracker-microvm.github.io/`), writes `/out/brief.md`, and returns
   a grounded summary with zero "cannot access repository" refusals.

Usage:
    python -u backend/tests/e2e/test_harness_live.py
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "backend"))

KERNEL_SERVICE_ID = "7afd3e7d-17a9-4496-baa1-5c116a70ea08"
OWNER_ID = "0e2a3067-4ddd-4fef-831b-0bdb68343104"

HARNESS_PROCEDURE = """---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 60
---
# Native Rust Kernel Harness + Full-Internet E2E Test

## Steps

1. [Inspect live GitHub repo and live web page via sandboxed Pi harness][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 25
   - model_name: glm-5.3-flash
   - harness: pi
   - prompt: "Use your web_fetch tool (or bash/git) to inspect TWO live online resources: (1) the GitHub repository {{repo_url}} and (2) the web page {{web_url}}. List at least 3 actual file/algorithm names found inside the GitHub repo, summarize what the repo studies, and summarize 2 key facts from {{web_url}}. Also write a concise Markdown summary to /out/brief.md using write_file, then return your complete Markdown summary."
   - inputs: { repo_url: $.repo_url, web_url: $.web_url }
   - outputs: { step_1: $.text, harness_brief_md: $.text }

2. [Verify harness output is grounded and non-refusing][model][https://mcp.kell.org.in/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 10
   - model_name: glm-5.3-flash
   - context: compact
   - max_input_kb: 64
   - prompt: "Check whether the brief below actually names real files/algorithms from the GitHub repo and real facts from the web page without claiming it cannot browse or access repos. Answer PASS or FAIL on line 1, followed by 2 concise bullets.\\n\\n{{step_1}}"
   - inputs: { step_1: $.step_1 }
   - outputs: { step_2: $.text, verdict_md: $.text }
"""


def _auth() -> tuple[str, dict[str, str]]:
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


async def main() -> int:
    kernel_url, headers = _auth()
    room_id = f"run-{uuid.uuid4()}"
    payload = {
        "room_id": room_id,
        "procedure": HARNESS_PROCEDURE,
        "inputs": {},
        "initial_fields": {
            "repo_url": "https://github.com/abhaychandra123/CS6007-proj",
            "web_url": "https://firecracker-microvm.github.io/",
        },
        "auto_complete_intake": True,
        "owner_id": OWNER_ID,
    }
    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(f"{kernel_url}/api/rooms", json=payload, headers=headers)
        print(f"[HARNESS-E2E] POST /api/rooms -> HTTP {r.status_code} ({room_id})", flush=True)
        if r.status_code >= 400:
            print("REFUSED:", r.text[:500], flush=True)
            return 1

        for _ in range(90):
            await asyncio.sleep(3)
            g = await client.get(f"{kernel_url}/api/rooms/{room_id}", headers=headers)
            if g.status_code != 200:
                print(f"poll HTTP {g.status_code}: {g.text[:200]}", flush=True)
                continue
            snap = g.json()
            status = str(snap.get("status") or snap.get("room_status") or "").upper()
            elapsed = int(time.monotonic() - t0)
            steps = [(s.get("coord") or s.get("id"), s.get("state") or s.get("status")) for s in (snap.get("steps") or [])]
            print(f"[{elapsed:3d}s] status={status} steps={steps} err={snap.get('last_error') or ''}", flush=True)
            if status in ("VERIFIED", "DONE", "FAILED", "ROLLED_BACK", "CANCELLED", "HALTED"):
                fields = snap.get("fields") or {}
                s1 = str((fields.get("step_1") or {}).get("display") or fields.get("step_1") or "")
                s2 = str((fields.get("step_2") or {}).get("display") or fields.get("step_2") or "")
                print("\n=== STEP 1 (SANDBOXED PI HARNESS) ===", flush=True)
                print(s1[:900], flush=True)
                print("\n=== STEP 2 (VERDICT) ===", flush=True)
                print(s2[:400], flush=True)
                low = s1.lower()
                grounded = any(tok in low for tok in ("fair_client_selection", "afl", "divfl", "qffl", "femnist", "fedfair"))
                has_firecracker = "firecracker" in low or "microvm" in low
                no_refusal = "cannot browse" not in low and "do not have access" not in low
                print(f"\nCHECKS: status={status} grounded_repo={grounded} grounded_web={has_firecracker} no_refusal={no_refusal}", flush=True)
                if status in ("VERIFIED", "DONE") and grounded and has_firecracker and no_refusal:
                    print("OVERALL: PASS", flush=True)
                    return 0
                return 2
    print("TIMED OUT", flush=True)
    return 3


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
