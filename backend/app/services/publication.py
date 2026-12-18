"""PublicationService (launch compliance Phase 4 / LC-002, data-flow §8-12,24-25).

ONE canonical operation: take a caller's PRIVATE or ORGANIZATION
`procedures` row and create a fresh GLOBAL CANDIDATE, or refuse.

It never:
  - publishes without an authenticated actor who owns the source row;
  - copies private verification counts / evidence into the global row
    (the candidate starts with zero independent evidence);
  - publishes a row that still carries a secret / personal / confidential
    signal after sanitization, or that depends on an un-generalizable
    private dependency;
  - promotes silently after a successful execution.

It always:
  - traverses dependencies and classifies each PUBLIC / PRIVATE /
    ORGANIZATION / MIXED / UNKNOWN;
  - runs the sanitizer (reusing services/publish.py's secret + path
    scrub primitives);
  - records a durable `publication_records` row (the contribution proof);
  - preserves provenance and emits an audit event.

Withdrawal traverses the same lineage and returns one of WITHDRAWN /
WITHDRAWN_FROM_RETRIEVAL / REQUIRES_REMEDIATION /
RETAINED_AS_INDEPENDENTLY_SOURCED without rewriting historical evidence.
"""
from __future__ import annotations

import json
import re

from dataclasses import dataclass, field
from typing import Any, Optional

from app.services.classification import DataClass, PRIVATE_CLASSES, classify_procedure_row
from app.services.publication_deps import traverse_publication_dependencies
from app.services.publish import _scrub_value  # reuse the real secret + path scrub
from app.services.trace_redaction import redact_value
from app.services.verification_queue import record_pending_global_verification

PUBLICATION_SANITIZER_VERSION = "pub_sanitize_v1"
PUBLICATION_PROVENANCE = "prior_library"  # a vetted contribution entering the commons


class PublicationDenied(PermissionError):
    """The publication gate refused. `.reasons` lists every failed check."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class SourceProcedureNotFound(LookupError):
    pass


@dataclass
class DependencyReport:
    total: int = 0
    public: int = 0
    private: int = 0
    organization: int = 0
    unknown: int = 0
    blocking: list[str] = field(default_factory=list)

    @property
    def classification(self) -> str:
        if self.blocking:
            return "MIXED"
        if self.private or self.organization:
            return "MIXED"
        if self.unknown:
            return "UNKNOWN"
        return "PUBLIC"


_SRC_SELECT = "SELECT * FROM procedures WHERE id = $1::uuid"
_DEPS_SELECT = (
    "SELECT d.dependency_ref, d.resolution_status, d.target_procedure_id, "
    "p.visibility AS target_visibility, p.name AS target_name "
    "FROM procedure_dependencies d "
    "LEFT JOIN procedures p ON p.id = d.target_procedure_id "
    "WHERE d.procedure_id = $1::uuid"
)
_PUBREC_INSERT = """
    INSERT INTO publication_records
      (source_object_type, source_object_id, published_object_type,
       published_object_id, actor_subject, actor_user_id, organization_id,
       destination_scope, sanitization_version, sanitization_record,
       provenance_version, dependency_report, classification_report,
       source_license, review_state)
    VALUES ('procedure', $1, 'procedure', $2, $3, $4::uuid, $5::uuid,
            'global_candidate', $6, $7::jsonb, $8, $9::jsonb, $10::jsonb, $11,
            'candidate')
    RETURNING id::text
