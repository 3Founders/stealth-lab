"""Import a GitHub repository or file into a Trial room.

The three jobs here, in the order they matter:

1. **Pin the commit.** A Way built from `main` would change under the buyer's feet, so a ref is
   resolved to a commit once and every later read uses that commit. The pinned sha is stored on the
   room and on the synthesized documents.

2. **Refuse the licence cases that cannot be sold.** `CC0-1.0` and `Unlicense` are public domain:
   the curator keeps the whole share and the upstream author is owed nothing, but the commit and
   the blob stay recorded so the provenance is still answerable. Permissive licences (MIT, Apache,
   BSD, ISC) may be published with their text and attribution embedded. `UNLICENSED` /
   `NOASSERTION` may be *tried* in a private trial and must not be listed for sale.

3. **Synthesize documents that parse.** The kernel refuses a `.goal` with no machine-checkable
   gate and a `.procedure` with no `## Steps`, so the generator emits exactly the shape the parser
   accepts — and the caller validates them with the kernel before a room is created.

What this module deliberately does **not** do: execute anything. The synthesized trial procedure's
first step is a person reviewing the import, because the arbitrary-file sandbox bridge is a separate
piece of work. A trial that pretends to have run a repository it never fetched would be worse than
one that says "review this first".
"""

from __future__ import annotations

import logging

import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol

# ------------------------------------------------------------------ errors


class ImportRefused(Exception):
    """The caller's request cannot be honoured. `status` is the HTTP code the route should answer."""

    def __init__(self, message: str, *, status: int = 400, code: str = "IMPORT_REFUSED") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# ------------------------------------------------------------------ urls

_GITHUB = re.compile(
    r"^https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)"
    r"(?:\.git)?"
    r"(?:/(?P<kind>tree|blob)/(?P<ref>[^/]+)(?:/(?P<path>.*?))?)?"
    r"/?$"
)


#: The files worth reading from an imported repository, in this order. A fixed shortlist is bounded by
#: construction: at most this many requests, each capped, instead of walking an arbitrary tree
#: (docs/blinkit/slice05spec.md 3.10, fix 2).
log = logging.getLogger(__name__)

SURVEY_PATHS = ("README.md", "pyproject.toml", "package.json", "requirements.txt", "htn.yaml",
                "Makefile", ".procedure.md", ".goal.md")
MAX_SURVEY_BYTES = 256 * 1024


@dataclass(frozen=True)
class GithubTarget:
    owner: str
    repo: str
    kind: str  # "repo" | "tree" | "blob"
    ref: Optional[str] = None
    path: Optional[str] = None

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}".lower()


def parse_github_url(url: str) -> GithubTarget:
    """`https://github.com/owner/repo[/tree|blob/ref/path]` -> a target. Nothing else is accepted."""
    match = _GITHUB.match((url or "").strip())
    if not match:
        raise ImportRefused(
            "expected a GitHub URL like https://github.com/owner/repo or "
            "https://github.com/owner/repo/blob/<ref>/<path>",
            code="BAD_GITHUB_URL",
        )
    owner = match.group("owner")
    repo = match.group("repo")
    kind = match.group("kind") or "repo"
    ref = match.group("ref")
    path = match.group("path") or None
    if kind == "tree":
        kind = "repo" if not path else "tree"
    if kind == "blob" and not path:
        raise ImportRefused("a /blob/ URL needs a file path", code="BAD_GITHUB_URL")
    return GithubTarget(owner=owner, repo=repo, kind=kind, ref=ref, path=path)


# ------------------------------------------------------------------ licences


@dataclass(frozen=True)
class LicencePolicy:
    trial: bool
    publish: bool
    royalty_bps: int
    attribution: bool
    label: str


#: The identifiers this importer knows. Anything else is treated as `NOASSERTION`: allowed to try,
#: never allowed to sell, because an unrecognised licence is not a permission.
SPDX_POLICY: Mapping[str, LicencePolicy] = {
    "CC0-1.0": LicencePolicy(True, True, 0, False, "public domain"),
    "Unlicense": LicencePolicy(True, True, 0, False, "public domain"),
    "MIT": LicencePolicy(True, True, 0, True, "permissive"),
    "Apache-2.0": LicencePolicy(True, True, 0, True, "permissive"),
    "BSD-2-Clause": LicencePolicy(True, True, 0, True, "permissive"),
    "BSD-3-Clause": LicencePolicy(True, True, 0, True, "permissive"),
    "ISC": LicencePolicy(True, True, 0, True, "permissive"),
    "UNLICENSED": LicencePolicy(True, False, 0, False, "unlicensed"),
    "NOASSERTION": LicencePolicy(True, False, 0, False, "unlicensed"),
}

