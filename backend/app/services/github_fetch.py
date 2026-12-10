"""Built-in GitHub repo snapshot: `{repo_url, ref?, paths?, max_files?, max_bytes?}` -> the repo's text files.

Behind `GET/POST /v1/tools/github/fetch` (app/api/tools.py). The URL must be exactly
`https://github.com/<owner>/<repo>`; every request goes to api.github.com, and a redirect is followed only to a
GitHub-owned host, so a hostile `repo_url` cannot make this server fetch anything else. The tarball is read in memory:
no path from the archive ever touches the disk, so a `../` member has nowhere to land, and it is refused anyway.
"""
from __future__ import annotations

import io
import re
import tarfile
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import httpx

MAX_FILES_CAP = 50
MAX_BYTES_CAP = 256_000
MAX_TARBALL = 25 * 1024 * 1024
API = "https://api.github.com"
ALLOWED_HOSTS = {"api.github.com", "codeload.github.com", "github.com", "objects.githubusercontent.com"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", "vendor"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock", "gemfile.lock",
             "uv.lock", "composer.lock", "go.sum", "pipfile.lock", "bun.lockb"}
_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98})"
_REPO_URL = re.compile(rf"^https://github\.com/({_NAME})/({_NAME}?)(?:\.git)?/?$")
_REF = re.compile(r"^[A-Za-z0-9._/@+-]{1,200}$")

MANIFEST = {"tools": [{
    "name": "fetch_github_repo",
    "description": "Fetch a snapshot of a public (or, with a token, private) GitHub repository: its file tree and the "
                   "text of its key files, pinned to a commit.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "repo_url": {"type": "string", "description": "https://github.com/<owner>/<repo>"},
            "ref": {"type": "string", "description": "branch, tag or commit; default branch if omitted"},
            "paths": {"type": "array", "items": {"type": "string"}, "description": "only files under these paths"},
            "max_files": {"type": "integer", "minimum": 1, "maximum": MAX_FILES_CAP},
            "max_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_BYTES_CAP},
        },
        "required": ["repo_url"],
    },
}]}


class FetchError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def parse_repo_url(repo_url: Any) -> tuple[str, str]:
    """(owner, repo) from exactly `https://github.com/<owner>/<repo>`; anything else is a 400."""
    text = str(repo_url or "").strip()
    parts = urlsplit(text)
    if parts.scheme != "https" or (parts.hostname or "").lower() != "github.com" or parts.username or parts.password \
            or parts.port or parts.query or parts.fragment:
        raise FetchError(400, "repo_url must be https://github.com/<owner>/<repo>")
    m = _REPO_URL.match(f"https://github.com{parts.path}")
    if not m:
        raise FetchError(400, "repo_url must be https://github.com/<owner>/<repo>")
    owner, repo = m.group(1), m.group(2)
    if repo.endswith(".git"):
        repo = repo[:-4]
    if owner in (".", "..") or repo in (".", "..") or not repo:
        raise FetchError(400, "repo_url must be https://github.com/<owner>/<repo>")
    return owner, repo


def _clamp(value: Any, cap: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, cap))


def _safe_member(name: str) -> Optional[str]:
    """The archive path without its top-level directory, or None when it is unsafe or skipped."""
    parts = [p for p in name.replace("\\", "/").split("/")]
    if len(parts) < 2 or name.startswith("/") or any(p in ("..", "") for p in parts[1:]):
        return None
    rel = parts[1:]
    if any(p in SKIP_DIRS for p in rel[:-1]):
        return None
    if rel[-1].lower() in LOCKFILES:
        return None
    return "/".join(rel)


