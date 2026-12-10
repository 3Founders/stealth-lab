"""
Procedure Graph API (directive §41).

Read-only REST surface over `app.services.procedure_graph_api` --
mirrors `app/api/graph.py`'s precedent exactly: `get_scope` resolves the
viewer, every service call carries that scope, and a row the viewer
can't see is a plain 404, not a labelled placeholder (same
anti-enumeration posture `graph.py` already documents).
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, get_scope, require_authenticated_user
from app.execution.procedure_graph import ProcedureCompositionError
from app.services.access import AccessScope
from app.services.domain_search import search_global
from app.services.procedure_graph_api import (
    get_procedure_claims,
    get_procedure_detail,
    get_procedure_evidence,
    get_procedure_graph,
    get_procedure_versions,
)

router = APIRouter(prefix="/v1/procedures", tags=["procedures"])


async def get_pool(request: Request):
    return request.app.state.pool


@router.get("/search")
async def search_procedures(
    q: str,
    repository_id: Optional[str] = Query(default=None),
    project_id: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> dict[str, Any]:
    """
    Directive Sec16 convenience endpoint -- a thin, procedure-only leg of
    `domain_search.search_global` (`object_types=["procedure"]`), NOT a
    second retrieval engine: same cascade+RRF ranking `/v1/search` itself
    uses for its procedure bucket, reused verbatim. Registered before
    `/{procedure_row_id}` for readability (the UUID path convertor on
    that route already rejects the literal segment `search` on its own).
    """
    return await search_global(
        pool, q,
        object_types=["procedure"],
        repository_id=repository_id,
        project_id=project_id,
        limit=limit,
        scope=scope,
    )


# ---------------------------------------------------------------------------
# Fast contribution path (launch: "a signed-in user adds a procedure as
# fast as possible"). Two write endpoints, both authenticated, both
# private-by-default and 'candidate' — nothing a user contributes is born
# global or verified (data-flow spec INV-01/INV-03). They compose the
# existing capture path (services/procedures.capture_procedure,
# services/skill_ingestion.ingest_skill_md); NOT a second procedure store.
# ---------------------------------------------------------------------------


class ProcedureCreateBody(BaseModel):
    """The minimum a procedure needs to be useful: a name, a goal, and the
    ordered steps. Everything else is optional and derived deterministically
    (display text, retrieval document) when omitted."""

    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=4000)
    steps: list[str] = Field(default_factory=list, max_length=200)
    applicability: list[str] = Field(
        default_factory=list, max_length=50,
        description="Plain-language preconditions — when this procedure applies.",
    )
    tools: list[str] = Field(default_factory=list, max_length=50)
    failure_conditions: list[str] = Field(default_factory=list, max_length=50)
    domain: Optional[str] = Field(default=None, max_length=120)
    embed: bool = Field(
        default=True,
        description="Embed inline for immediate semantic search (one provider "
        "call). Set false for a faster write; the row is indexed later by the "
        "embedding backfill.",
    )


class ProcedureFromTextBody(BaseModel):
    """Paste a whole SKILL.md-style document (frontmatter + prose + a
    'Steps'/'Workflow' list). Parsed deterministically — no model call."""

    text: str = Field(min_length=1, max_length=100_000)
    name: Optional[str] = Field(default=None, max_length=200)
    domain: Optional[str] = Field(default=None, max_length=120)
    embed: bool = Field(
        default=True,
        description="Embed inline for immediate semantic search (one provider "
        "call). Set false for a sub-100ms write; the row is indexed later by "
        "the embedding backfill.",
    )


# The row's owner_id must equal what visibility_predicate() filters an
# owner read by. That is the AccessScope.viewer_id, which get_scope()
# derives from the *token subject* (app/api/deps.py::get_scope) — NOT the
# provisioned users.id. Writing users.id here would hide the row from its
# own creator. principal.user_id stays the key for org-membership lookups
# only.
def _owner_key(principal: AuthenticatedPrincipal) -> str:
    return principal.subject


def _created_response(result: dict, principal: AuthenticatedPrincipal) -> dict:
    return {
        "procedure_id": result["procedure_id"],
        "id": result["id"],
        "scope": "PRIVATE",
        "verification": "candidate",
        "owner_id": _owner_key(principal),
        "next": f"/v1/procedures/{result['id']}",
    }


async def _audit_private_created(pool, principal: AuthenticatedPrincipal, result: dict, via: str) -> None:
    """Phase 7 (LC-011): a private object entering storage is an
    attributable transition. Best-effort — a failed audit write must not
    fail the contribution the user is waiting on."""
    try:
        from app.services.audit import record_audit_event

        await record_audit_event(
            pool,
            actor_subject=principal.subject,
            action="private_object_created",
            object_type="procedure",
            object_id=str(result["id"]),
            actor_user_id=principal.user_id,
            details={"via": via, "visibility": "private", "verification": "candidate"},
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning("audit write failed for private_object_created")


@router.post("", status_code=201)
async def create_procedure(
    body: ProcedureCreateBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict:
    """Create a private procedure owned by the authenticated caller.

    Identity is the verified token subject — the request body carries no
    owner/user field and could not set one. Starts `candidate` / `private`;
    promotion to verified needs execution evidence, publication to global
    is a separate explicit action.
    """
    from app.services.procedures import capture_procedure
    from app.services.retrieval_document import (
        RETRIEVAL_DOCUMENT_IMPORT_VERSION,
        RETRIEVAL_DOCUMENT_VERSION,
        build_procedure_retrieval_document,
        retrieval_document_sha256,
    )

    preconditions = [p for p in body.applicability if p.strip()]
    failure_conditions = [f for f in body.failure_conditions if f.strip()]
    steps = [{"order": i, "goal": s} for i, s in enumerate(body.steps) if s.strip()]

    # Deterministic retrieval document, built here so the row is never
    # stored embedded-but-unrepresented and the embedding backfill has a
    # canonical text to work from.
    retrieval_doc = build_procedure_retrieval_document(
        {
            "name": body.name, "goal": body.goal, "steps": steps,
            "preconditions": preconditions, "invariants": [],
            "postconditions": [], "failure_conditions": failure_conditions,
            "domain": body.domain, "domain_payload": {"tools": body.tools},
        }
    )
    capture_kwargs: dict = dict(
        preconditions=preconditions,
        failure_conditions=failure_conditions,
        domain=body.domain,
        domain_payload={"tools": [t for t in body.tools if t.strip()]},
        provenance="system_pending_review",
        scope_type="user",
        scope_entity_id=_owner_key(principal),
        owner_id=_owner_key(principal),
        visibility="private",
        created_by="user_submission",
        retrieval_document=retrieval_doc,
        retrieval_document_sha256=retrieval_document_sha256(retrieval_doc),
        retrieval_document_version=RETRIEVAL_DOCUMENT_IMPORT_VERSION,
    )

    embedded = False
    embed_note: Optional[str] = None
    if body.embed:
        try:
            from app.services.classification import DataClass
            from app.services.embeddings import Embedder
            from app.services.provider_policy import ProviderPolicyDenied

            # USER_PRIVATE text. The Embedder gates the external provider
            # call on ProviderPolicyService — a private embedding never
            # reaches a provider whose policy does not permit that class
            # (INV-07 / INV-17). With only external providers configured
            # this is expected to deny; the row is still captured, just
            # without a vector, and stays owner-listable.
            try:
                vec, meta = await Embedder(
                    data_classification=DataClass.USER_PRIVATE, policy_pool=pool
                ).embed_one_with_metadata(retrieval_doc, input_type="document")
                capture_kwargs.update(
                    embedding=vec,
                    embedding_model_id=meta.model_id,
                    embedding_provider=meta.provider,
                    embedding_input_type=meta.input_type,
                    embedding_text_hash=meta.text_sha256,
                    retrieval_document_version=RETRIEVAL_DOCUMENT_VERSION,
                )
                embedded = True
            except ProviderPolicyDenied as exc:
                embed_note = f"not indexed: {exc.decision.reason}"
        except Exception:  # noqa: BLE001 — indexing is best-effort; the backfill covers a miss
            embedded = False

    try:
        result = await capture_procedure(
            pool, name=body.name, goal=body.goal, steps=steps, **capture_kwargs
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await _audit_private_created(pool, principal, result, via="structured")
    resp = _created_response(result, principal) | {"embedded": embedded}
    if embed_note:
        resp["indexing"] = embed_note
    return resp


@router.post("/from_text", status_code=201)
async def create_procedure_from_text(
    body: ProcedureFromTextBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict:
    """Create a private procedure from a pasted SKILL.md-style document.

    The document is untrusted user input: parsed deterministically, screened
    for prompt-injection, and always recorded as unreviewed
    (`system_pending_review`) private content owned by the caller.
    """
    from app.services.skill_ingestion import ingest_skill_md

    try:
        result = await ingest_skill_md(
            pool,
            body.text,
            fallback_name=body.name or "untitled-procedure",
            domain=body.domain,
            created_by="user_submission",
            owner_id=_owner_key(principal),
            visibility="private",
            scope_type="user",
            scope_entity_id=_owner_key(principal),
            embed=body.embed,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    if result.get("status") == "duplicate":
        raise HTTPException(
            409,
            {
                "detail": "a very similar procedure already exists",
                "existing_procedure_id": result["existing_procedure_id"],
                "similarity": result.get("similarity"),
            },
        )
    await _audit_private_created(pool, principal, result, via="from_text")
    return _created_response(result, principal) | {
        "embedded": result.get("embedded", False),
    }


class PublishDocumentBody(BaseModel):
    """Publishing a DOCUMENT (docs/blinkit/slice05spec.md 3.4): the bytes a buyer will run.

    Absent `body_md` keeps the original commons gate below, so an existing caller is unchanged.
    """

    body_md: str = Field(min_length=1)
    goal_name: Optional[str] = None
    author_source: Optional[dict[str, Any]] = None
    #: A creative/subjective Way (a deck, a video) with no deterministic verifier: publish it
    #: `ai_approved` rather than refusing it for the missing `.wasm`. PII and ownership still gate it.
    creative: bool = False
    price_paise: Optional[int] = Field(default=None, ge=0)
    measured_cost_paise: Optional[int] = Field(default=None, ge=0)


@router.post("/{procedure_row_id}/publish", status_code=201)
async def publish_procedure_to_commons(
    procedure_row_id: UUID,
    body: Optional[PublishDocumentBody] = None,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict:
    """Publish a document, or move a private row to the Global Commons (LC-002).

    With a `body_md`, this is the S05 document publish: normalise the Simple Markdown, validate it
    and name the offending line, hash it, write `version + 1` (older versions keep their hash), index
    its `goal:` edges, resolve its canonical Goal, and either soft-check it `ai_approved` (a creative
    Way) or leave it `submitted`.

    Without a body, it runs the original gate: ownership, scope, classification, dependency
    traversal, provenance/license, sanitization -> a fresh GLOBAL CANDIDATE.
    """
    from app.services.publication import (
        DocumentRefused,
        GoalAmbiguous,
        PublicationDenied,
        SourceProcedureNotFound,
        publish_document,
        publish_procedure,
    )

    if body is not None:
        # The body path still proves ownership: the actor must own the row they are publishing from.
        owner = await pool.fetchval(
            "SELECT owner_id FROM procedures WHERE id = $1::uuid", str(procedure_row_id))
        if owner is None:
            raise HTTPException(404, "procedure not found")
        if str(owner) != str(principal.subject):
            raise HTTPException(403, "only the Way's owner may publish it")
        try:
            return await publish_document(
                pool, body_md=body.body_md, owner_id=principal.subject,
                author_source=body.author_source, goal_name=body.goal_name, creative=body.creative,
                source_row_id=str(procedure_row_id), price_paise=body.price_paise,
                measured_cost_paise=body.measured_cost_paise)
        except DocumentRefused as exc:
            raise HTTPException(422, {"detail": exc.as_json()})
        except GoalAmbiguous as exc:
            raise HTTPException(409, {"detail": exc.as_json()})
        except PublicationDenied as exc:
            raise HTTPException(422, {"detail": "publication gate refused", "reasons": exc.reasons})

    try:
        return await publish_procedure(
            pool,
            source_row_id=str(procedure_row_id),
            actor_subject=principal.subject,
            actor_user_id=principal.user_id,
            organization_id=(principal.org_ids[0] if principal.org_ids else None),
        )
    except SourceProcedureNotFound:
        raise HTTPException(404, "procedure not found")
    except PublicationDenied as exc:
        raise HTTPException(422, {"detail": "publication gate refused", "reasons": exc.reasons})


@router.get("/{procedure_row_id}")
async def read_procedure(
    procedure_row_id: UUID,
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> dict:
    detail = await get_procedure_detail(pool, str(procedure_row_id), scope=scope)
    if detail is None:
        raise HTTPException(404, "procedure not found")
    return detail


@router.get("/{procedure_row_id}/versions")
async def read_procedure_versions(
    procedure_row_id: UUID,
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> list[dict]:
    """`procedure_row_id` names any one version row of the family --
    versions are looked up by that row's own `procedure_id` (the stable
    cross-version handle), so any live/visible member of the chain is a
    valid entry point. 404 only if THAT row itself is missing/invisible;
    an empty version list for a row that does exist is not possible
    (a row is always at least its own version)."""
    detail = await get_procedure_detail(pool, str(procedure_row_id), scope=scope)
    if detail is None:
        raise HTTPException(404, "procedure not found")
    return await get_procedure_versions(pool, detail["procedure_id"], scope=scope)


@router.get("/{procedure_row_id}/graph")
async def read_procedure_graph(
    procedure_row_id: UUID,
    depth: int = Query(default=2, ge=1, le=8),
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> dict:
    try:
        graph = await get_procedure_graph(pool, str(procedure_row_id), depth=depth, scope=scope)
    except ProcedureCompositionError as exc:
        raise HTTPException(422, str(exc)) from exc
    if graph is None:
        raise HTTPException(404, "procedure not found")
    return graph


@router.get("/{procedure_row_id}/claims")
async def read_procedure_claims(
    procedure_row_id: UUID,
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> list[dict]:
    detail = await get_procedure_detail(pool, str(procedure_row_id), scope=scope)
    if detail is None:
        raise HTTPException(404, "procedure not found")
    return await get_procedure_claims(pool, str(procedure_row_id), scope=scope)


@router.get("/{procedure_row_id}/evidence")
async def read_procedure_evidence(
    procedure_row_id: UUID,
    pool=Depends(get_pool),
    scope: AccessScope = Depends(get_scope),
) -> list[dict]:
    detail = await get_procedure_detail(pool, str(procedure_row_id), scope=scope)
    if detail is None:
        raise HTTPException(404, "procedure not found")
    return await get_procedure_evidence(pool, str(procedure_row_id), scope=scope)