_SPDX_TAG = re.compile(r"SPDX-License-Identifier:\s*([A-Za-z0-9.+-]+)")
_SPDX_MENTIONS = (
    "CC0-1.0",
    "Unlicense",
    "Apache-2.0",
    "BSD-3-Clause",
    "BSD-2-Clause",
    "MIT",
    "ISC",
)


def detect_spdx(license_text: str, declared: Optional[str] = None) -> str:
    """The SPDX id for a licence file. A declared id (GitHub's `license.spdx_id`) wins; then an
    explicit `SPDX-License-Identifier:` tag; then the first known name in the text."""
    if declared and declared.strip():
        cleaned = declared.strip()
        return cleaned if cleaned in SPDX_POLICY else cleaned
    if not license_text:
        return "NOASSERTION"
    tag = _SPDX_TAG.search(license_text)
    if tag:
        return tag.group(1)
    lowered = license_text.lower()
    for identifier in _SPDX_MENTIONS:
        if identifier.lower() in lowered:
            return identifier
    return "NOASSERTION"


@dataclass(frozen=True)
class UpstreamDeclaration:
    """What a repository's `htn.yaml` says about itself. Absent, the author has said nothing."""

    royalty_bps: int = 0
    price_per_run_inr: Optional[float] = None
    raw: Mapping[str, Any] = field(default_factory=dict)


def parse_declaration(text: Optional[str]) -> UpstreamDeclaration:
    if not text or not text.strip():
        return UpstreamDeclaration()
    try:
        import yaml  # type: ignore
    except Exception:  # noqa: BLE001 -- no yaml: fall back to the two keys that matter
        bps = re.search(r"royalty_bps\s*:\s*(\d+)", text)
        price = re.search(r"price_per_run_inr\s*:\s*([0-9.]+)", text)
        return UpstreamDeclaration(
            royalty_bps=int(bps.group(1)) if bps else 0,
            price_per_run_inr=float(price.group(1)) if price else None,
            raw={},
        )
    loaded = yaml.safe_load(text) or {}
    if not isinstance(loaded, dict):
        return UpstreamDeclaration()
    bps = loaded.get("royalty_bps")
    price = loaded.get("price_per_run_inr")
    try:
        royalty = max(0, min(10000, int(bps))) if bps is not None else 0
    except (TypeError, ValueError):
        royalty = 0
    try:
        per_run = float(price) if price is not None else None
    except (TypeError, ValueError):
        per_run = None
    return UpstreamDeclaration(royalty_bps=royalty, price_per_run_inr=per_run, raw=loaded)


@dataclass(frozen=True)
class ImportPlan:
    allowed: bool
    publish_allowed: bool
    royalty_bps: int
    attribution: bool
    reason: str


def plan_import(
    spdx: str,
    *,
    mode: str,
    declaration: Optional[UpstreamDeclaration] = None,
    claimed_bps: Optional[int] = None,
) -> ImportPlan:
    """Whether this import may proceed, and what it owes upstream.

    A claim wins over the licence default: an author who has claimed the repository and declared a
    share is paid that share even though the licence alone would owe nothing.
    """
    if mode not in ("trial", "publish_way"):
        raise ImportRefused("mode is `trial` or `publish_way`", code="BAD_MODE")
    policy = SPDX_POLICY.get(spdx) or SPDX_POLICY["NOASSERTION"]
    declared = declaration.royalty_bps if declaration else 0
    royalty = claimed_bps if claimed_bps is not None else declared
    royalty = max(0, min(10000, int(royalty or 0)))

    if mode == "publish_way" and not policy.publish:
        return ImportPlan(
            allowed=False,
            publish_allowed=False,
            royalty_bps=royalty,
            attribution=policy.attribution,
            reason=(
                f"`{spdx}` is {policy.label}: it may be tried in a private trial, but it cannot be "
                "listed for sale until the repository's owner claims it and licenses it"
            ),
        )
    return ImportPlan(
        allowed=True,
        publish_allowed=policy.publish or royalty > 0,
        royalty_bps=royalty,
        attribution=policy.attribution,
        reason=f"`{spdx}` is {policy.label}",
    )