"""


async def _traverse_dependencies(pool: Any, source_row_id: str) -> DependencyReport:
    rep = DependencyReport()
    for d in await pool.fetch(_DEPS_SELECT, source_row_id):
        rep.total += 1
        if d["target_procedure_id"] and d["target_visibility"] is None:
            # the LEFT JOIN above only sees targets on this database; a public target may live on another shard
            from app.services.shards import home_pool
            tp = await home_pool(pool, "procedure", str(d["target_procedure_id"]), by_row_id=True)
            if tp is not pool:
                trow = await tp.fetchrow("SELECT visibility, name FROM procedures WHERE id = $1::uuid", d["target_procedure_id"])
                if trow is not None:
                    d = {**dict(d), "target_visibility": trow["visibility"], "target_name": trow["name"]}
        vis = (d["target_visibility"] or "").lower()
        if d["resolution_status"] not in ("resolved", "resolved_verified", None) and not d["target_procedure_id"]:
            rep.unknown += 1
            rep.blocking.append(
                f"dependency {d['dependency_ref']!r} is unresolved and cannot be classified"
            )
        elif vis == "private":
            rep.private += 1
            rep.blocking.append(
                f"dependency {d['dependency_ref']!r} ({d['target_name']}) is PRIVATE and "
                "cannot be generalized automatically"
            )
        elif vis in ("org", "organization"):
            rep.organization += 1
            rep.blocking.append(
                f"dependency {d['dependency_ref']!r} is ORGANIZATION-scoped"
            )
        elif vis == "public":
            rep.public += 1
        else:
            rep.unknown += 1
    return rep


def _residual_secret_signals(scrubbed: dict) -> list[str]:
    """After sanitization, does anything still look like a secret / private
    path / personal identifier? redact_value would have replaced a real
    match, so a surviving marker means the scrub already neutralized it;
    we look for patterns the scrub does NOT cover as a backstop."""
    import json
    import re

    blob = json.dumps(scrubbed, default=str)
    signals: list[str] = []
    if re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", blob):
        signals.append("an email address remains after sanitization")
    if re.search(r"(?i)\b(api[_-]?key|secret|password|token)\b\s*[:=]\s*\S+", blob):
        signals.append("a credential-shaped key/value remains after sanitization")
    if re.search(r"[A-Za-z]:\\\\Users\\\\|/home/[a-z]|/Users/[A-Za-z]", blob):
        signals.append("a private home-directory path remains after sanitization")
    return signals


async def publish_procedure(
    pool: Any,
    *,
    source_row_id: str,
    actor_subject: str,
    actor_user_id: Optional[str] = None,
    organization_id: Optional[str] = None,
) -> dict:
    """The canonical publish. Returns
    {"publication_id", "global_procedure_id", "global_row_id",
     "dependency_report", "classification", "sanitization"}.
    Raises SourceProcedureNotFound / PublicationDenied."""
    from app.services.audit import record_audit_event
    from app.services.procedures import capture_procedure

    src = await pool.fetchrow(_SRC_SELECT, source_row_id)
    if src is None:
        raise SourceProcedureNotFound(source_row_id)
    src = dict(src)

    reasons: list[str] = []

    # 1. authority: the actor must own the source row.
    if (src.get("owner_id") or "") != actor_subject:
        reasons.append("actor does not own the source procedure")

    # 2. scope: only PRIVATE / ORG rows are publishable (a public row is
    #    already global).
    if (src.get("visibility") or "").lower() not in ("private", "org", "organization"):
        reasons.append(
            f"source visibility {src.get('visibility')!r} is not publishable "
            "(only PRIVATE or ORGANIZATION)"
        )

    # 3. classification: an execution-secret / personal / confidential /
    #    security-classified source is rejected outright.
    src_class = classify_procedure_row(src)
    if src_class in (
        DataClass.EXECUTION_SECRET, DataClass.PERSONAL_DATA,
        DataClass.CONFIDENTIAL_DATA, DataClass.SECURITY_DATA,
    ):
        reasons.append(f"source is classified {src_class.value}; not publishable")

    # 4. dependency traversal.
    #
    # B11/G24: the procedure -> procedure walk (`_traverse_dependencies`,
    # unchanged) is only the first edge. `traverse_publication_dependencies`
    # walks the WHOLE lineage spec A14/§34 names -- claims, observations,
    # sources, artifacts, evidence -- and returns a per-kind blocking
    # verdict. We keep BOTH: `dep_report` still owns the compat
    # classification string that withdrawal + the audit trail read, and
    # the full traversal owns the extended blocking set and the durable
    # dependency_report JSONB.
    dep_report = await _traverse_dependencies(pool, source_row_id)
    reasons.extend(dep_report.blocking)

    full_deps = await traverse_publication_dependencies(
        pool,
        procedure_row_id=source_row_id,
        procedure_id=str(src.get("procedure_id") or source_row_id),
        procedure_version=int(src.get("version") or 1),
    )
    # procedure -> procedure blockers are already covered by `dep_report`;
    # add every OTHER kind's blockers, each naming its object.
    for b in full_deps["blocking"]:
        if b.get("kind") == "procedure":
            continue
        reasons.append(f"{b['kind']} {b['id']}: {b['reason']}")
    # carry the compat classification string onto the full result so a
    # stored dependency_report answers `.classification` exactly as before.
    full_deps["classification"] = dep_report.classification

    # 5. provenance / license presence.
    dp = src.get("domain_payload") or {}
    source_license = None
    if isinstance(dp, dict):
        source_license = dp.get("source_license") or (dp.get("frontmatter") or {}).get("license")
    if not src.get("provenance"):
        reasons.append("source has no provenance (data-flow INV-05)")

    # 6. sanitize (reuse the real primitives).
    scrubbed = {
        "name": _scrub_value(src.get("name")),
        "goal": _scrub_value(src.get("goal")),
        "steps": _scrub_value(src.get("steps") or []),
        "preconditions": _scrub_value(src.get("preconditions") or []),
        "invariants": _scrub_value(src.get("invariants") or []),
        "failure_conditions": _scrub_value(src.get("failure_conditions") or []),
        "exclusions": _scrub_value(src.get("exclusions") or []),
    }
    residual = _residual_secret_signals(scrubbed)
    reasons.extend(residual)
    sanitization_record = {
        "version": PUBLICATION_SANITIZER_VERSION,
        "fields_scrubbed": sorted(scrubbed.keys()),
        "residual_signals": residual,
    }

    if reasons:
        await record_audit_event(
            pool, actor_subject=actor_subject, action="publication_rejected",
            object_type="procedure", object_id=source_row_id,
            actor_user_id=actor_user_id, tenant_id=organization_id,
            details={"reasons": reasons, "dependency": dep_report.classification},
        )
        raise PublicationDenied(reasons)

    # 7. fresh Global Candidate. NO evidence, NO verification stats, NO
    #    private embedding are forwarded -- a fresh public row gets the
    #    DB's zero-evidence default and a fresh public re-embed later.
    result = await capture_procedure(
        pool,
        name=scrubbed["name"],
        goal=scrubbed["goal"],
        steps=scrubbed["steps"],
        preconditions=scrubbed["preconditions"],
        invariants=scrubbed["invariants"],
        failure_conditions=scrubbed["failure_conditions"],
        exclusions=scrubbed["exclusions"],
        provenance=PUBLICATION_PROVENANCE,
        domain_payload={
            "published_from_procedure_row_id": source_row_id,
            "published_by": actor_subject,
            "source_domain": src.get("domain"),
            "source_license": source_license,
            "dependency_classification": dep_report.classification,
        },
        created_by="publication_service",
        owner_id=actor_subject,
        visibility="public",
        scope_type="global",
        scope_entity_id=None,
        procedure_dedup=True,
        source_key=f"publication:{source_row_id}",
    )

    # Independent-verification determination (B11/G24, spec A14). A
    # successful publish NEVER inherits the private lineage's verification:
    # the global candidate starts at `candidate` with zero independent
    # evidence. `verification_inherited` is therefore always False here.
    # `global_verification_required` stays True unless the procedure
    # already carries an independently-corroborated set of PUBLIC
    # execution/reproduction evidence of its own (the traversal computes
    # this over `evidence` rows it reached).
    verification_note = dict(full_deps.get("verification") or {})
    verification_note["verification_inherited"] = False

    dependency_report_blob = {
        # legacy DependencyReport counters (compat: several readers key off
        # these and off `classification`)
        "total": dep_report.total, "public": dep_report.public,
        "private": dep_report.private, "organization": dep_report.organization,
        "unknown": dep_report.unknown,
        "classification": dep_report.classification,
        # B11/G24: the FULL graph traversal -- every kind, its counts, and
        # every blocking entry (empty on a clean publish).
        "full_traversal": full_deps,
    }

    pub_id = await pool.fetchval(
        _PUBREC_INSERT,
        source_row_id, result["id"], actor_subject, actor_user_id, organization_id,
        PUBLICATION_SANITIZER_VERSION,
        _json(sanitization_record),
        "v0_gate@1",
        _json(dependency_report_blob),
        _json({
            "source_class": src_class.value,
            "verification_inherited": False,
            "global_verification_required": verification_note.get(
                "global_verification_required", True
            ),
            "independent_public_verification": verification_note.get(
                "independent_public_verification", False
            ),
        }),
        source_license,
    )

    # G24 residual: this determination was already computed correctly
    # above (verification_note); the only thing that was missing is a
    # durable, queryable record of it. Never executes re-verification --
    # see verification_queue.py's own docstring.
    if verification_note.get("global_verification_required", True):
        await record_pending_global_verification(
            pool, procedure_id=result["procedure_id"], procedure_row_id=result["id"],
            publication_id=pub_id,
            reason="published without >=2 independent public verification groups",
            created_by=actor_subject,
        )

    await record_audit_event(
        pool, actor_subject=actor_subject, action="publication_approved",
        object_type="procedure", object_id=source_row_id,
        actor_user_id=actor_user_id, tenant_id=organization_id,
        details={
            "publication_id": pub_id, "global_row_id": result["id"],
            "dependency_classification": dep_report.classification,
            "source_license": source_license,
        },
    )
    await record_audit_event(
        pool, actor_subject=actor_subject, action="global_candidate_created",
        object_type="procedure", object_id=result["id"],
        actor_user_id=actor_user_id,
        details={"publication_id": pub_id, "from": source_row_id},
    )

    return {
        "publication_id": pub_id,
        "global_procedure_id": result["procedure_id"],
        "global_row_id": result["id"],
        "dependency_report": {
            "total": dep_report.total, "classification": dep_report.classification,
            "counts": full_deps.get("counts", {}),
            "blocking": full_deps.get("blocking", []),
            "notes": full_deps.get("notes", []),
        },
        "classification": src_class.value,
        "sanitization": sanitization_record,
        "verification": "candidate",
        "verification_inherited": False,
        "global_verification_required": verification_note.get(
            "global_verification_required", True
        ),
        "scope": "GLOBAL CANDIDATE",
    }


# ---------------------------------------------------------------------------------------------
# S05: publishing a DOCUMENT (docs/blinkit/slice05spec.md 3.4)
#
# The commons gate above moves a private procedures row into the global catalogue. This is the other
# half: a submission's `.procedure.md` becomes the priced bytes a buyer runs, with a hash, an
# immutable version, its Goal, and a refusal that names the offending line.
# ---------------------------------------------------------------------------------------------

#: The executors the kernel parser accepts in `[label][executor][url]` (htn-core/src/parser.rs).
DOC_EXECUTORS = ("http", "wasm", "model", "python", "mcp", "stdio", "a2a", "langserve", "webmcp",
                 "human", "db", "procedure", "goal")

#: A URN written as `scheme://`, `scheme+`, or behind the old `htn:` prefix is the older spelling; the
#: canonical form has one colon and no `htn:`. `human` is the important one: the kernel parks a room on
#: `human:<name>`, and `htn:human` / `htn://human` / `human://` must all normalize to it before the
#: document is parsed or stored. `mcp+`/`a2a+`/`langserve+` are the transport spellings of the same idea.
_LEGACY_URN = re.compile(
    r"\b(?:"
    r"htn:(?://)?(?P<bare>human|goal|tool|bb|procedure|webmcp|db|mcp|a2a|langserve)\b"
    r"|(?P<legacy>human|goal|tool|bb|procedure|webmcp|db|mcp|a2a|langserve)(?::?//|\+|:)"
    r")(?P<sep>:?/{0,2})"
)


class DocumentRefused(PublicationDenied):
    """A document that cannot be published, naming the line that stops it."""

    def __init__(self, line: int, message: str, *, code: str = "DOCUMENT_INVALID") -> None:
        super().__init__([f"line {line}: {message}"])
        self.line = line
        self.message = message
        self.code = code

    def as_json(self) -> dict:
        return {"code": self.code, "message": self.message, "line": self.line}


class GoalAmbiguous(PublicationDenied):
    """The Goal name matched more than one goal; the publisher must pick one."""

    def __init__(self, candidates: list[dict]) -> None:
        super().__init__(["the Goal is ambiguous"])
        self.candidates = candidates

    def as_json(self) -> dict:
        return {"code": "GOAL_AMBIGUOUS", "message": "this Goal name matches more than one goal",
                "candidates": self.candidates}


def normalize_simple_markdown(text: str) -> str:
    """Simple Markdown -> the canonical document the kernel parses (S05 3.4/3.5).

    Shorthand a non-technical author writes is accepted and expanded, once, here:

      * `Needs: a, b`            -> a `## Inputs` section with one `- a` line per name
      * a one-line `# Goal`      -> kept as a heading (it is already canonical)
      * `- check: ...`           -> a `- assert: ...` attribute on the step above it
      * `- group: ...`           -> `- context_group: ...`
      * `human://x`, `goal://x`  -> `human:x`, `goal:x` (one colon; `scheme://` is the old spelling)
      * `htn://human/x`, `htn:human` -> `human:x` (never the `htn:` prefix; the kernel's scheme is the
        bare word)
      * `procedure://`, `webmcp://`, `db://`, `a2a://`, `mcp+`, `a2a+`, `langserve+` -> the same scheme
        with one colon (`procedure:`, `webmcp:`, `db:`, `a2a:`, `mcp:`, `langserve:`)

    Never emits the banned word. A document that is already canonical comes back byte-for-byte, so a
    publish round trip is a no-op on its body.
    """
    if not text:
        return ""
    from app.submissions.canonicalizer import canonicalize_procedure_md
    text, _ = canonicalize_procedure_md(text)
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    needs: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if stripped.lower().startswith("inputs:"):
            needs.extend(p.strip() for p in stripped[7:].split(",") if p.strip())
            continue
        if stripped.lower().startswith("input:"):
            needs.extend(p.strip() for p in stripped[6:].split(",") if p.strip())
            continue
        if stripped.lower().startswith("needs:"):
            needs.extend(p.strip() for p in stripped[6:].split(",") if p.strip())
            continue
        line = _LEGACY_URN.sub(lambda m: f"{m.group('bare') or m.group('legacy')}:", raw)
        low = stripped.lower()
        # `### 3. Draft the report` is the Simple-Markdown shorthand for a step whose goal is that
        # heading (S09 3.6). It becomes the canonical `N. [goal][model]` line; a following
        # `- prompt:` / `- locator:` stays attached as that step's attributes.
        heading = re.match(r"^###\s+(\d+)[.)]\s+(.+?)\s*$", stripped)
        if heading:
            if not any(existing.strip() == "## Steps" for existing in out):
                out.extend(["## Steps", ""])
            out.append(f"{heading.group(1)}. [{heading.group(2)}][model]")
            continue
        if low.startswith("- check:"):
            out.append(f"   - assert: {stripped[8:].strip()}")
            continue
        if low.startswith("- group:"):
            out.append(f"   - context_group: {stripped[8:].strip()}")
            continue
        out.append(line)
    if needs:
        # Put the inputs where the parser expects them: before the first `##`.
        heading = next((i for i, l in enumerate(out) if l.startswith("## ")), len(out))
        block = ["## Inputs", ""] + [f"- `{name}`: text" for name in needs] + [""]
        out[heading:heading] = block
    return "\n".join(out).rstrip() + "\n"


def validate_document(body_md: str) -> list[str]:
    """The structural checks a published document must pass, as `(line, message)` pairs.

    Deliberately local and pure: the same rules the kernel parser enforces, checked here so a publish
    can name the line before anything is stored (and so it is unit-testable without a kernel).
    """
    problems: list[tuple[int, str]] = []
    if not body_md.strip():
        return [(1, "the document is empty")]
    if "<meta" in body_md.lower():
        problems.append((1, "a procedure document is Markdown, not a workspace.html"))
    if "hypergoal" in body_md.lower():
        problems.append((1, "`hypergoal` is not a word this product uses"))
    lines = body_md.split("\n")
    if not any(l.startswith("# ") for l in lines):
        problems.append((1, "the document needs a `# Title` line"))
    steps_at = next((i for i, l in enumerate(lines) if l.strip() == "## Steps"), None)
    if steps_at is None:
        problems.append((max(1, len(lines)), "the document needs a `## Steps` section"))
        return problems
    seen = 0
    for offset, line in enumerate(lines[steps_at + 1:], start=steps_at + 2):
        if not line.strip() or line.startswith("## "):
            continue
        if line[0] in " \t":
            continue                                   # an attribute under a step
        m = re.match(r"^(?:\*|\d+[a-z]?\.)\s+\[(?P<label>[^\]]+)\]\[(?P<exec>[^\]]+)\]\[(?P<url>[^\]]+)\]", line)
        if not m:
            if line.strip().startswith("-") or line.strip().startswith("*"):
                continue
            problems.append((offset, "a step must be written `N. [label][executor][url]`"))
            continue
        if m.group("exec").lower() not in DOC_EXECUTORS:
            problems.append((offset, f"unknown executor `{m.group('exec')}`; one of "
                                    f"{', '.join(DOC_EXECUTORS)}"))
        seen += 1
    if seen == 0:
        problems.append((steps_at + 1, "`## Steps` has no steps in it"))

    # Every required `- needs:` input declared on a step must have a matching value in `## Example`.
    required_needs: list[tuple[int, str]] = []
    for offset, line in enumerate(lines[steps_at + 1:], start=steps_at + 2):
        if line.startswith("## "):
            break
        nm = re.match(r"^\s+-\s*needs\s*:\s*(.+)$", line, re.I)
        if not nm:
            continue
        raw_needs = nm.group(1).strip()
        if raw_needs.startswith("{") and "$." in raw_needs:
            continue
        # Split top-level commas outside parentheses.
        parts: list[str] = []
        depth = 0
        buf: list[str] = []
        for ch in raw_needs:
            if ch == "(":
                depth += 1
            elif ch == ")" and depth > 0:
                depth -= 1
            if ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        if buf:
            parts.append("".join(buf).strip())
        for tok in parts:
            if not tok:
                continue
            pm = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", tok)
            label = (pm.group(1) if pm else tok).strip()
            meta = (pm.group(2) if pm else "").lower()
            if label and not re.search(r"\boptional\b", meta):
                required_needs.append((offset, label))

    if required_needs:
        ex_match = re.search(r"(?im)^##\s+Examples?\s*$\n([\s\S]*?)(?=^##\s+|\Z)", body_md)
        provided_keys: set[str] = set()
        if ex_match:
            for ex_line in ex_match.group(1).splitlines():
                kv = re.match(r"^\s*[-*]\s+([^:]{1,100}):\s*(.+?)\s*$", ex_line)
                if kv and kv.group(2).strip():
                    lbl = kv.group(1).strip()
                    provided_keys.add(lbl.lower())
                    provided_keys.add(re.sub(r"[^a-z0-9]+", "_", lbl.lower()).strip("_"))
        missing: list[tuple[int, str]] = []
        for line_no, lbl in required_needs:
            slug = re.sub(r"[^a-z0-9]+", "_", lbl.lower()).strip("_")
            if lbl.lower() not in provided_keys and slug not in provided_keys:
                missing.append((line_no, lbl))
        if missing:
            names = ", ".join(dict.fromkeys(lbl for _, lbl in missing))
            problems.append((
                missing[0][0],
                f"every required `- inputs:` field must have an example under `## Example` (missing: {names})",
            ))

    return problems


def content_sha256(body_md: str) -> str:
    import hashlib

    return hashlib.sha256((body_md or "").encode("utf-8")).hexdigest()


def goal_dependencies(body_md: str) -> list[tuple[str, str]]:
    """`(goal_id, step_coord)` for every `goal:` URN in the document, for `procedure_goal_deps`."""
    out: list[tuple[str, str]] = []
    coord = ""
    for line in (body_md or "").split("\n"):
        m = re.match(r"^(?:\*|(\d+[a-z]?\.))\s+\[", line)
        if m:
            coord = (m.group(1) or "").rstrip(".") or coord
        for urn in re.findall(r"\bgoal:([A-Za-z0-9_\-:.]+)", line):
            out.append((urn, coord or "1"))
    return out


def hard_verifier(body_md: str) -> bool:
    """Whether the document can be checked mechanically (a `.wasm`, a `goal:` step, or an `assert:`).

    A creative Way (a deck, a video) legitimately has none. It is not refused for that: it goes down
    the soft-check path (`ai_approved`), which is a DIFFERENT bar, not a lower one - the PII and
    ownership gates still run.
    """
    low = (body_md or "").lower()
    if ".wasm" in low or "goal:" in low:
        return True
    return bool(re.search(r"^\s*-\s*assert:", low, re.M))


#: A `procedure:` link in a published document. Depth is a property of the DOCUMENT GRAPH, so it is
#: read from the text a creator wrote, not guessed from run history.
_PROCEDURE_LINK = re.compile(r"\bprocedure:([A-Za-z0-9_\-:]+)")


def _linked_procedures(body_md: str) -> list[str]:
    return list(dict.fromkeys(_PROCEDURE_LINK.findall(body_md or "")))


async def static_graph_problems(pool: Any, body_md: str, *, max_depth: Optional[int] = None,
                                row_id: Optional[str] = None) -> list[tuple[int, str]]:
    """Depth and cycle checks over the PUBLISHED document graph (docs/blinkit/slice07spec.md 7).

    A run that fails at depth 6 has already spent money, so the static case is the one that matters:
    before a row is stored, walk the `procedure:` links it declares through the bodies already
    published and refuse a cycle (`CYCLE`) or a chain deeper than `procedure_run_max_recursion_depth`
    (`TOO_DEEP`).

    Unknown links are allowed: a document may name a Way that is published later, and refusing that
    would make authoring impossible. Only links we can resolve are walked.
    """
    from app.config import settings

    limit = int(max_depth if max_depth is not None else
                getattr(settings, "procedure_run_max_recursion_depth", 5) or 5)
    start = _linked_procedures(body_md)
    if not start:
        return []
    seen: dict[str, int] = {}
    frontier = [(name, 1) for name in start]
    while frontier:
        name, depth = frontier.pop()
        if depth > limit:
            return [(1, f"this Way nests deeper than {limit} levels; flatten it or split it into a "
                        f"separate Way a buyer runs deliberately", "TOO_DEEP")]
        if name in seen and seen[name] <= depth:
            continue
        seen[name] = depth
        try:
            row = await pool.fetchrow(
                "SELECT id::text AS id, body_md FROM procedures "
                " WHERE (procedure_id::text = $1 OR id::text = $1) AND body_md IS NOT NULL LIMIT 1", name)
        except Exception:  # noqa: BLE001 -- a database without body_md simply has no graph to walk
            return []
        if row is None:
            continue
        if row_id is not None and str(row["id"]) == str(row_id):
            return [(1, "this Way calls itself through a `procedure:` link; a cycle can never finish",
                     "CYCLE")]
        for child in _linked_procedures(row["body_md"] or ""):
            if child in start and depth + 1 <= limit:
                return [(1, "this Way is part of a `procedure:` cycle; it would recurse forever",
                         "CYCLE")]
            frontier.append((child, depth + 1))
    return []


async def publish_document(
    pool: Any,
    *,
    body_md: str,
    owner_id: str,
    author_source: Optional[dict] = None,
    goal_name: Optional[str] = None,
    creative: bool = False,
    source_row_id: Optional[str] = None,
    price_paise: Optional[int] = None,
    measured_cost_paise: Optional[int] = None,
) -> dict:
    """Publish one document: normalize, validate, hash, version, attach its Goal (S05 3.4/3.5).

    Immutability: the same name publishes `version + 1` with a NEW row; an older version's
    `content_sha256` is never touched. Ambiguity is a refusal with candidates, never a guess.
    """
    from app.services import goals as goals_service
    from app.services import way_pricing

    normalized = normalize_simple_markdown(body_md)
    problems: list[tuple] = [(line, message, "DOCUMENT_INVALID")
                             for line, message in validate_document(normalized)]
    problems += await static_graph_problems(pool, normalized, row_id=source_row_id)
    if problems:
        line, message, code = problems[0]
        raise DocumentRefused(line, message, code=code)
    digest = content_sha256(normalized)

    goal_row = None
    if goal_name:
        resolved = await goals_service.resolve_or_create_goal(
            pool, canonical_name=goal_name, owner_id=owner_id)
        if resolved.get("decision") == "ambiguous":
            raise GoalAmbiguous(resolved.get("candidates") or [])
        goal_row = resolved.get("goal") or {}

    # Cost drift: a revision whose sampled cost no longer fits the price would bleed margin or hit
    # BUDGET_EXCEEDED for the buyer. Refuse and ask for a re-measure instead of shipping it.
    if price_paise and measured_cost_paise:
        allowed = way_pricing.allowed_cost(price_paise / 100.0) * 100
        if measured_cost_paise > allowed:
            raise DocumentRefused(
                1, f"this version's measured cost ({measured_cost_paise / 100:.2f}) exceeds what "
                   f"{price_paise / 100:.2f} can carry ({allowed / 100:.2f}); re-measure the tier before publishing",
                code="COST_DRIFT")

    name = next((l.lstrip("# ").strip() for l in normalized.split("\n") if l.startswith("# ")), "Untitled Way")
    # Immutable versions: a new row with `version + 1`; the older rows keep their hash and body.
    version_expr = "(SELECT COALESCE(MAX(version), 0) + 1 FROM procedures WHERE owner_id = $2 AND name = $1)"
    row = await pool.fetchrow(
        f"""INSERT INTO procedures
              (name, goal, steps, body_md, content_sha256, author_source, version, owner_id,
               visibility, scope_type, approval_status, verification_state, achieves_goal_id)
            VALUES ($1, $4, '[]'::jsonb, $5, $6, $7::jsonb, {version_expr}, $2,
                    'private', 'global', $8, 'candidate', $9::uuid)
            RETURNING id::text AS id, procedure_id::text AS procedure_id, version""",
        name, owner_id, None, goal_name or "", normalized, digest,
        json.dumps(author_source) if author_source else None,
        "ai_approved" if (creative and not hard_verifier(normalized)) else "submitted",
        (goal_row or {}).get("id"))
    for goal_id, coord in goal_dependencies(normalized):
        try:
            await pool.execute(
                """INSERT INTO procedure_goal_deps (procedure_row_id, goal_id, step_coord)
                   VALUES ($1::uuid, $2::uuid, $3) ON CONFLICT DO NOTHING""",
                row["id"], goal_id, coord)
        except Exception:  # noqa: BLE001 -- a `goal:` URN that names no row is a later note, not a failed publish
            log.warning("publish %s: could not index a goal dependency", row["id"], exc_info=True)
    # A published document must be findable NOW, not after the next scheduled drain: enqueue its
    # projection (and its Goal's) so the semantic + FTS indexes catch up out of band.
    try:
        from app.services import search_projection

        await search_projection.enqueue(pool, "procedure", row["id"])
        if (goal_row or {}).get("id"):
            await search_projection.enqueue(pool, "goal", str(goal_row["id"]))
    except Exception:  # noqa: BLE001 -- a projection queue that is unavailable must not fail a publish
        log.warning("publish %s: could not enqueue its projection", row["id"], exc_info=True)

    return {
        "row_id": row["id"], "procedure_id": row["procedure_id"], "version": int(row["version"]),
        "content_sha256": digest, "body_md": normalized,
        "achieves_goal_id": (goal_row or {}).get("id"),
        "verification": "ai_approved" if (creative and not hard_verifier(normalized)) else "submitted",
    }


_PUBREC_SELECT = "SELECT * FROM publication_records WHERE id = $1::uuid"
_INDEP_EVIDENCE = """
    SELECT COALESCE(SUM(independent_success_count), 0)
      FROM procedure_evidence_stats
     WHERE procedure_row_id = $1::uuid
