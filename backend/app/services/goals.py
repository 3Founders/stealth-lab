"""
Canonical Goal object (backend/db/83_goals.sql, backend/db/84_goals_
embeddings.sql) -- founder directive "ingestion.md" Sec 2: Goal is the
stable-ID linking primitive for Procedures, deliberately lighter-weight
(no steps, no invariants, no verification statistics -- those stay on
`procedures`).

This module owns the ONE write path (find_or_create_goal) so every
caller -- app/services/procedures.py::capture_procedure and any
ingestion source -- gets the same dedup discipline (ingestion.md
Sec 8):
  tier 1 -- exact normalized-name match (always on, DB-enforced twice:
    the SELECT below, and migration 83's own partial unique indexes as a
    concurrent-write backstop).
  tier 2 -- alias match (always on): a candidate whose normalized text
    matches an EXISTING goal's stored `aliases` entry is the same goal.
  semantic -- FTS + vector candidates (RRF-fused) judged by the semantic
    chain (JEV -> Gemini -> Gemma) in `judge_mode="model"`: same / narrower /
    broader / related / distinct (app/services/identity_resolution.py).
    `judge_mode="none"` runs exact/alias matching and stores the embedding but
    skips candidate generation, model judging, and decision persistence. The
    former SimHash and cosine-threshold auto-merge tiers and the raw-client
    adjudication were REMOVED: a similarity number never decides identity, a
    model does. Migration 86's `simhash` column is now unused (kept; dropping
    it is a later cleanup migration).
  Explicit merge/review workflow (ingestion.md Sec 8's last paragraph):
    `goals.status='merged'` + `merged_into_id` exist as schema support,
    but nothing here flags "these two rows look related, review them" or
    performs a merge -- not implemented.

find_or_create_goal also gates NEW rows on ingestion.md Sec 20's quality
bar (`describe_goal_quality_issue`/`GoalQualityRejected`) -- a candidate
matching a disclosed low-quality pattern (raw command echo, bare tool
name, hyper-specific file path/repo mention, vague filler-word label)
raises rather than gets written, right before the INSERT only (never
retroactively blocking a dedup hit against an existing row, good or
bad -- see that check's own comment). Heuristic, not full semantic
judgment -- a real, disclosed scope limit, not every bad Goal Sec 20
describes is mechanically detectable.

Also provides the read/product surface this Goal object exists FOR
(ingestion.md Sec 18-19): search_goals (lexical + optional semantic,
RRF-fused), get_goal (with its live Procedures), and
create_goal_from_user (the "search near matches, allow create anyway"
flow a frontend/MCP caller drives).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
from typing import Any, Optional

import asyncpg

from app.services.access import AccessScope, TenantScope
from app.services.embeddings import to_pgvector
from app.services.v0_gate import validate_provenance, validate_scope
from app.utils.ids import uuid7

_WHITESPACE_RE = re.compile(r"\s+")
# What normalize_goal_name removes: only what never changes meaning. Quote marks and backticks anywhere, and
# sentence punctuation at the very end. Every other symbol stays -- "C++" / "C#" / "a+b" / ".NET" / "x/y" are
# different Goals -- and so do non-Latin letters (the old rule deleted them, so every Chinese or Hindi name became
# the same empty key). Migration 131.
_QUOTES_RE = re.compile("[\"'`‘’“”]")
_TRAILING_PUNCT_RE = re.compile(r"[\s.!?,;:]+$")
log = logging.getLogger(__name__)


class GoalQualityRejected(ValueError):
    """Raised by find_or_create_goal (ingestion.md Sec 20) when
    `canonical_name` matches one of the disclosed low-quality patterns
    below -- a real rejection, not a warning, so a caller that doesn't
    explicitly catch it fails loudly rather than writing corpus-polluting
    junk (same "refuse rather than fabricate" posture this module's own
    model identity resolution and the skill_extraction package's abstain
    contract already use elsewhere)."""


class GoalResolutionCache(dict):
    def __init__(
        self,
        *args: Any,
        max_concurrency: int = 4,
        concurrency: Optional[int] = None,
        **kwargs: Any,
    ) -> None:
        if concurrency is not None:
            max_concurrency = concurrency
        if (
            isinstance(max_concurrency, bool)
            or not isinstance(max_concurrency, int)
            or max_concurrency < 1
        ):
            raise ValueError("max_concurrency must be a positive integer")
        super().__init__(*args, **kwargs)
        self.max_concurrency = max_concurrency
        self._locks: dict[tuple[Any, ...], asyncio.Lock] = {}
        self._semaphore = asyncio.Semaphore(max_concurrency)

    @property
    def semaphore(self) -> asyncio.Semaphore:
        return self._semaphore

    @property
    def locks(self) -> dict[tuple[Any, ...], asyncio.Lock]:
        return self._locks

    def lock_for(self, key: tuple[Any, ...]) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock


# ingestion.md Sec 20's own BAD examples ("use rg command", "fix stuff",
# "run this exact command in repo X") are the calibration set for this
# heuristic -- deliberately narrow and mechanical, NOT a claim of full
# semantic quality judgment (that would need its own LLM call per new
# Goal; a real, disclosed scope limit, not attempted here). Only catches
# the clear/mechanical failure modes Sec 20 names; a subtly-bad-but-not-
# mechanically-detectable Goal (e.g. an oddly-specific but grammatically
# fine phrase) still gets through -- left to the explicit merge/review
# workflow ingestion.md Sec 8 already describes as schema-supported-but-
# unimplemented, not solved here.
_VAGUE_FILLER_WORDS = frozenset({
    "stuff", "things", "thing", "issue", "issues", "problem", "problems",
    "bug", "bugs", "it", "this", "that", "fix", "handle", "do", "make",
    "misc", "stuffs", "whatever", "something", "somehow",
})
_COMMAND_TOOL_NAMES = frozenset({
    "rg", "grep", "git", "npm", "npx", "pnpm", "yarn", "pytest", "python",
    "python3", "node", "curl", "wget", "make", "cargo", "go", "docker",
    "kubectl", "ls", "cat", "sed", "awk", "bash", "sh", "pip",
})
# "use rg command" / "run the deploy script" -- a bare tool/command name
# sandwiched between an imperative verb and a generic noun for "a command",
# not a description of the outcome it produces.
_COMMAND_ECHO_RE = re.compile(
    r"^(use|run|call|execute|invoke) \w+ (command|script|tool|cli)$"
)
# "run this exact command in repo X" -- names the ACT of running something
# specific, not a reusable outcome.
_RUN_THIS_RE = re.compile(r"\brun (this|the) (exact |specific )?(command|script)\b")
# "src/generated/api.yaml" -- a literal file path is a hyper-specific local
# binding (ingestion.md Sec 9/20), not a generalizable outcome.
_FILE_PATH_RE = re.compile(r"[\w.-]+/[\w.-]+\.\w{1,6}\b")
_REPO_MENTION_RE = re.compile(r"\bin repo\b|\bin this repo(sitory)?\b|\brepo [a-z0-9_-]+\b")
# A backtick-delimited span with whitespace inside is a raw command/snippet
# echoed verbatim (e.g. "run `git commit -m \"...\"`") -- the failure mode
# Sec 20 actually means to catch. A single bare identifier in backticks
# (e.g. "Use the `openpyxl` library...", "the `themes/` directory") is just
# inline-code markdown around ordinary technical vocabulary inside an
# otherwise well-formed outcome sentence -- confirmed live 2026-09-22: this
# was rejecting ~45% of step-level goals from real anthropics/skills
# extractions for exactly that reason, not for describing a raw command.
_BACKTICK_SPAN_RE = re.compile(r"`([^`]*)`")


def describe_goal_quality_issue(canonical_name: str) -> Optional[str]:
    """None if `canonical_name` passes ingestion.md Sec 20's quality bar;
    otherwise a short human-readable reason it was rejected. Pure,
    read-only -- callers decide what to do with a rejection (raise,
    skip-and-log, etc.), this function only classifies."""
    normalized = normalize_goal_name(canonical_name)
    tokens = [t for t in normalized.split(" ") if t]
    if not tokens:
        return None  # the separate empty-name check in find_or_create_goal owns this case
    lowered = canonical_name.strip().lower()
    if any(" " in span for span in _BACKTICK_SPAN_RE.findall(canonical_name)):
        return "contains literal code/command syntax (backtick) -- not a described outcome"
    if _COMMAND_ECHO_RE.match(normalized) or _RUN_THIS_RE.search(lowered):
        return "reads as a raw command/tool invocation, not a reusable outcome"
    if _FILE_PATH_RE.search(canonical_name):
        return "names a hyper-specific literal file path, not a generalizable outcome"
    if _REPO_MENTION_RE.search(lowered):
        return "hyper-specific accidental local binding (names a specific repo)"
    if len(tokens) == 1 and tokens[0] in _COMMAND_TOOL_NAMES:
        return "is a bare tool/command name, not a described outcome"
    if len(tokens) <= 3 and all(t in _VAGUE_FILLER_WORDS for t in tokens):
        return "meaningless/vague label with no concrete outcome"
    return None

# RRF's smoothing constant -- same value retrieval.py's own RRF_K uses
# (the original RRF paper's value), kept identical rather than a second
# unexplained constant.
_RRF_K = 60


def normalize_goal_name(text: str) -> str:
    """Exact-match dedup key (ingestion.md Sec 8 tier 1): the name with only its meaning-free differences removed --
    Unicode compatibility form (NFKC), lowercase, no quote marks or backticks, whitespace collapsed, no sentence
    punctuation at the end. "Fix the parser." and "fix  the `parser`" share a key; "Add C++ support" and "Add C#
    support" do not (the rule before migration 131 replaced every non-[a-z0-9] character with a space, so they did,
    and the exact tier then reused the wrong Goal without a judge).

    MUST stay in lock-step with its SQL twin `normalize_goal_name()` (backend/db/131_goal_name_key.sql); see
    tests/test_goals_offline.py for the parity check against a real DB.

    Deliberately NOT stemming or semantic normalization -- "find references" and "find callers" stay distinct rows
    under this alone (candidate search + the identity judge unify true paraphrases).
    """
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _QUOTES_RE.sub("", t)
    t = _WHITESPACE_RE.sub(" ", t).strip()
    return _TRAILING_PUNCT_RE.sub("", t)


def goal_name_words(text: str) -> list[str]:
    """The words of a name, for word-overlap scoring (not identity): letters and digits in any script."""
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text or "").lower())


def goal_embedding_text(canonical_name: str, description: Optional[str] = None) -> str:
    """Canonical text a Goal's embedding is built from -- name plus
    description when present, never steps/procedures/implementations
    (those belong to THEIR OWN retrieval documents, not Goal's -- Goal
    stays the lightweight object ingestion.md Sec 2 requires)."""
    if description:
        return f"{canonical_name}\n{description}"
    return canonical_name


def _goal_visibility_predicate(
    scope: AccessScope, alias: str = "", param_index: int = 1
) -> tuple[str, list[Any]]:
    prefix = f"{alias}." if alias else ""
    if scope.is_unrestricted:
        return "TRUE", []
    if scope.viewer_id is None:
        return f"{prefix}visibility = 'public'", []
    if not scope.include_private:
        return f"{prefix}visibility = 'public'", []
    clauses = [f"{prefix}visibility = 'public'", f"{prefix}owner_id = ${param_index}"]
    params: list[Any] = [scope.viewer_id]
    if scope.org_ids:
        index = param_index + 1
        clauses.append(
            f"({prefix}visibility = 'org' AND {prefix}scope_type = 'organization' "
            f"AND {prefix}scope_entity_id = ANY(${index}::text[]))"
        )
        params.append(list(scope.org_ids))
    return "(" + " OR ".join(clauses) + ")", params


async def _find_remote_exact(pool, normalized: str, canonical_name: str, scope_type: str, scope_entity_id) -> Optional[dict]:
    """Exact identity across ALL shards: the global goal_names index (name) and the goal projection
    (aliases) -- then the canonical row is read from its home shard."""
    from app.services.shards import HOME_SHARD, pools_for

    scope_key = "global" if scope_type == "global" else f"{scope_type}:{scope_entity_id or ''}"
    hit = await pool.fetchrow(
        "SELECT goal_id::text AS id, home_shard_id FROM goal_names "
        "WHERE scope_key = $1 AND normalize_goal_name(canonical_name) = normalize_goal_name($2)",
        scope_key, canonical_name)
    if hit is None:
        hit = await pool.fetchrow(
            "SELECT goal_id::text AS id, home_shard_id FROM goal_search_index WHERE home_shard_id <> $1 AND status <> 'merged' "
            "AND COALESCE(scope_type, 'global') = $2 AND COALESCE(scope_entity_id, '') = COALESCE($3, '') "
            "AND EXISTS (SELECT 1 FROM unnest(aliases) a WHERE normalize_goal_name(a) = normalize_goal_name($4)) LIMIT 1",
            HOME_SHARD, scope_type, scope_entity_id, canonical_name)
    if hit is None or hit["home_shard_id"] == HOME_SHARD:
        return None
    shard_pool = await pools_for(pool).get(hit["home_shard_id"])
    row = await shard_pool.fetchrow("SELECT id, canonical_name FROM goals WHERE id = $1::uuid", hit["id"])
    if row is None:
        return None
    return {"id": str(row["id"]), "canonical_name": row["canonical_name"], "created": False,
            "home_shard_id": hit["home_shard_id"], "decision": "exact_match"}


async def _finish_remote_goal(pool, goal_id: str) -> None:
    """After a remote canonical write: queue the projection (durable) and apply it now (best effort),
    so the goal is searchable/identifiable immediately by concurrent workers."""
    from app.services.search_projection import enqueue, project_object
    from app.services.shards import pools_for

    try:
        await enqueue(pool, "goal", goal_id)
    except Exception:
        log.warning("goal %s projection enqueue failed after canonical write", goal_id, exc_info=True)
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await project_object(conn, "goal", goal_id, pools=pools_for(pool))
    except Exception:
        log.warning("goal %s immediate projection failed after canonical write", goal_id, exc_info=True)


async def find_or_create_goal(
    pool: asyncpg.Pool,
    *,
    canonical_name: str,
    scope_type: str,
    scope_entity_id: Optional[str] = None,
    provenance: str,
    description: Optional[str] = None,
    objective: Optional[str] = None,
    constraints: Optional[list] = None,
    metadata: Optional[dict] = None,
    rationale: Optional[str] = None,
    expected_outcome: Any = None,
    verification_requirement: Optional[dict] = None,
    status: str = "candidate",
    owner_id: Optional[str] = None,
    visibility: str = "public",
    created_from: Optional[str] = None,
    aliases: Optional[list[str]] = None,
    created_by: Optional[str] = None,
    embedder: Optional[Any] = None,
    client: Optional[Any] = None,           # DEPRECATED: ignored (identity uses `judge`)
    adjudication_model: str = "",           # DEPRECATED: ignored
    judge: Optional[Any] = None,
    judge_mode: str = "model",
    on_unavailable: Optional[str] = None,
    job_id: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Exact-name/alias identity, then semantic identity resolution
    (identity_resolution.resolve_goal_identity: FTS+vector candidates ->
    JEV/NLI judge) before inserting. Returns {"id": str, "canonical_name":
    str, "created": bool}.

    `scope_type`/`provenance` are REQUIRED and V0-gated (Band 1.3
    discipline, same as `capture_procedure` -- "nothing enters without
    scope + provenance"), not defaulted to a silent 'global' -- callers
    must make an explicit choice, same as every other write path in this
    codebase.

    `embedder`: an app.services.embeddings.Embedder (or anything with an
    async `embed_one_with_metadata(text, input_type=...)`). Passing one
    stores the goal's embedding and enables the vector leg of candidate
    generation (FTS always runs) -- one embedding call, opt-in.

    `judge`: an app.services.semantic.chain.SemanticJudge (default: built
    from settings). `on_unavailable`: "raise" (default when providers are
    configured -- retryable, no silent duplicate) or "create" (default when
    none are configured; recorded as decision `judge_unavailable`).
    `judge_mode` is ``"model"`` for semantic identity resolution or
    ``"none"`` to run only exact/alias matching and retain the goal embedding
    without generating candidates, calling a judge, or recording an identity
    decision. Unsupported values are rejected before any storage access.
    `job_id`/`idempotency_key` tie the identity decision to one ingestion
    job so a replay reuses it. `client`/`adjudication_model` are DEPRECATED
    no-ops kept so existing call sites keep working.
    """
    from app.services.identity_resolution import validate_identity_job_id, validate_judge_mode

    judge_mode = validate_judge_mode(judge_mode)
    job_id = validate_identity_job_id(job_id)
    resolved_scope_type, resolved_scope_entity_id = validate_scope(
        scope_type, scope_entity_id,
        allow_global_entity_id=bool(scope_type == "global" and scope_entity_id),
    )
    validate_provenance(provenance)
    goal_metadata = dict(metadata or {})
    if rationale is not None:
        goal_metadata["rationale"] = rationale

    normalized = normalize_goal_name(canonical_name)
    if not normalized:
        raise ValueError("canonical_name must contain at least one alphanumeric character")

    if resolved_scope_type == "global":
        existing = await pool.fetchrow(
            "SELECT id, canonical_name FROM goals "
            "WHERE t_invalid IS NULL AND status <> 'merged' "
            "AND (scope_type IS NULL OR scope_type = 'global') "
            "AND (normalize_goal_name(canonical_name) = normalize_goal_name($1) "
            "     OR EXISTS (SELECT 1 FROM unnest(aliases) a WHERE normalize_goal_name(a) = normalize_goal_name($1)))",
            canonical_name,
        )
    else:
        existing = await pool.fetchrow(
            "SELECT id, canonical_name FROM goals "
            "WHERE t_invalid IS NULL AND status <> 'merged' "
            "AND scope_type = $2 AND scope_entity_id = $3 "
            "AND (normalize_goal_name(canonical_name) = normalize_goal_name($1) "
            "     OR EXISTS (SELECT 1 FROM unnest(aliases) a WHERE normalize_goal_name(a) = normalize_goal_name($1)))",
            canonical_name, resolved_scope_type, resolved_scope_entity_id,
        )
    if existing:
        return {
            "id": str(existing["id"]),
            "canonical_name": existing["canonical_name"],
            "created": False,
        }

    from app.services.shards import HOME_SHARD, multi_shard, pools_for, record_route

    if await multi_shard(pool):
        remote = await _find_remote_exact(pool, normalized, canonical_name, resolved_scope_type, resolved_scope_entity_id)
        if remote:
            return remote

    # Private/org writes (everything a user pushes from a local .kell cache) must never be
    # blocked by a model outage: they are recorded and can be reviewed/merged later.
    if on_unavailable is None and visibility != "public":
        on_unavailable = "create"

    # Model identity mode: FTS + vector candidates over canonical goals are
    # RRF-fused, then the semantic chain decides same / narrower / broader /
    # related / distinct and the decision is persisted. No SimHash or
    # cosine-threshold auto-merge exists. In none mode exact/alias matching
    # still happens above, the embedding below is still stored, and the
    # resolver returns an explicit create outcome without candidate or judge
    # work or a decision row. A model outage with candidates raises unless
    # `on_unavailable="create"`.
    from app.services.identity_resolution import (
        enqueue_goal_abstraction_placement,
        propose_goal_relations,
        resolve_goal_identity,
    )

    embedding_vec: Optional[list[float]] = None
    embedding_meta = None
    if embedder is not None:
        embedding_vec, embedding_meta = await embedder.embed_one_with_metadata(
            goal_embedding_text(canonical_name, description), input_type="document",
        )
    outcome = await resolve_goal_identity(
        pool, name=canonical_name, description=description, scope_type=resolved_scope_type,
        scope_entity_id=resolved_scope_entity_id, embedding=embedding_vec,
        embedding_model=embedding_meta.model_id if embedding_meta is not None else None,
        judge=judge, judge_mode=judge_mode, on_unavailable=on_unavailable,
        job_id=job_id, idempotency_key=idempotency_key,
    )
    if outcome.action == "reuse":
        from app.services.shards import home_pool as _home_pool
        owner_pool = await _home_pool(pool, "goal", outcome.resolved_id)
        matched = await owner_pool.fetchrow(
            "UPDATE goals SET aliases = CASE WHEN $2 = ANY(aliases) "
            "OR normalize_goal_name(canonical_name) = normalize_goal_name($2) "
            "THEN aliases ELSE array_append(aliases, $2) END WHERE id = $1::uuid "
            "RETURNING id, canonical_name, home_shard_id", outcome.resolved_id, canonical_name)
        if matched is not None:
            return {"id": str(matched["id"]), "canonical_name": matched["canonical_name"], "created": False,
                    "home_shard_id": matched.get("home_shard_id", "K000"), "decision": outcome.decision}

    # ingestion.md Sec 20's quality gate runs ONLY here -- right before a
    # genuinely NEW row would be created -- never earlier. Exact/alias and
    # model-judged semantic matches above still resolve an EXISTING row by
    # this exact text regardless of its own quality, bad-or-good: this gate
    # stops NEW corpus pollution, it does not retroactively re-judge
    # legacy rows (CLAUDE.md hard rule 1: "no backfills... legacy rows
    # stay quarantined") or break a caller's dedup hit against one.
    quality_issue = describe_goal_quality_issue(canonical_name)
    if quality_issue is not None:
        raise GoalQualityRejected(
            f"canonical_name {canonical_name!r} rejected: {quality_issue}"
        )

    goal_id = uuid7()
    from app.services.shards import cached_shards, choose_shard, goal_placement_shards

    home_shard = choose_shard(str(goal_id), goal_placement_shards(
        await cached_shards(pool), visibility=visibility, created_from=created_from))
    wpool = pool
    if home_shard != HOME_SHARD:
        # REMOTE canonical write. The control database arbitrates exact identity through the
        # global goal_names index BEFORE the row exists anywhere, then routes, then writes.
        scope_key = "global" if resolved_scope_type == "global" else f"{resolved_scope_type}:{resolved_scope_entity_id or ''}"
        claimed = await pool.fetchrow(
            "INSERT INTO goal_names (scope_key, canonical_name, goal_id, home_shard_id) VALUES ($1, $2, $3::uuid, $4) "
            "ON CONFLICT (scope_key, normalize_goal_name(canonical_name)) DO NOTHING RETURNING goal_id",
            scope_key, canonical_name, str(goal_id), home_shard)
        if claimed is None:
            winner = await _find_remote_exact(pool, normalized, canonical_name, resolved_scope_type, resolved_scope_entity_id)
            if winner:
                return winner
            return await find_or_create_goal(
                pool, canonical_name=canonical_name, scope_type=scope_type, scope_entity_id=scope_entity_id,
                provenance=provenance, description=description, objective=objective,
                constraints=constraints, metadata=metadata, rationale=rationale, expected_outcome=expected_outcome,
                verification_requirement=verification_requirement, status=status,
                owner_id=owner_id, created_from=created_from, created_by=created_by,
                aliases=aliases, embedder=embedder, judge=judge, judge_mode=judge_mode,
                on_unavailable=on_unavailable, job_id=job_id, idempotency_key=idempotency_key,
                visibility=visibility)
        await record_route(pool, "goal", str(goal_id), home_shard)
        wpool = await pools_for(pool).get(home_shard)
    try:
        row = await wpool.fetchrow(
            """
            INSERT INTO goals (
                id, canonical_name, description, objective, constraints,
                metadata, expected_outcome,
                verification_requirement, status, provenance, created_from, owner_id,
                visibility, aliases, created_by, scope_type, scope_entity_id,
                embedding, embedding_model_id, embedding_provider, embedding_text_hash,
                home_shard_id
            ) VALUES (
                $1, $2, $3, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8::jsonb, $9, $10, $11, $12,
                $13::visibility_level, $14, $15, $16, $17,
                $18::vector, $19, $20, $21, $22
            )
            RETURNING id, canonical_name, home_shard_id
            """,
            str(goal_id), canonical_name, description, objective,
            # These four columns are cast with ::jsonb, and asyncpg will not encode a Python list or dict for such a
            # cast: it wants JSON text. Passing the objects straight through made EVERY goal insert fail
            # ("invalid input for query argument $5: [] (expected str, got list)"), which took the whole Submit a Way
            # path down (found 2026-11-18). json.dumps is the encoding the cast is asking for.
            json.dumps(constraints if constraints is not None else []),
            json.dumps(goal_metadata),
            json.dumps(expected_outcome if expected_outcome is not None else {}),
            json.dumps(verification_requirement if verification_requirement is not None else {}),
            status, provenance, created_from, owner_id, visibility,
            aliases or [], created_by, resolved_scope_type, resolved_scope_entity_id,
            to_pgvector(embedding_vec) if embedding_vec is not None else None,
            embedding_meta.model_id if embedding_meta is not None else None,
            embedding_meta.provider if embedding_meta is not None else None,
            embedding_meta.text_sha256 if embedding_meta is not None else None,
            home_shard,
        )
        if home_shard != HOME_SHARD:
            await _finish_remote_goal(pool, str(goal_id))
    except asyncpg.UniqueViolationError:
        # Lost a race against a concurrent insert of the identical
        # name key + scope -- migration 131's unique index on normalize_goal_name(canonical_name)
        # caught it. Re-select the winner: semantically a successful dedup.
        return await find_or_create_goal(
            pool, canonical_name=canonical_name, scope_type=scope_type,
            scope_entity_id=scope_entity_id, provenance=provenance,
            description=description, objective=objective, constraints=constraints,
            metadata=metadata, rationale=rationale, expected_outcome=expected_outcome,
            verification_requirement=verification_requirement, status=status,
            owner_id=owner_id, created_from=created_from, created_by=created_by,
            aliases=aliases, embedder=embedder, judge=judge, judge_mode=judge_mode,
            on_unavailable=on_unavailable, job_id=job_id, idempotency_key=idempotency_key,
            visibility=visibility,
        )
    except Exception:
        if home_shard != HOME_SHARD:  # the remote write failed: release the global name claim and route
            await pool.execute("DELETE FROM goal_names WHERE goal_id = $1::uuid", str(goal_id))
            await pool.execute("DELETE FROM object_routes WHERE object_type = 'goal' AND object_id = $1::uuid", str(goal_id))
        raise
    if outcome.relations:
        try:
            await propose_goal_relations(pool, str(row["id"]), outcome.relations, decision_id=outcome.decision_id)
        except Exception:
            log.warning("goal %s optional relation proposals failed", row["id"], exc_info=True)
    # Placement only for Goals a person created. Every other Goal (extraction, step sub-goals, procedure capture)
    # is placed when it first gets a live Procedure: its projection's has_procedures flips, and the worker's
    # placement-repair sweep enqueues it (migration 130). An empty Goal in the hierarchy is noise and judge spend.
    if created_from != "user_created":
        return {"id": str(row["id"]), "canonical_name": row["canonical_name"], "created": True,
                "home_shard_id": row.get("home_shard_id", home_shard), "decision": outcome.decision}
    try:
        await enqueue_goal_abstraction_placement(
            pool,
            str(row["id"]),
            identity_decision_id=outcome.decision_id,
            judge_mode=judge_mode,
            scope_type=resolved_scope_type,
            scope_entity_id=resolved_scope_entity_id,
            owner_id=owner_id,
            visibility=visibility,
            goal_version=int(row.get("version", 1)),
        )
    except Exception:
        log.warning("goal %s abstraction placement enqueue failed", row["id"], exc_info=True)
    return {"id": str(row["id"]), "canonical_name": row["canonical_name"], "created": True,
            "home_shard_id": row.get("home_shard_id", home_shard), "decision": outcome.decision}