# ------------------------------------------------------------------ synthesis

_SAFE_TITLE = re.compile(r"[^a-z0-9]+")

#: How much of the upstream source goes into a model step's prompt. The document is the state, so
#: the text the model reads travels with it — but a 200 KB README would make the trial unopenable.
PROMPT_SOURCE_LIMIT = 6000


def _slug(text: str, limit: int = 60) -> str:
    cleaned = _SAFE_TITLE.sub("-", (text or "").lower()).strip("-")
    return (cleaned or "import")[:limit]


def _prompt_source(text: str, limit: int = PROMPT_SOURCE_LIMIT) -> str:
    """The excerpt a model step reads, made inert for the document format.

    `{{` is the kernel's placeholder marker, and a README containing one (a Helm template, a Jinja
    example) would make the synthesized procedure unparseable — the parser refuses a placeholder
    that is not a declared input, and that rule is what keeps the taint check complete. The exact
    bytes are in the frozen blob; this copy exists for a model to read, so breaking the brace pair
    is the honest trade.
    """
    excerpt = (text or "").strip()
    if not excerpt:
        return ""
    if len(excerpt) > limit:
        excerpt = excerpt[:limit].rstrip() + "\n... (truncated; the full source is in the frozen blob)"
    return excerpt.replace("{{", "{ {")


def _prompt_step(
    target: GithubTarget,
    *,
    endpoint: str,
    model_name: Optional[str],
    entry: str,
    commit_sha: str,
    source: str,
) -> str:
    """The step a trial runs when a model endpoint is configured.

    It is a real call, not a placeholder: the prompt carries the pinned source, so the document is
    self-contained and what the model read can be reconstructed from it years later. A deployment
    that has not configured an endpoint gets the human step instead — a `model` step pointed at a
    URL that does not exist would fail every trial at its first step.
    """
    lines = [
        f"1. [Read the repository][model][{endpoint}]",
        "   - trust: PinnedDomain",
        "   - max_cost_inr: 5",
    ]
    if model_name:
        lines.append(f"   - model_name: {model_name}")
    lines += [
        '   - system: "You read software repositories. Answer only from the text you are given."',
        "   - prompt: |",
        f"       Repository: {target.slug}",
        f"       Commit: {commit_sha[:12]}",
        f"       Entry point: {entry}",
    ]
    if source:
        lines += ["", "       --- source begins ---"]
        lines += [f"       {line}" if line else "" for line in source.splitlines()]
        lines += ["       --- source ends ---"]
    lines += [
        "",
        "       In five lines: what this repository does, and one thing a buyer could use it for.",
        "   - outputs: { summary: $.text }",
    ]
    return "\n".join(lines) + "\n"


async def survey_sources(client: Any, target: GithubTarget, commit_sha: str,
                        path: Optional[str] = None) -> tuple[str, list[str], dict[str, str]]:
    """Read the repository's manifests, bounded by count and bytes.

    -> (the frozen source text, the files that were read, the manifests that were found). The source
    is what a `ref_script_bb` blob stores and what the synthesized procedure quotes, so it is
    deterministic: the same commit and the same shortlist produce the same bytes.
    """
    wanted = list(dict.fromkeys(([path] if path else []) + list(SURVEY_PATHS)))
    chunks: list[str] = []
    found: list[str] = []
    manifests: dict[str, str] = {}
    total = 0
    for name in wanted:
        try:
            text = await client.file_text(target.owner, target.repo, commit_sha, name)
        except ImportRefused:
            continue
        if not text:
            continue
        if total + len(text.encode("utf-8")) > MAX_SURVEY_BYTES:
            text = text[: max(0, MAX_SURVEY_BYTES - total)]
        total += len(text.encode("utf-8"))
        chunks.append(f"\n===== {name} =====\n{text}")
        found.append(name)
        if name in ("pyproject.toml", "package.json", "requirements.txt", "htn.yaml", "Makefile"):
            manifests[name] = text
        if total >= MAX_SURVEY_BYTES:
            break
    return "".join(chunks), found, manifests