def _text(data: bytes) -> Optional[str]:
    if b"\x00" in data[:8000]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def extract(tar_bytes: bytes, *, paths: Optional[list[str]] = None, max_files: int = MAX_FILES_CAP,
            max_bytes: int = MAX_BYTES_CAP) -> dict:
    """-> {tree, files: [{path, content}], truncated}. In memory only; binary, lock and vendored files are skipped."""
    max_files = _clamp(max_files, MAX_FILES_CAP, MAX_FILES_CAP)
    max_bytes = _clamp(max_bytes, MAX_BYTES_CAP, MAX_BYTES_CAP)
    wanted = [p.strip().strip("/") for p in (paths or []) if isinstance(p, str) and p.strip().strip("/")
              and ".." not in p.split("/")]
    entries: list[tuple[str, tarfile.TarInfo]] = []
    try:
        tf = tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*")
    except tarfile.TarError as exc:
        raise FetchError(502, "GitHub returned an archive that could not be read") from exc
    with tf:
        for member in tf:
            if not member.isreg():                       # no dirs, symlinks, hardlinks, devices
                continue
            rel = _safe_member(member.name)
            if rel is None:
                continue
            if wanted and not any(rel == w or rel.startswith(w + "/") for w in wanted):
                continue
            entries.append((rel, member))
        # shallow, readable files first: README and manifests before deep sources
        entries.sort(key=lambda e: (e[0].count("/"), e[0].lower()))
        tree = [rel for rel, _ in entries][:2000]
        files, used, truncated = [], 0, len(entries) > 2000
        for rel, member in entries:
            if len(files) >= max_files:
                truncated = True
                break
            if member.size > max_bytes - used:
                truncated = True
                continue
            handle = tf.extractfile(member)
            text = _text(handle.read()) if handle else None
            if text is None:                              # binary
                continue
            files.append({"path": rel, "content": text})
            used += len(text.encode("utf-8"))
    return {"tree": tree, "files": files, "truncated": truncated}


async def _get(client: httpx.AsyncClient, url: str, headers: dict, *, limit: Optional[int] = None) -> httpx.Response:
    """GET following redirects by hand: only to GitHub-owned HTTPS hosts, and the token only to api.github.com."""
    from app.providers.types import ProviderCallDenied
    from app.providers import url_guard

    for _ in range(4):
        host = (urlsplit(url).hostname or "").lower()
        if urlsplit(url).scheme != "https" or host not in ALLOWED_HOSTS:
            raise FetchError(400, "refused: not a GitHub host")
        try:
            await url_guard.check_endpoint(url)
        except ProviderCallDenied as exc:
            raise FetchError(400, f"refused: {exc}") from exc
        send = dict(headers)
        if host != "api.github.com":
            send.pop("Authorization", None)
        resp = await client.get(url, headers=send, follow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            url = str(httpx.URL(url).join(resp.headers["location"]))
            continue
        if limit is not None and len(resp.content) > limit:
            raise FetchError(413, "the repository archive is too large to snapshot")
        return resp
    raise FetchError(502, "too many redirects from GitHub")


async def fetch_repo(args: dict, *, token: str = "", client: Optional[httpx.AsyncClient] = None) -> dict:
    owner, repo = parse_repo_url(args.get("repo_url"))
    ref = str(args.get("ref") or "").strip()
    if ref and (not _REF.match(ref) or ".." in ref):
        raise FetchError(400, "ref is a branch, tag or commit name")
    paths = args.get("paths")
    if paths is not None and not (isinstance(paths, list) and all(isinstance(p, str) for p in paths)):
        raise FetchError(400, "paths is a list of strings")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "kell-github-fetch",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    base = f"{API}/repos/{quote(owner)}/{quote(repo)}"
    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0))
    try:
        if not ref:
            info = await _get(client, base, headers)
            _check(info, "repository")
            ref = str((info.json() or {}).get("default_branch") or "HEAD")
        sha_resp = await _get(client, f"{base}/commits/{quote(ref, safe='/')}",
                              {**headers, "Accept": "application/vnd.github.sha"})
        _check(sha_resp, "ref")
        sha = sha_resp.text.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise FetchError(502, "GitHub did not return a commit sha")
        tar = await _get(client, f"{base}/tarball/{sha}", headers, limit=MAX_TARBALL)
        _check(tar, "archive")
    finally:
        if own:
            await client.aclose()
    out = extract(tar.content, paths=paths, max_files=args.get("max_files"), max_bytes=args.get("max_bytes"))
    return {"owner": owner, "repo": repo, "ref": ref, "commit_sha": sha, **out}


def _check(resp: httpx.Response, what: str) -> None:
    if resp.status_code == 404:
        raise FetchError(404, f"{what} not found (private repositories need a GitHub token)")
    if resp.status_code in (401, 403):
        raise FetchError(403 if resp.status_code == 403 else 401, f"GitHub refused the {what} request "
                                                                  "(rate limit, or a missing/invalid token)")
    if resp.status_code >= 400:
        raise FetchError(502, f"GitHub answered {resp.status_code} for the {what}")