async def find_or_create_goal_cached(
    pool: asyncpg.Pool,
    *,
    canonical_name: str,
    scope_type: str,
    scope_entity_id: Optional[str] = None,
    goal_cache: Optional[dict[tuple, dict[str, Any]]],
    judge_mode: str = "model",
    **kwargs: Any,
) -> dict[str, Any]:
    """Thin wrapper over `find_or_create_goal`: skip the DB round trip
    AND the embedding/semantic-judge call entirely when this exact
    (scope, normalized name, judge mode) was already resolved earlier in
    the SAME caller-owned `goal_cache` dict.

    WHY A WRAPPER, NOT CACHE LOGIC INSIDE `find_or_create_goal` ITSELF:
    that function has five distinct return points (exact match, remote
    exact match, judge-reuse, fresh insert, unique-violation-race retry)
    -- threading a cache write into every one of them is exactly the
    kind of edit that silently misses a path. Wrapping the whole call
    means every return value, from every tier, gets cached uniformly,
    with zero risk of divergence from the real function's own logic.

    `goal_cache=None` (the default at every existing call site unless a
    caller explicitly opts in) makes this byte-for-byte identical to
    calling `find_or_create_goal` directly -- no behavior change for any
    caller that doesn't pass a cache. A caller that DOES pass one owns
    its lifetime (typically one dict per document/job, so a repeated
    goal string within that document -- e.g. the same step goal restated
    across several extracted procedures -- resolves once, not N times);
    sharing one cache across multiple DB transactions/jobs is a caller
    decision this wrapper does not make for you.

    NOT a semantic/fuzzy cache: the key is `normalize_goal_name()` plus the
    effective judge mode, same as `find_or_create_goal`'s own first DB check.
    A near-duplicate-but-not-identical goal string still goes through the real
    function's semantic identity path. This cache only removes repeated work
    for the same scope, text, and mode, and never lets a `none` result satisfy
    a later `model` lookup.
    """
    from app.services.identity_resolution import validate_identity_job_id, validate_judge_mode

    judge_mode = validate_judge_mode(judge_mode)
    validate_identity_job_id(kwargs.get("job_id"))
    key = (scope_type, scope_entity_id, normalize_goal_name(canonical_name), judge_mode)
    if goal_cache is not None and key in goal_cache:
        cached = goal_cache[key]
        if isinstance(cached, GoalQualityRejected):
            raise cached
        return cached
    if isinstance(goal_cache, GoalResolutionCache):
        async with goal_cache.lock_for(key):
            if key in goal_cache:
                cached = goal_cache[key]
                if isinstance(cached, GoalQualityRejected):
                    raise cached
                return cached
            async with goal_cache.semaphore:
                try:
                    result = await find_or_create_goal(
                        pool, canonical_name=canonical_name, scope_type=scope_type,
                        scope_entity_id=scope_entity_id, judge_mode=judge_mode, **kwargs,
                    )
                except GoalQualityRejected as exc:
                    goal_cache[key] = exc
                    raise
            goal_cache[key] = result
            return result
    result = await find_or_create_goal(
        pool, canonical_name=canonical_name, scope_type=scope_type,
        scope_entity_id=scope_entity_id, judge_mode=judge_mode, **kwargs,
    )
    if goal_cache is not None:
        goal_cache[key] = result
    return result