"""


async def withdraw_publication(
    pool: Any, *, publication_id: str, actor_subject: str,
    actor_user_id: Optional[str] = None,
) -> dict:
    """Traverse lineage; decide the withdrawal outcome without rewriting
    historical evidence."""
    from app.services.audit import record_audit_event

    rec = await pool.fetchrow(_PUBREC_SELECT, publication_id)
    if rec is None:
        raise SourceProcedureNotFound(publication_id)
    rec = dict(rec)
    if (rec.get("actor_subject") or "") != actor_subject:
        raise PublicationDenied(["actor did not create this publication"])

    published_row = rec.get("published_object_id")
    independent = 0
    if published_row:
        try:
            independent = int(await pool.fetchval(_INDEP_EVIDENCE, published_row) or 0)
        except Exception:  # noqa: BLE001 - stats view shape varies; treat as no independent evidence
            independent = 0

    dep_class = (rec.get("dependency_report") or {}).get("classification")
    if independent > 0:
        outcome = "RETAINED_AS_INDEPENDENTLY_SOURCED"
    elif dep_class in ("MIXED", "UNKNOWN"):
        outcome = "REQUIRES_REMEDIATION"
    else:
        outcome = "WITHDRAWN_FROM_RETRIEVAL"

    await pool.execute(
        "UPDATE publication_records SET withdrawal_state = $2, t_updated = now() WHERE id = $1::uuid",
        publication_id, outcome,
    )
    # WITHDRAWN_FROM_RETRIEVAL: hide the candidate from retrieval without
    # destroying it (tombstone, not physical delete) -- historical
    # evidence stays queryable. Real bug fix (found while hardening the
    # sibling Local -> Global path): 'withdrawn' is not a real
    # procedure_availability enum value (active|quarantined|disabled,
    # db/18_procedures.sql) -- this UPDATE would have raised
    # InvalidTextRepresentation the first time a real withdrawal with no
    # independent evidence ever ran. 'disabled' is the correct existing
    # value for "permanently excluded from retrieval" (applicability.py's
    # `_CANDIDATE_BASE_WHERE` excludes anything but 'active' identically
    # either way; 'disabled' is the semantically correct one -- distinct
    # from 'quarantined', which means "pending review", not "withdrawn").
    if outcome == "WITHDRAWN_FROM_RETRIEVAL" and published_row:
        from app.services.shards import home_pool
        await (await home_pool(pool, "procedure", str(published_row), by_row_id=True)).execute(
            "UPDATE procedures SET availability = 'disabled' WHERE id = $1::uuid",
            published_row,
        )

    await record_audit_event(
        pool, actor_subject=actor_subject, action="publication_rejected",
        object_type="publication_record", object_id=publication_id,
        actor_user_id=actor_user_id,
        details={"withdrawal_state": outcome, "independent_evidence": independent},
    )
    return {"publication_id": publication_id, "withdrawal_state": outcome}


def _json(obj: Any) -> str:
    import json

    return json.dumps(obj, default=str)
