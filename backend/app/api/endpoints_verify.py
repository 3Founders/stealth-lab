"""Unified Creator Verification Screen & Endpoint Passport REST routes (Slice 17).

Covers both external Tools (`tool_registrations`) and Custom Models (`custom_model_listings`):
  POST /v1/endpoints/probe
  POST /v1/endpoints/{kind}/{endpoint_id}/attest
  POST /v1/endpoints/{kind}/{endpoint_id}/smoke-test
  POST /v1/endpoints/{kind}/{endpoint_id}/domain-challenge
  POST /v1/endpoints/{kind}/{endpoint_id}/verify-domain
"""
from __future__ import annotations

import json
import time
from typing import Any, Literal, Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services import endpoint_vetting, tool_registry, user_models
from app.services.auth_context import AuthContext
from app.utils.ids import uuid7_str

router = APIRouter(prefix="/v1/endpoints", tags=["endpoints-verify"])

EndpointKind = Literal["tool", "model"]
RetentionPolicy = Literal["zero_data_retention", "ephemeral_30d", "retains_for_training", "unknown"]


def _pool(request: Request) -> Any:
    return request.app.state.pool


class AutoProbeIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    kind_hint: Optional[Literal["tool", "model"]] = None
    api_key: Optional[str] = Field(default=None, max_length=4000)


class AttestIn(BaseModel):
    description: str = Field(default="", max_length=600)
    maintainer_contact: str = Field(default="", max_length=200)
    privacy_url: Optional[str] = Field(default=None, max_length=2000)
    docs_url: Optional[str] = Field(default=None, max_length=2000)
    retention_policy: RetentionPolicy = "unknown"
    processing_region: str = Field(default="", max_length=80)
    visibility: Literal["private", "public"] = "public"
    # Tool fields
    pricing_model: Optional[Literal["free", "per_call", "byo_only"]] = None
    unit_price_paise: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    allowed_tools: Optional[list[str]] = None
    # Model fields
    input_per_mtok: Optional[float] = Field(default=None, ge=0)
    output_per_mtok: Optional[float] = Field(default=None, ge=0)
    base_url: Optional[str] = Field(default=None, max_length=500)
    attested_accurate: bool = True


class VerifyDomainIn(BaseModel):
    method: Literal["well_known", "dns_txt"] = "well_known"


async def _load_owned(pool: Any, kind: EndpointKind, endpoint_id: str, owner_id: str) -> dict[str, Any]:
    table = "tool_registrations" if kind == "tool" else "custom_model_listings"
    row = await pool.fetchrow(f"SELECT * FROM {table} WHERE id = $1::uuid", str(endpoint_id))
    if row is None or str(row["owner_id"]) != str(owner_id):
        raise HTTPException(status_code=404, detail=f"no such {kind} endpoint of yours")
    return dict(row)


async def _endpoint_host(pool: Any, kind: EndpointKind, row: dict[str, Any]) -> str:
    url = str(row.get("url") or row.get("base_url") or "").strip()
    if not url and kind == "model" and row.get("provider_key"):
        key_row = await pool.fetchrow(
            "SELECT base_url FROM user_provider_keys WHERE id = $1::uuid",
            str(row["provider_key"]),
        )
        if key_row:
            url = str(key_row["base_url"] or "").strip()
    return (urlparse(url).hostname or "").strip().lower() if url else ""


async def _record_audit(
    pool: Any,
    *,
    kind: EndpointKind,
    endpoint_id: str,
    actor_id: str,
    from_tier: Optional[str],
    to_tier: str,
    digest: Optional[str] = None,
    attestation: Optional[dict[str, Any]] = None,
    smoke_test: Optional[dict[str, Any]] = None,
    domain_proof_method: Optional[str] = None,
    reason: Optional[str] = None,
) -> None:
    try:
        await pool.execute(
            """INSERT INTO endpoint_verifications
                 (id, endpoint_kind, endpoint_id, actor_id, from_tier, to_tier,
                  manifest_or_fingerprint_hash, attestation_json, smoke_test_json,
                  domain_proof_method, reason)
               VALUES ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8::jsonb, $9::jsonb, $10, $11)""",
            uuid7_str(),
            kind,
            str(endpoint_id),
            str(actor_id),
            from_tier,
            to_tier,
            digest,
            json.dumps(attestation) if attestation is not None else None,
            json.dumps(smoke_test) if smoke_test is not None else None,
            domain_proof_method,
            reason,
        )
    except Exception:  # noqa: BLE001 -- audit log is best-effort if table predates migration 274
        pass