#: How many hops a `merged_into_id` chain may be followed before we stop believing it.
_MERGE_HOPS = 8


async def _follow_merge(pool: Any, goal_id: Any) -> Optional[dict[str, Any]]:
    """Resolve a tombstoned goal to its survivor, and stop on a cycle rather than spin.

    `goals.merged_into_id` is how a duplicate is retired without deleting it; every caller that
    attaches to a goal by id must follow that pointer or it attaches to a tombstone.
    """
    seen: set[str] = set()
    current = str(goal_id)
    for _ in range(_MERGE_HOPS):
        row = await pool.fetchrow(
            "SELECT id::text AS id, canonical_name, aliases, merged_into_id::text AS merged_into, "
            "       body_md, visibility, status, scope_type "
            "  FROM goals WHERE id = $1::uuid", current)
        if row is None:
            return None
        if not row["merged_into"]:
            return dict(row)
        if current in seen:
            return None
        seen.add(current)
        current = row["merged_into"]
    return None


async def resolve_or_create_goal(
    pool: Any,
    *,
    canonical_name: str,
    owner_id: str,
    aliases: Optional[list[str]] = None,
    goal_md: Optional[str] = None,
    description: Optional[str] = None,
    scope_type: str = "global",
    scope_entity_id: Optional[str] = None,
) -> dict[str, Any]:
    """One line in, one canonical Goal out (docs/blinkit/slice05spec.md 3.5).

    Order is deliberate and each step is a *lookup*, not a guess:

      1. an exact `normalize_goal_name(canonical_name)` match;
      2. a UNIQUE alias match - a term carried by two goals is polysemous, so the candidates are
         returned and nothing is picked (SKOS expansion without a uniqueness guard causes intent
         drift);
      3. otherwise the goal is created and `place_goal` links it under a broader goal with a
         `SPECIALIZES` edge, so the taxonomy grows as Ways are published.

    A tombstone is always followed to its survivor, so publishing against a merged duplicate attaches
    the living goal. -> {"decision", "goal", "candidates"}:
      "exact" | "alias" | "created" | "ambiguous"
    """
    from app.submissions import matching

    name = (canonical_name or "").strip()
    if not name:
        raise ValueError("a goal needs a name")

    normalized = normalize_goal_name(name)
    exact = await pool.fetchrow(
        "SELECT id::text AS id FROM goals WHERE normalize_goal_name(canonical_name) = $1 LIMIT 1", normalized)
    if exact is not None:
        goal = await _follow_merge(pool, exact["id"])
        if goal is not None:
            return {"decision": "exact", "goal": goal, "candidates": []}

    # A unique alias. `normalize_goal_name` on each alias keeps this in lock-step with the dedup key
    # rather than doing a second, looser comparison.
    alias_rows = await pool.fetch(
        """SELECT DISTINCT g.id::text AS id
             FROM goals g, unnest(COALESCE(g.aliases, '{}'::text[])) a
            WHERE normalize_goal_name(a) = $1 AND g.merged_into_id IS NULL""", normalized)
    ids = [row["id"] for row in alias_rows]
    if len(ids) == 1:
        goal = await _follow_merge(pool, ids[0])
        if goal is not None:
            return {"decision": "alias", "goal": goal, "candidates": []}
    if len(ids) > 1:
        rows = await pool.fetch(
            "SELECT id::text AS id, canonical_name FROM goals WHERE id = ANY($1::uuid[])", ids)
        return {"decision": "ambiguous", "goal": None,
                "candidates": [dict(r) for r in rows]}

    created = await create_goal_from_user(
        pool, canonical_name=name, scope_type=scope_type, scope_entity_id=scope_entity_id,
        owner_id=owner_id, description=description, rationale="published from a Way",
        allow_create_anyway=True)
    if created.get("outcome") != "created":
        # The near-match path found something close enough to be the same goal after all.
        goal = created.get("goal") or {}
        if goal.get("id"):
            followed = await _follow_merge(pool, goal["id"])
            return {"decision": "exact", "goal": followed or goal, "candidates": []}
        return {"decision": "ambiguous", "goal": None, "candidates": created.get("candidates") or []}

    goal = created.get("goal") or {}
    goal_id = (goal.get("id") or goal.get("goal_id"))
    if goal_md and goal_id:
        try:
            await pool.execute("UPDATE goals SET body_md = $2 WHERE id = $1::uuid", str(goal_id), goal_md)
            goal["body_md"] = goal_md
        except Exception:  # noqa: BLE001 -- the document is an enrichment, not the goal's identity
            log.warning("goal %s: could not store body_md", goal_id, exc_info=True)
    if aliases:
        try:
            await pool.execute(
                "UPDATE goals SET aliases = (SELECT array_agg(DISTINCT x) FROM unnest("
                "COALESCE(aliases, '{}'::text[]) || $2::text[]) x) WHERE id = $1::uuid",
                str(goal_id), [a for a in aliases if (a or "").strip()])
        except Exception:  # noqa: BLE001
            log.warning("goal %s: could not add aliases", goal_id, exc_info=True)
    if goal_id:
        # Best-effort taxonomy growth: the goal is usable whether or not placement finds a parent.
        await matching.place_goal(pool, str(goal_id))
        try:
            # A new canonical Goal must be searchable immediately (S05/S09 discovery).
            from app.services import search_projection

            await search_projection.enqueue(pool, "goal", str(goal_id))
        except Exception:  # noqa: BLE001 -- the queue must not fail the resolve
            log.warning("goal %s: could not enqueue its projection", goal_id, exc_info=True)
    return {"decision": "created", "goal": goal, "candidates": []}