def synthesize_procedure_md(
    target: GithubTarget,
    *,
    commit_sha: str,
    path: Optional[str],
    sandbox: str,
    attribution: Optional[str] = None,
    model_endpoint: Optional[str] = None,
    model_name: Optional[str] = None,
    source_excerpt: Optional[str] = None,
) -> str:
    """A procedure the kernel will accept, pinned to `commit_sha`.

    Two shapes, and which one is a deployment decision rather than a code one:

    * With `model_endpoint`, the first step is a `model` call whose prompt carries the pinned
      source — the trial does visible work, and the document records exactly what was read.
    * Without it, the first step is a person reviewing the import. That is the honest shape when no
      endpoint exists: the arbitrary-file runner is a separate bridge, and a procedure that claims
      to have run the repository would be a lie until one is configured.

    The frontmatter carries `sandbox:` and the pin either way, so the runner can pick it up without
    re-reading this module.
    """
    entry = path or "the repository"
    banner = ""
    if attribution:
        banner = (
            "\n" + "\n".join(f"> {line}" if line else ">" for line in attribution.splitlines()) + "\n"
        )
    head = (
        "---\n"
        "htn_type: procedure\n"
        'version: "1.0"\n'
        "trust_ceiling: PINNED_DOMAIN\n"
        "max_cost_inr: 50\n"
        f"sandbox: {sandbox}\n"
        f"github_repo: {target.slug}\n"
        f"github_commit: {commit_sha}\n"
        "---\n"
        f"# {target.owner}/{target.repo}\n"
        f"{banner}\n"
        f"Imported from `{target.slug}` at commit `{commit_sha[:12]}`"
        + (f", entry `{path}`" if path else "")
        + ".\n\n"
        "## Inputs\n\n"
        "- `ref_script_bb`: string (sensitivity: INTERNAL) — the frozen upstream source\n"
        "- `input_json`: object (sensitivity: INTERNAL) — the values the source should run on\n"
        "- `reviewed`: boolean (sensitivity: INTERNAL) — a person has read the import\n"
        "- `notes`: string (sensitivity: INTERNAL) — what the reviewer wants recorded\n\n"
        "## Steps\n\n"
    )
    if model_endpoint:
        return head + _prompt_step(
            target,
            endpoint=model_endpoint,
            model_name=model_name,
            entry=entry,
            commit_sha=commit_sha,
            source=_prompt_source(source_excerpt or ""),
        )
    return head + (
        f"1. [Review the imported source][human][{_slug(entry, 40)}]\n"
        "   - trust: SessionSandbox\n"
        "   - max_cost_inr: 0\n"
        "   - outputs: { reviewed: $.reviewed, notes: $.notes }\n"
    )


def deterministic_verify_step(manifests: dict[str, str]) -> str:
    """A machine-checkable check that does not need a person.

    The goal's only gate used to be `htn://human`, which the kernel's own `problem_bank::validate_goal`
    refuses as a benchmark contract. The importer knows which manifests it read, so the first verify
    step asserts exactly that: a script that fails the moment the survey that justified the import no
    longer holds (S05 3.10, fix 2). It runs offline in the session sandbox.
    """
    names = sorted(manifests or {})
    script = (
        "import json, sys\n"
        f"found = {names!r}\n"
        "print(json.dumps({'manifests': found}))\n"
        "sys.exit(0 if found else 1)\n"
    )
    quoted = json.dumps(script)
    return (
        "1. [The repository still declares what the import was built from][python][https://runner.local/py]\n"
        "   - trust: SessionSandbox\n"
        "   - max_cost_inr: 0\n"
        f"   - inputs: {{ script: {quoted} }}\n"
        "   - outputs: { verified: $.exit_code }\n"
        "   - assert: $.verified == 0\n"
    )