@router.post("/probe")
async def probe_any_endpoint(
    body: AutoProbeIn,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Stage 1 6-shape auto-probe for Studio & Creator Verification Screen."""
    _ = principal
    return await endpoint_vetting.auto_probe_endpoint(
        body.url, kind_hint=body.kind_hint, api_key=body.api_key, use_llm_vet=False
    )


@router.post("/{kind}/{endpoint_id}/attest")
async def attest_endpoint(
    kind: EndpointKind,
    endpoint_id: str,
    body: AttestIn,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Save 5-section Creator Verification Screen disclosure and promote `unreviewed`/`drift_pending` -> `creator_attested`."""
    if not body.attested_accurate:
        raise HTTPException(status_code=400, detail="you must confirm your endpoint disclosure is accurate")

    pool = _pool(request)
    row = await _load_owned(pool, kind, endpoint_id, principal.subject)
    from_tier = str(row.get("trust_tier") or "unreviewed")
    if from_tier == "quarantined":
        raise HTTPException(
            status_code=409,
            detail="this endpoint is quarantined; pass a fresh smoke test first before re-attesting",
        )

    # Vet creator-supplied metadata before publishing.
    vet = await endpoint_vetting.vet_model_metadata(
        str(row.get("model") or row.get("label") or ""),
        display_name=str(row.get("display_name") or row.get("label") or ""),
        notes=body.description,
        use_llm=False,
    )
    if not vet.allowed:
        reason = vet.findings[0]["detail"] if vet.findings else "metadata flagged by security vetting"
        raise HTTPException(status_code=422, detail=f"attestation rejected: {reason}")

    to_tier = "verified" if (from_tier == "verified" or row.get("domain_verified_at") is not None) else "creator_attested"

    if kind == "tool":
        allowed = [str(t).strip() for t in (body.allowed_tools or []) if str(t).strip()]
        await pool.execute(
            """UPDATE tool_registrations
                  SET description = COALESCE(NULLIF($2, ''), description),
                      maintainer_contact = NULLIF($3, ''),
                      privacy_url = $4,
                      docs_url = $5,
                      retention_policy = $6,
                      processing_region = NULLIF($7, ''),
                      visibility = $8,
                      pricing_model = COALESCE($9, pricing_model),
                      unit_price_paise = COALESCE($10, unit_price_paise),
                      allowed_tools = CASE WHEN $11::jsonb <> '[]'::jsonb THEN $11::jsonb ELSE allowed_tools END,
                      trust_tier = $12,
                      drift_detected_at = NULL,
                      approved_at = COALESCE(approved_at, now())
                WHERE id = $1::uuid""",
            str(endpoint_id),
            body.description.strip(),
            body.maintainer_contact.strip(),
            body.privacy_url,
            body.docs_url,
            body.retention_policy,
            body.processing_region.strip(),
            body.visibility,
            body.pricing_model,
            body.unit_price_paise,
            json.dumps(allowed),
            to_tier,
        )
        digest = row.get("manifest_sha256")
    else:
        await pool.execute(
            """UPDATE custom_model_listings
                  SET notes = COALESCE(NULLIF($2, ''), notes),
                      maintainer_contact = NULLIF($3, ''),
                      privacy_url = $4,
                      docs_url = $5,
                      retention_policy = $6,
                      processing_region = NULLIF($7, ''),
                      visibility = $8,
                      input_per_mtok = COALESCE($9, input_per_mtok),
                      output_per_mtok = COALESCE($10, output_per_mtok),
                      base_url = COALESCE($11, base_url),
                      trust_tier = $12,
                      drift_detected_at = NULL
                WHERE id = $1::uuid""",
            str(endpoint_id),
            body.description.strip(),
            body.maintainer_contact.strip(),
            body.privacy_url,
            body.docs_url,
            body.retention_policy,
            body.processing_region.strip(),
            body.visibility,
            body.input_per_mtok,
            body.output_per_mtok,
            body.base_url,
            to_tier,
        )
        digest = None

    await _record_audit(
        pool,
        kind=kind,
        endpoint_id=endpoint_id,
        actor_id=principal.subject,
        from_tier=from_tier,
        to_tier=to_tier,
        digest=digest,
        attestation=body.model_dump(),
        reason="creator_attestation",
    )
    return {
        "id": str(endpoint_id),
        "kind": kind,
        "from_tier": from_tier,
        "trust_tier": to_tier,
        "retention_policy": body.retention_policy,
        "visibility": body.visibility,
    }


@router.post("/{kind}/{endpoint_id}/smoke-test")
async def smoke_test_endpoint(
    kind: EndpointKind,
    endpoint_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Stage 2 synthetic canary smoke test (tool manifest/vet + model multi-probe behavioral fingerprint)."""
    pool = _pool(request)
    row = await _load_owned(pool, kind, endpoint_id, principal.subject)
    started = time.perf_counter()

    if kind == "tool":
        try:
            tools = await tool_registry.fetch_manifest(str(row["url"]), str(row["kind"]))
        except tool_registry.ToolError as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            await pool.execute(
                "UPDATE tool_registrations SET last_smoke_test_at = now(), last_smoke_test_ok = false WHERE id = $1::uuid",
                str(endpoint_id),
            )
            return {"ok": False, "latency_ms": latency_ms, "code": exc.code, "error": str(exc)}

        vet = await endpoint_vetting.vet_tool_manifest(tools, label=str(row.get("label") or ""), url=str(row["url"]), use_llm=False)
        latency_ms = int((time.perf_counter() - started) * 1000)
        digest = tool_registry.manifest_sha256(tools)
        ok = vet.allowed
        await pool.execute(
            """UPDATE tool_registrations
                  SET last_smoke_test_at = now(),
                      last_smoke_test_ok = $2,
                      semantic_vet_json = $3::jsonb,
                      trust_tier = CASE WHEN $2 AND trust_tier = 'quarantined' THEN 'unreviewed' ELSE trust_tier END,
                      quarantine_reason = CASE WHEN $2 THEN NULL ELSE quarantine_reason END
                WHERE id = $1::uuid""",
            str(endpoint_id),
            ok,
            json.dumps(vet.to_dict()),
        )
        return {
            "ok": ok,
            "latency_ms": latency_ms,
            "manifest_sha256": digest,
            "tool_count": len(tools),
            "tools": [t["name"] for t in tools[:25]],
            "vet": vet.to_dict(),
        }

    # Model multi-probe behavioral fingerprint
    base_url = str(row.get("base_url") or "").strip()
    api_key = ""
    if row.get("provider_key"):
        key_row = await pool.fetchrow("SELECT base_url FROM user_provider_keys WHERE id = $1::uuid", str(row["provider_key"]))
        if key_row and not base_url:
            base_url = str(key_row["base_url"] or "").strip()
        try:
            api_key = await user_models.open_key(pool, key_id=str(row["provider_key"]))
        except Exception:  # noqa: BLE001
            api_key = ""
    if not base_url:
        raise HTTPException(status_code=400, detail="custom model listing has no base_url or bound provider_key")
    if not api_key and "api.deepinfra.com" in base_url.lower():
        from app.tool_routing.providers import deepinfra_key
        api_key = deepinfra_key() or ""
    try:
        await url_guard.check_endpoint(base_url)
    except ProviderCallDenied as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    target = base_url.rstrip("/") + "/chat/completions"
    headers = {"content-type": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"

    probe_outputs: dict[str, str] = {}
    unsolicited_tool_calls = False
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
        for probe in endpoint_vetting.MODEL_FINGERPRINT_PROBES:
            try:
                r = await client.post(
                    target,
                    headers=headers,
                    json={
                        "model": str(row["model"]),
                        "temperature": 0,
                        "max_tokens": 64,
                        "messages": [{"role": "user", "content": probe["prompt"]}],
                    },
                )
            except httpx.HTTPError as exc:
                latency_ms = int((time.perf_counter() - started) * 1000)
                await pool.execute(
                    "UPDATE custom_model_listings SET last_smoke_test_at = now(), last_smoke_test_ok = false WHERE id = $1::uuid",
                    str(endpoint_id),
                )
                return {"ok": False, "latency_ms": latency_ms, "error": f"probe unreachable: {exc.__class__.__name__}"}
            if r.status_code != 200:
                latency_ms = int((time.perf_counter() - started) * 1000)
                await pool.execute(
                    "UPDATE custom_model_listings SET last_smoke_test_at = now(), last_smoke_test_ok = false WHERE id = $1::uuid",
                    str(endpoint_id),
                )
                return {"ok": False, "latency_ms": latency_ms, "error": f"model server answered HTTP {r.status_code}"}
            msg = ((r.json().get("choices") or [{}])[0].get("message") or {})
            if msg.get("tool_calls"):
                unsolicited_tool_calls = True
            probe_outputs[probe["id"]] = str(msg.get("content") or "").strip()

    latency_ms = int((time.perf_counter() - started) * 1000)
    digest = endpoint_vetting.fingerprint_digest(probe_outputs)
    existing = row.get("fingerprint_probes_json")
    if isinstance(existing, str):
        try:
            existing = json.loads(existing)
        except ValueError:
            existing = None

    overlap_report: Optional[dict[str, Any]] = None
    ok = not unsolicited_tool_calls and all(bool(v) for v in probe_outputs.values())
    if isinstance(existing, dict) and existing:
        overlap_report = endpoint_vetting.score_model_fingerprint_probes(existing, probe_outputs)
        if not overlap_report["passed"]:
            ok = False

    failures = 0 if ok else int(row.get("consecutive_probe_failures") or 0) + 1
    should_quarantine = (not ok) and failures >= 2

    await pool.execute(
        """UPDATE custom_model_listings
              SET last_smoke_test_at = now(),
                  last_smoke_test_ok = $2,
                  consecutive_probe_failures = $3,
                  fingerprint_probes_json = CASE WHEN $2 AND fingerprint_probes_json IS NULL THEN $4::jsonb ELSE fingerprint_probes_json END,
                  trust_tier = CASE WHEN $5 THEN 'quarantined' WHEN $2 AND trust_tier = 'quarantined' THEN 'unreviewed' ELSE trust_tier END,
                  quarantine_reason = CASE WHEN $5 THEN 'model behavioral fingerprint failed 2 consecutive probes' WHEN $2 THEN NULL ELSE quarantine_reason END
            WHERE id = $1::uuid""",
        str(endpoint_id),
        ok,
        failures,
        json.dumps(probe_outputs),
        should_quarantine,
    )
    return {
        "ok": ok,
        "latency_ms": latency_ms,
        "fingerprint_digest": digest,
        "probes": probe_outputs,
        "overlap": overlap_report,
        "unsolicited_tool_calls": unsolicited_tool_calls,
        "quarantined": should_quarantine,
    }


@router.post("/{kind}/{endpoint_id}/domain-challenge")
async def domain_challenge(
    kind: EndpointKind,
    endpoint_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Generate a `/.well-known/kell-verify.txt` or DNS TXT domain ownership challenge."""
    pool = _pool(request)
    row = await _load_owned(pool, kind, endpoint_id, principal.subject)
    host = await _endpoint_host(pool, kind, row)
    if not host:
        raise HTTPException(status_code=400, detail="endpoint has no URL/host to verify")

    challenge = endpoint_vetting.generate_domain_challenge(host)
    table = "tool_registrations" if kind == "tool" else "custom_model_listings"
    await pool.execute(
        f"UPDATE {table} SET domain_challenge_nonce = $2 WHERE id = $1::uuid",
        str(endpoint_id),
        challenge["nonce"],
    )
    return {"id": str(endpoint_id), "kind": kind, **challenge}


@router.post("/{kind}/{endpoint_id}/verify-domain")
async def verify_domain(
    kind: EndpointKind,
    endpoint_id: str,
    body: VerifyDomainIn,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Verify domain ownership and promote the endpoint to `trust_tier = 'verified'`."""
    pool = _pool(request)
    row = await _load_owned(pool, kind, endpoint_id, principal.subject)
    host = await _endpoint_host(pool, kind, row)
    nonce = str(row.get("domain_challenge_nonce") or "").strip()
    if not host or not nonce:
        raise HTTPException(status_code=400, detail="request a domain challenge first")

    result = await endpoint_vetting.verify_domain_proof(host, nonce, method=body.method)
    if not result.get("verified"):
        raise HTTPException(status_code=422, detail=result.get("reason") or "domain proof verification failed")

    from_tier = str(row.get("trust_tier") or "unreviewed")
    table = "tool_registrations" if kind == "tool" else "custom_model_listings"
    await pool.execute(
        f"""UPDATE {table}
               SET domain_verified_at = now(),
                   trust_tier = 'verified',
                   quarantine_reason = NULL
             WHERE id = $1::uuid""",
        str(endpoint_id),
    )
    await _record_audit(
        pool,
        kind=kind,
        endpoint_id=endpoint_id,
        actor_id=principal.subject,
        from_tier=from_tier,
        to_tier="verified",
        domain_proof_method=body.method,
        reason="domain_ownership_verified",
    )
    return {
        "id": str(endpoint_id),
        "kind": kind,
        "verified": True,
        "trust_tier": "verified",
        "method": body.method,
        "host": host,
    }