async def get_goal(
    pool: asyncpg.Pool,
    goal_id: str,
    *,
    scope: Optional[AccessScope] = None,
) -> Optional[dict[str, Any]]:
    """One Goal plus its live Procedures (ingestion.md Sec 18). Summaries only
    (id/name/status) -- never the full procedure row, keeping this a
    lightweight Goal-centric view, not a second copy of `get_procedure`.

    Scope-checked the same way every other single-row-by-id reader in
    this codebase is (CLAUDE.md: retrieval is not authorization) --
    returns None for a row that exists but is not visible to `scope`,
    identical to a genuinely missing id (no enumeration signal).
    """
    scope = scope or AccessScope.unrestricted()
    scope_sql, scope_params = _goal_visibility_predicate(scope, param_index=2)
    from app.services.shards import home_pool

    owner = await home_pool(pool, "goal", goal_id)
    row = await owner.fetchrow(
        f"SELECT * FROM goals WHERE id = $1 AND t_invalid IS NULL AND {scope_sql}",
        goal_id, *scope_params,
    )
    if not row:
        return None
    goal = dict(row)
    goal.pop("embedding", None)
    goal.pop("ranking_raw", None)
    goal["id"] = str(goal["id"])
    metadata = goal.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except (TypeError, ValueError):
            metadata = None
    if isinstance(metadata, dict) and "rationale" in metadata:
        goal.setdefault("rationale", metadata["rationale"])
    from app.services.goal_ranking import public_goal_ranking, score_goal_candidate

    # community demand (open Credit commitments) feeds the ranking's demand factor;
    # a signal only -- never resolution or verification
    try:
        from app.economy.commitments import goal_demand, ranking_inputs

        demand = (await goal_demand(pool, [goal["id"]], access_scope=scope)).get(goal["id"])
        if demand:
            goal["demand"] = demand
            goal.update(ranking_inputs(demand))
    except Exception:  # noqa: BLE001 -- demand is optional; the Goal still answers
        log.warning("goal %s demand unavailable", goal["id"], exc_info=True)
    goal["ranking"] = public_goal_ranking(score_goal_candidate(goal))
    # str-cast every id -- asyncpg returns a real uuid.UUID object, which
    # does not compare equal to the str ids find_or_create_goal returns
    # (a real inconsistency this module's own live verification caught:
    # `search_goals` result ids failing a plain `==` against
    # `find_or_create_goal`'s). Kept consistent everywhere in this module.
    from app.services.routed_reads import fetch_goal_procedures

    procedure_rows = sorted(
        await fetch_goal_procedures(
            pool, [goal_id], columns="id, procedure_id, name, verification_state, availability, t_created",
            scope=scope,
        ),
        key=lambda r: (r.get("t_created") is not None, r.get("t_created") or 0), reverse=True,
    )[:50]
    goal["procedures"] = [
        {**{k: v for k, v in dict(r).items() if k != "t_created"},
         "id": str(r["id"]), "procedure_id": str(r["procedure_id"])}
        for r in procedure_rows
    ]
    return goal