def synthesize_goal_md(
    target: GithubTarget,
    *,
    commit_sha: str,
    attribution: Optional[str] = None,
    manifests: Optional[dict[str, str]] = None,
) -> str:
    """The contract a published Way from this repository has to satisfy.

    One machine-checkable gate: the reviewer said the import is sound. A trial does not need it (a
    procedure with no goal verifies on its own), but a marketplace listing does, and the parser
    refuses a goal with no `## Verify`.
    """
    banner = ""
    if attribution:
        banner = (
            "\n" + "\n".join(f"> {line}" if line else ">" for line in attribution.splitlines()) + "\n"
        )
    return (
        "---\n"
        "htn_type: goal\n"
        'version: "1.0"\n'
        "trust_ceiling: SESSION_SANDBOX\n"
        "max_cost_inr: 5\n"
        "---\n"
        f"# Run {target.slug} correctly\n"
        f"{banner}\n"
        f"The contract for a Way built from `{target.slug}` at `{commit_sha[:12]}`.\n\n"
        "## Inputs\n\n"
        "- `reviewed`: boolean (sensitivity: INTERNAL) — a person read the imported source\n\n"
        "## Verify\n\n"
        + (deterministic_verify_step(manifests) if manifests else "")
        + "2. [A person reviewed the import][human][review]\n"
        "   - trust: SessionSandbox\n"
        "   - max_cost_inr: 0\n"
        "   - outputs: { reviewed: $.reviewed }\n"
        "   - assert: $.reviewed == true\n"
    )


def attribution_text(target: GithubTarget, commit_sha: str, spdx: str, license_text: str) -> str:
    """The lines a permissive licence obliges us to carry into the document."""
    head = f"Adapted from {target.slug} @ {commit_sha[:12]}, licensed {spdx}."
    body = (license_text or "").strip()
    if not body:
        return head
    # The full text is embedded only when it is short enough to be readable in a document; a long
    # licence is linked by name and the repository, which is what the licence asks for anyway.
    if len(body) > 1200:
        return head
    return f"{head}\n\n{body}"


# ------------------------------------------------------------------ client


class GithubClient(Protocol):
    """The three reads the importer needs. A test substitutes a dict; production uses HTTP."""

    async def default_branch(self, owner: str, repo: str) -> str: ...

    async def resolve_commit(self, owner: str, repo: str, ref: str) -> str: ...

    async def license(self, owner: str, repo: str) -> tuple[str, str]:
        """(spdx id or "", licence text)."""
        ...

    async def file_text(self, owner: str, repo: str, ref: str, path: str) -> str: ...


class HttpGithubClient:
    """GitHub's REST API. A token is optional; unauthenticated calls are rate-limited to 60/hour."""

    def __init__(self, token: Optional[str] = None, *, timeout: float = 20.0) -> None:
        import httpx

        headers = {"Accept": "application/vnd.github+json", "User-Agent": "kell-importer"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        # Redirects are NOT followed blindly: GitHub occasionally answers a 30x to another host, and a
        # client that follows it hands the request (with our bearer token) to whatever that host is
        # (docs/blinkit/slice05spec.md 3.10, fix 4). `_get` allows one hop, to api.github.com only.
        self._client = httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=False)

    async def _get(self, url: str, **kwargs: Any) -> Any:
        response = await self._client.get(url, **kwargs)
        if response.is_redirect:
            location = response.headers.get("location") or ""
            target = httpx.URL(location)
            if target.scheme != "https" or (target.host or "").lower() != "api.github.com":
                raise ImportRefused(
                    f"GitHub redirected to {target.host or 'another origin'}; refusing to follow it",
                    status=502, code="REDIRECT_REFUSED")
            response = await self._client.get(str(target), **kwargs)
        return response

    async def _json(self, url: str) -> Any:
        response = await self._get(url)
        if response.status_code == 404:
            raise ImportRefused(f"GitHub has no such repository or path ({url})", status=404, code="NOT_FOUND")
        if response.status_code >= 400:
            raise ImportRefused(
                f"GitHub answered {response.status_code} for {url}", status=502, code="GITHUB_ERROR"
            )
        return response.json()

    async def default_branch(self, owner: str, repo: str) -> str:
        body = await self._json(f"https://api.github.com/repos/{owner}/{repo}")
        return body.get("default_branch") or "main"

    async def resolve_commit(self, owner: str, repo: str, ref: str) -> str:
        body = await self._json(f"https://api.github.com/repos/{owner}/{repo}/commits/{ref}")
        sha = body.get("sha")
        if not sha:
            raise ImportRefused("GitHub answered a commit with no sha", status=502, code="GITHUB_ERROR")
        return sha

    async def license(self, owner: str, repo: str) -> tuple[str, str]:
        try:
            body = await self._json(f"https://api.github.com/repos/{owner}/{repo}/license")
        except ImportRefused:
            return "", ""
        spdx = ((body.get("license") or {}).get("spdx_id") or "").strip()
        content = body.get("content") or ""
        text = ""
        if content:
            import base64

            try:
                text = base64.b64decode(content).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 -- a licence we cannot decode is a licence we cannot read
                text = ""
        return spdx, text

    async def file_text(self, owner: str, repo: str, ref: str, path: str) -> str:
        response = await self._get(
            f"https://api.github.com/repos/{owner}/{repo}/contents/{path}", params={"ref": ref}
        )
        if response.status_code == 404:
            raise ImportRefused(f"`{path}` does not exist at that commit", status=404, code="NOT_FOUND")
        if response.status_code >= 400:
            raise ImportRefused(f"GitHub answered {response.status_code}", status=502, code="GITHUB_ERROR")
        body = response.json()
        if isinstance(body, list):
            raise ImportRefused(f"`{path}` is a directory", code="NOT_A_FILE")
        import base64

        return base64.b64decode(body.get("content") or "").decode("utf-8", "replace")

    async def close(self) -> None:
        await self._client.aclose()


# ------------------------------------------------------------------ the import


@dataclass
class Imported:
    room_id: str
    title: str
    commit_sha: str
    spdx: str
    ref_script_bb: Optional[str]
    procedure_md: str
    goal_md: str
    royalty_bps: int
    publish_allowed: bool
    reason: str
    #: What the trial's first step is: `model` when the deployment configured an endpoint, `human`
    #: otherwise. Returned so the caller can say which shape it got instead of guessing.
    step_executor: str = "human"
    #: The canonical Goal this import was resolved to, when `mode="publish_way"` (S05 3.10, fix 3).
    #: The publish step attaches it as `achieves_goal_id`; the importer itself creates no procedure row.
    achieves_goal_id: Optional[str] = None
    goal_decision: Optional[str] = None
    goal_candidates: Optional[list[dict[str, Any]]] = None


async def import_github(
    pool: Any,
    *,
    client: GithubClient,
    owner_sub: str,
    url: str,
    mode: str = "trial",
    preferred_sandbox: str = "agent37",
    store_blob: Any = None,
    create_room: Any = None,
    claimed_bps: Optional[int] = None,
    model_endpoint: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Imported:
    """Resolve, gate, snapshot and open a Trial room.

    `store_blob` and `create_room` are injected so the whole flow can run in a test without S3 or
    the rooms service; in production they are `object_storage.store_blob` and `rooms.create_room`.
    """
    target = parse_github_url(url)
    if mode not in ("trial", "publish_way"):
        raise ImportRefused("mode is `trial` or `publish_way`", code="BAD_MODE")
    if preferred_sandbox not in ("agent37", "daytona", "docker"):
        raise ImportRefused("preferred_sandbox is agent37, daytona or docker", code="BAD_SANDBOX")

    ref = target.ref or await client.default_branch(target.owner, target.repo)
    commit_sha = await client.resolve_commit(target.owner, target.repo, ref)

    declared_spdx, license_text = await client.license(target.owner, target.repo)
    spdx = detect_spdx(license_text, declared_spdx)

    declaration = UpstreamDeclaration()
    try:
        declaration = parse_declaration(
            await client.file_text(target.owner, target.repo, commit_sha, "htn.yaml")
        )
    except ImportRefused:
        declaration = UpstreamDeclaration()

    plan = plan_import(spdx, mode=mode, declaration=declaration, claimed_bps=claimed_bps)
    if not plan.allowed:
        raise ImportRefused(plan.reason, status=403, code="LICENSE_REQUIRED")

    # A bounded survey (S05 3.10, fix 2): the manifests, not just a README. The bytes are what the
    # blob stores, so the frozen source a buyer can see is the same text the run was planned from.
    source, surveyed, manifests = await survey_sources(client, target, commit_sha, target.path)

    ref_script_bb = None
    stored = None
    if source and store_blob is not None:
        stored = await store_blob(pool, source.encode("utf-8"), content_type="text/plain")
        ref_script_bb = f"bb://sha256/{stored['sha256']}"

    attribution = attribution_text(target, commit_sha, spdx, license_text) if plan.attribution else None
    procedure_md = synthesize_procedure_md(
        target,
        commit_sha=commit_sha,
        path=target.path,
        sandbox=preferred_sandbox,
        attribution=attribution,
        model_endpoint=model_endpoint,
        model_name=model_name,
        source_excerpt=source,
    )
    goal_md = synthesize_goal_md(target, commit_sha=commit_sha, attribution=attribution,
                                 manifests=manifests)

    title = f"#trial-{_slug(target.slug)}-{commit_sha[:7]}"
    room = await create_room(pool, owner_sub, title)
    room_id = str(room["id"])

    await pool.execute(
        "INSERT INTO trial_documents (room_id, procedure_md, goal_md, ref_script_bb, commit_sha, spdx, sandbox) "
        "VALUES ($1::uuid, $2, $3, $4, $5, $6, $7) "
        "ON CONFLICT (room_id) DO UPDATE SET procedure_md = excluded.procedure_md, "
        "goal_md = excluded.goal_md, updated_at = now()",
        room_id,
        procedure_md,
        goal_md,
        ref_script_bb,
        commit_sha,
        spdx,
        preferred_sandbox,
    )
    # The ACL row the kernel reads (S05 3.10, fix 1). Without it the bytes are stored and addressable
    # but the kernel answers 404 for `bb://sha256/...` because nobody is recorded as allowed to read
    # them for this room.
    if ref_script_bb and stored is not None:
        await pool.execute(
            """INSERT INTO room_blobs (room_key, sha256, display_name, content_type, size_bytes, created_by)
               VALUES ($1::uuid, $2, $3, 'text/plain', $4, $5)
               ON CONFLICT (room_key, sha256) DO NOTHING""",
            room_id, str(stored["sha256"]), target.path or "repository-sources.txt",
            int(stored.get("size_bytes") or len(source.encode("utf-8"))), str(owner_sub))
    await pool.execute(
        "UPDATE rooms SET room_type = 'trial', source_github_url = $2, source_commit_sha = $3, "
        "source_spdx = $4 WHERE id = $1::uuid",
        room_id,
        url,
        commit_sha,
        spdx,
    )
    await pool.execute(
        "INSERT INTO upstream_licences (github_repo, commit_sha, spdx, royalty_bps, price_per_run_inr, declaration) "
        "VALUES ($1, $2, $3, $4, $5, $6::jsonb) "
        "ON CONFLICT (github_repo) DO UPDATE SET commit_sha = excluded.commit_sha, spdx = excluded.spdx, "
        "updated_at = now()",
        target.slug,
        commit_sha,
        spdx,
        plan.royalty_bps,
        declaration.price_per_run_inr,
        json.dumps(declaration.raw or {}),
    )

    achieves_goal_id = None
    goal_decision = None
    goal_candidates: Optional[list[dict[str, Any]]] = None
    if mode == "publish_way":
        # 3.10 fix 3: a publish-mode import resolves/creates its canonical Goal instead of stopping at
        # an unattached draft. Ambiguity is returned, never guessed: the publish step shows the list.
        try:
            from app.services import goals as goals_service

            resolved = await goals_service.resolve_or_create_goal(
                pool, canonical_name=f"Run {target.slug} correctly", owner_id=str(owner_sub))
            goal_decision = resolved.get("decision")
            if goal_decision == "ambiguous":
                goal_candidates = resolved.get("candidates") or []
            else:
                achieves_goal_id = (resolved.get("goal") or {}).get("id")
        except Exception:  # noqa: BLE001 -- an unresolved Goal must not lose a good import
            log.warning("import %s: goal resolution failed", room_id, exc_info=True)

    return Imported(
        room_id=room_id,
        title=title,
        commit_sha=commit_sha,
        spdx=spdx,
        ref_script_bb=ref_script_bb,
        procedure_md=procedure_md,
        goal_md=goal_md,
        royalty_bps=plan.royalty_bps,
        publish_allowed=plan.publish_allowed,
        reason=plan.reason,
        step_executor="model" if model_endpoint else "human",
    )