async def search_goals(
    pool: asyncpg.Pool,
    *,
    query_text: Optional[str] = None,
    query_embedding: Optional[list[float]] = None,
    scope: Optional[AccessScope] = None,
    tenant_scope: Optional[TenantScope] = None,
    status: Optional[str] = None,
    resolved: str = "all",
    limit: int = 10,
    offset: int = 0,
    require_procedures: bool = False,
) -> list[dict[str, Any]]:
    """Lexical + optional semantic search over Goals, RRF-fused. `require_procedures=True` for agent-facing callers:
    only Goals with a live Procedure (migration 130)."""
    if not query_text and not query_embedding:
        raise ValueError("search_goals requires query_text and/or query_embedding")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    from app.services import retrieval_service as rs

    model = None
    if query_embedding:
        from app.services.search_group import goal_embedding_model

        model = await goal_embedding_model(pool)
    page_size = max(1, int(limit))
    rows, _has_more = await rs.search_goal_candidates_page(
        pool, query_text=query_text, query_embedding=query_embedding, embedding_model=model,
        scope=scope or AccessScope.unrestricted(), status=status, resolved=resolved,
        limit=page_size, offset=offset, require_procedures=require_procedures,
    )
    return rows


async def search_goals_page(
    pool: asyncpg.Pool,
    *,
    query_text: Optional[str] = None,
    query_embedding: Optional[list[float]] = None,
    scope: Optional[AccessScope] = None,
    tenant_scope: Optional[TenantScope] = None,
    status: Optional[str] = None,
    resolved: str = "all",
    limit: int = 10,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    """Return one resolved/search page and whether more results exist."""
    if not query_text and not query_embedding:
        raise ValueError("search_goals requires query_text and/or query_embedding")
    from app.services import retrieval_service as rs

    model = None
    if query_embedding:
        from app.services.search_group import goal_embedding_model

        model = await goal_embedding_model(pool)
    return await rs.search_goal_candidates_page(
        pool, query_text=query_text, query_embedding=query_embedding, embedding_model=model,
        scope=scope or AccessScope.unrestricted(), status=status, resolved=resolved,
        limit=limit, offset=offset,
    )


_SERVER_OWNED_GOAL_METADATA = frozenset({
    "owner_id", "provenance", "created_by", "created_from", "visibility", "scope_type",
    "scope_entity_id", "status", "resolved_at", "abstraction_level", "abstracts", "specializes",
    "parents", "children", "verification", "verification_state", "verified", "benchmarks",
})

_NEAR_WORD = re.compile(r"[a-z0-9]+")
# The near-match search is advisory (find_or_create_goal's exact/alias tier is the authority).
# A shard outage must not turn "add a Goal" into a request that waits on every shard timeout.
NEAR_MATCH_TIMEOUT_S = float(os.environ.get("GOAL_NEAR_MATCH_TIMEOUT_S", "3"))
_NEAR_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "what", "how", "are", "can",
    "use", "you", "your", "all", "one", "out", "get", "up", "or", "of", "to", "in", "on", "is",
    "it", "be", "do", "by", "as", "at", "we", "our", "their", "they", "them", "has", "have",
})


def _near_tokens(text: str) -> set[str]:
    return {w for w in _NEAR_WORD.findall(str(text or "").lower())
            if len(w) > 2 and w not in _NEAR_STOP}


def looks_like_the_same_goal(a: str, b: str, *, threshold: float = 0.3) -> bool:
    """Is `b` a plausible duplicate of `a`, by content-word overlap (Jaccard >= threshold)?

    This gates only the advisory `near_matches` answer. The authoritative dedup is
    find_or_create_goal's exact/alias/near-identical-embedding tiers, so a false negative here
    cannot create a duplicate -- it only means the caller is not warned. The point is to stop
    the warning firing on one generic word: "Temporary catalog check" and "Check CI pipelines"
    share "check" and nothing else (Jaccard 0.11), while "Check security" and "Check security
    policies" share most of their words (0.67).
    """
    ta, tb = _near_tokens(a), _near_tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= threshold


async def create_goal_from_user(
    pool: asyncpg.Pool,
    *,
    canonical_name: str,
    scope_type: str,
    scope_entity_id: Optional[str] = None,
    owner_id: str,
    description: Optional[str] = None,
    rationale: Optional[str] = None,
    objective: Optional[str] = None,
    constraints: Optional[list] = None,
    expected_outcome: Optional[dict] = None,
    verification_requirement: Optional[dict] = None,
    metadata: Optional[dict] = None,
    embedder: Optional[Any] = None,
    client: Optional[Any] = None,
    adjudication_model: str = "gemma-4-31B-it",
    allow_create_anyway: bool = False,
    near_match_limit: int = 5,
) -> dict[str, Any]:
    """ingestion.md Sec 19's user-facing flow: search near matches first,
    let the caller explicitly override ("create anyway") when nothing
    close enough already exists. Returns one of:

      {"outcome": "matched", "goal": {...}}
        -- find_or_create_goal's own tiers 1-4 found/created the SAME
        goal object it always would (exact name, alias, or -- if
        `embedder` given -- a near-identical embedding). Never surfaced
        as a "near match" to review; it IS the goal.

      {"outcome": "near_matches", "candidates": [...]}
        -- `allow_create_anyway` is False and a lexical/semantic search
        found plausible-but-not-identical existing goals (ingestion.md
        Sec 19: "inspect close matches" before creating). No row written.
        The caller re-calls with `allow_create_anyway=True` to proceed.

      {"outcome": "created", "goal": {...}}
        -- either no near matches existed, or the caller explicitly
        confirmed via `allow_create_anyway`.

    New user-created goals start `status='candidate'` (find_or_create_goal's
    own default) -- ingestion.md Sec 19's "candidate lifecycle", never
    born active/reviewed.
    """
    rationale = (rationale or "").strip()
    if not rationale:
        raise ValueError("rationale is required: say why this Goal is worth accomplishing")
    if not expected_outcome and objective and objective.strip():
        expected_outcome = {"summary": objective.strip()}
    if not expected_outcome:
        raise ValueError("expected_outcome (or objective) is required: say what counts as accomplished")
    # Identity, lifecycle, placement and resolution are server-owned; a
    # caller can't smuggle them in through free-form metadata.
    metadata = {k: v for k, v in (metadata or {}).items() if k not in _SERVER_OWNED_GOAL_METADATA}
    if not allow_create_anyway:
        query_embedding = None
        if embedder is not None:
            query_embedding, _meta = await embedder.embed_one_with_metadata(
                goal_embedding_text(canonical_name, description), input_type="query",
            )
        scope = (
            AccessScope.for_user(owner_id) if scope_type != "global" else AccessScope.unrestricted()
        )
        # The near-match list is ADVISORY. The authoritative dedup is find_or_create_goal's own
        # exact/alias tier (and the global goal_names index), so a slow search must never block
        # the write: with corpus shards unreachable, the search fans out and waits on each
        # shard's timeout, turning an add into a 30 s request. Bound it and carry on with no
        # candidates when it does not answer in time.
        try:
            candidates = await asyncio.wait_for(
                search_goals(
                    pool, query_text=canonical_name, query_embedding=query_embedding,
                    scope=scope, limit=near_match_limit,
                ),
                timeout=NEAR_MATCH_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            candidates = []
        # find_or_create_goal's own exact-name/alias tier would already
        # have matched an identical row -- only surface candidates that
        # are NOT that exact match, so a caller isn't shown "here's a
        # near match" for the goal it's about to get anyway.
        normalized = normalize_goal_name(canonical_name)
        distinct_candidates = [
            c for c in candidates
            if normalize_goal_name(c["canonical_name"]) != normalized
            and looks_like_the_same_goal(canonical_name, c["canonical_name"])
        ]
        if distinct_candidates:
            return {"outcome": "near_matches", "candidates": distinct_candidates}

    result = await find_or_create_goal(
        pool, canonical_name=canonical_name, scope_type=scope_type,
        scope_entity_id=scope_entity_id, provenance="system_pending_review",
        description=description, objective=objective, constraints=constraints,
        metadata=metadata, rationale=rationale,
        expected_outcome=expected_outcome,
        verification_requirement=verification_requirement,
        owner_id=owner_id, visibility="public", created_from="user_created",
        created_by=owner_id, embedder=embedder, client=client, adjudication_model=adjudication_model,
    )
    return {"outcome": "matched" if not result["created"] else "created", "goal": result}
