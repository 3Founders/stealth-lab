"""Way thumbnails (app/services/way_thumbnails.py): varied art direction, the upload guardrails, fail-closed screening."""
from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest
from PIL import Image

from app.services import way_thumbnails as t


# ----------------------------------------------------------------------------------------------- a small fake pool

class FakePool:
    """Answers the handful of queries way_thumbnails makes; records every write."""

    def __init__(self, *, owner: str = "u1", status: str = "ai_approved", rejected_phashes=(), uploads_today: int = 0):
        self.owner, self.status = owner, status
        self.rejected_phashes = list(rejected_phashes)
        self.uploads_today = uploads_today
        self.rows: list[dict] = []
        self.writes: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql: str, *args: Any):
        if "FROM goal_submissions WHERE id = $1::uuid AND owner_id" in sql:
            return {"id": args[0], "status": self.status} if args[1] == self.owner else None
        if "FROM goal_submissions WHERE id = $1::uuid" in sql:
            return {"id": args[0], "goal_name": "Security audit of a web app",
                    "description": "Checks a web app for vulnerabilities.", "status": self.status}
        return None

    async def fetch(self, sql: str, *args: Any):
        if "status = 'rejected' AND phash" in sql:
            return [{"phash": p} for p in self.rejected_phashes]
        return []

    async def fetchval(self, sql: str, *args: Any):
        if sql.lstrip().startswith("SELECT count(*)"):
            return self.uploads_today
        if "INSERT INTO way_thumbnails" in sql:
            self.rows.append({"sql": sql, "args": args})
            return f"row{len(self.rows)}"
        if "SELECT webp FROM way_thumbnails WHERE sha256" in sql:
            return b"WEBP" if args[0] == "a" * 64 else None
        return None

    async def execute(self, sql: str, *args: Any):
        self.writes.append((sql, args))
        return "OK"


def _png(w: int, h: int, colour=(200, 60, 40), *, pattern: bool = False, seed: int = 7) -> bytes:
    img = Image.new("RGB", (w, h), colour)
    if pattern:
        # Coarse random blocks: real left-to-right structure at the hash's 9x8 scale, like a real picture.
        import random
        rnd = random.Random(seed)
        bw, bh = w // 12, h // 10
        for bx in range(12):
            for by in range(10):
                v = rnd.randrange(256)
                img.paste((v, 255 - v, (v * 7) % 256), (bx * bw, by * bh, (bx + 1) * bw, (by + 1) * bh))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _screen(decision: str, **kw) -> Any:
    async def fn(_webp: bytes):
        return t.Screen(decision, "fake", **kw)
    return fn


@pytest.fixture(autouse=True)
def _no_public_bucket(monkeypatch):
    monkeypatch.delenv("OBJECT_STORAGE_PUBLIC_URL", raising=False)
    monkeypatch.delenv("OBJECT_STORAGE_PUBLIC_BASE", raising=False)
    monkeypatch.setenv("KELL_RUN_GATEWAY_URL", "https://mcp.example")


# -------------------------------------------------------------------------------------------------- art direction

def test_fallback_art_is_stable_for_a_way_and_varied_across_ways():
    a1 = t.fallback_art("Security audit of a web app", "x")
    a2 = t.fallback_art("Security audit of a web app", "something else")
    assert (a1.style, a1.palette) == (a2.style, a2.palette)
    titles = [f"Way number {i}: {w}" for i, w in enumerate(["plan a trip", "review code", "summarise a paper",
                                                            "size a market", "write a talk", "audit security",
                                                            "send a newsletter", "clean a dataset", "draft a contract",
                                                            "design a logo", "triage bugs", "price a product"])]
    looks = {(x.style, x.palette) for x in (t.fallback_art(s, "") for s in titles)}
    styles = {x.style for x in (t.fallback_art(s, "") for s in titles)}
    assert len(looks) >= 10 and len(styles) >= 5


def test_fallback_subject_follows_the_way_and_avoid_moves_the_style():
    a = t.fallback_art("Find CVEs in my repository", "a security audit")
    assert "shield" in a.subject
    moved = t.fallback_art("Find CVEs in my repository", "", avoid=(f"{a.style}/{a.palette}",))
    assert moved.style != a.style


class _Provider:
    name, model = "fake", "m"

    def __init__(self, answer: str):
        self.answer = answer

    async def complete(self, system: str, user: str, max_tokens: int) -> str:
        assert "<untrusted_data>" in user
        return self.answer


def test_a_models_choice_is_used_when_it_names_curated_entries():
    art = asyncio.run(t.art_direction("Plan a trip", "Plans a holiday", providers=[_Provider(
        '{"style": "paper-cut", "palette": "ocean", "subject": "a folded map under a paper plane", "mood": "light"}')]))
    assert (art.style, art.palette, art.subject) == ("paper-cut", "ocean", "a folded map under a paper plane")
    assert art.by == "model:fake"


def test_invented_styles_and_unsafe_subjects_fall_back():
    base = t.fallback_art("Plan a trip", "Plans a holiday")
    art = asyncio.run(t.art_direction("Plan a trip", "Plans a holiday", providers=[_Provider(
        '{"style": "photoreal", "palette": "neon-rainbow", "subject": "a naked figure", "mood": "x"}')]))
    assert (art.style, art.palette, art.subject) == (base.style, base.palette, base.subject)


def test_no_model_means_the_hash_look():
    art = asyncio.run(t.art_direction("Plan a trip", "Plans a holiday", providers=[]))
    assert art.by == "hash"


def test_the_prompt_carries_the_way_the_palette_and_forbids_text():
    art = t.Art("blueprint", "midnight-neon", "a shield over a grid")
    p = t.image_prompt(art, 'Find CVEs "now"', "Scans a repository\nfor known vulnerabilities.")
    assert "#7C4DFF" in p and "#0F1226" in p and t.STYLES["blueprint"][:20] in p
    assert "Procedure: \"Find CVEs 'now'\"" in p                       # its own words, quotes defused, one line
    assert 'What it does: "Scans a repository for known vulnerabilities."' in p
    assert p.rstrip().splitlines()[-1].startswith("Never: text, letters")
    assert "people's faces" in p


def test_openai_drawing_falls_back_to_flux(monkeypatch):
    from app.tool_routing import gateway

    calls = []

    async def openai_fails(prompt):
        calls.append("openai")
        raise RuntimeError("down")

    async def flux(prompt, size, *, model=None):
        calls.append(("flux", model))
        return b"PNG", 0.1
    monkeypatch.setattr(t, "_openai_image", openai_fails)
    monkeypatch.setattr(gateway, "generate_image", flux)
    monkeypatch.setenv("THUMB_IMAGE_PROVIDER", "openai")
    monkeypatch.setenv("THUMB_IMAGE_MODEL", "black-forest-labs/FLUX-1-dev")
    assert asyncio.run(t.draw("p")) == b"PNG"
    assert calls == ["openai", ("flux", "black-forest-labs/FLUX-1-dev")]


# ---------------------------------------------------------------------------------------------------- the image

def test_normalise_crops_to_16_9_and_reencodes():
    webp, ph = t.normalise(_png(2000, 2000), strict=True)
    img = Image.open(io.BytesIO(webp))
    assert img.format == "WEBP" and img.size == (1280, 720)
    assert isinstance(ph, int) and -(1 << 63) <= ph < (1 << 63)


def test_normalise_drops_metadata():
    img = Image.new("RGB", (1600, 900), (10, 120, 200))
    exif = Image.Exif()
    exif[0x010E] = "secret description"          # ImageDescription
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    assert b"secret description" in buf.getvalue()
    webp, _ = t.normalise(buf.getvalue())
    assert b"secret description" not in webp
    assert not Image.open(io.BytesIO(webp)).getexif()


@pytest.mark.parametrize("data,msg", [
    (b"GIF89a" + b"\x00" * 100, "PNG, JPEG or WebP"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "PNG, JPEG or WebP"),
    (b"\x89PNG\r\n\x1a\n" + b"junk" * 10, "could not be read"),
])
def test_normalise_refuses_what_is_not_a_supported_image(data, msg):
    with pytest.raises(t.ThumbnailError, match=msg):
        t.normalise(data)


def test_normalise_refuses_small_and_extreme_images():
    with pytest.raises(t.ThumbnailError, match="at least"):
        t.normalise(_png(320, 180))
    with pytest.raises(t.ThumbnailError, match="narrow or too tall"):
        t.normalise(_png(4000, 700))


def test_normalise_refuses_a_decompression_bomb(monkeypatch):
    monkeypatch.setattr(t, "MAX_PIXELS", 1_000_000)
    with pytest.raises(t.ThumbnailError):
        t.normalise(_png(2000, 1200))


def test_normalise_refuses_an_oversized_file(monkeypatch):
    monkeypatch.setattr(t, "MAX_UPLOAD_BYTES", 100)
    with pytest.raises(t.ThumbnailError, match="over"):
        t.normalise(_png(1280, 720))


def test_perceptual_hash_matches_a_reencoded_copy_and_not_a_different_picture():
    _, a = t.normalise(_png(1600, 900, pattern=True))
    img = Image.open(io.BytesIO(_png(1600, 900, pattern=True))).convert("RGB").resize((1400, 788))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=60)
    _, b = t.normalise(buf.getvalue())
    _, c = t.normalise(_png(1600, 900, pattern=True, seed=99))
    assert t.distinctive(a) and t.distinctive(c)
    assert t.hamming(a, b) <= t.SIMILAR_BITS
    assert t.hamming(a, c) > t.SIMILAR_BITS


def test_a_blank_picture_never_blocks_another_blank_picture():
    _, flat = t.normalise(_png(1600, 900))
    assert not t.distinctive(flat)
    pool = FakePool(rejected_phashes=[flat])
    out = asyncio.run(t.upload(pool, "u1", "s1", _png(1600, 900, colour=(10, 200, 90)), screen_fn=_screen("clear")))
    assert out["status"] == "ready"


# ------------------------------------------------------------------------------------------------------- uploads

def test_a_clear_upload_is_shown_and_kept_in_the_database_without_a_public_bucket():
    pool = FakePool()
    out = asyncio.run(t.upload(pool, "u1", "s1", _png(1600, 900), screen_fn=_screen("clear")))
    assert out["status"] == "ready"
    assert out["thumb_url"].startswith("https://mcp.example/v1/ways/thumbnails/") and out["thumb_url"].endswith(".webp")
    args = pool.rows[-1]["args"]
    assert args[1] == "ready" and args[5] == "db" and args[6]          # status, stored_in, webp bytes
    assert any("status = 'retired'" in sql for sql, _ in pool.writes)  # the older custom one steps aside


def test_a_borderline_upload_is_held_and_not_shown():
    pool = FakePool()
    out = asyncio.run(t.upload(pool, "u1", "s1", _png(1600, 900), screen_fn=_screen("hold", categories=["violence"])))
    assert out["status"] == "held" and "review" in out["reason"]
    assert pool.rows[-1]["args"][1] == "held"
    assert not any("status = 'retired'" in sql for sql, _ in pool.writes)


def test_a_flagged_upload_is_refused_with_the_reason_and_its_bytes_are_not_kept():
    pool = FakePool()
    with pytest.raises(t.ThumbnailError, match="sexual content"):
        asyncio.run(t.upload(pool, "u1", "s1", _png(1600, 900), screen_fn=_screen("reject", categories=["sexual"])))
    args = pool.rows[-1]["args"]
    assert args[1] == "rejected" and args[6] is None and args[10] is not None    # no webp, phash kept


def test_no_moderator_means_not_shown(monkeypatch):
    async def none(_webp):
        return None
    pool = FakePool()
    with pytest.raises(t.ThumbnailError, match="could not be checked"):
        asyncio.run(t.upload(pool, "u1", "s1", _png(1600, 900), screen_fn=none))
    assert pool.rows[-1]["args"][1] == "failed"


def test_a_picture_refused_before_cannot_come_back_slightly_changed():
    data = _png(1600, 900, pattern=True)
    _, ph = t.normalise(data)
    pool = FakePool(rejected_phashes=[ph ^ 0b101])          # two bits off: a recompressed copy
    called = []

    async def screen(_webp):
        called.append(1)
        return t.Screen("clear", "fake")
    with pytest.raises(t.ThumbnailError, match="refused before"):
        asyncio.run(t.upload(pool, "u1", "s1", data, screen_fn=screen))
    assert not called


def test_only_the_author_can_upload_and_uploads_are_rate_limited():
    with pytest.raises(LookupError):
        asyncio.run(t.upload(FakePool(owner="someone-else"), "u1", "s1", _png(1600, 900), screen_fn=_screen("clear")))
    with pytest.raises(t.ThumbnailError, match="a day"):
        asyncio.run(t.upload(FakePool(uploads_today=t.UPLOADS_PER_DAY), "u1", "s1", _png(1600, 900),
                             screen_fn=_screen("clear")))


def test_the_reason_names_categories_in_plain_words():
    assert t._say(t.Screen("reject", "x", ["violence/graphic", "self-harm"])) == "graphic violence, self-harm"
    assert t._say(t.Screen("reject", "x", [])) == "it did not pass the image screen"


# ------------------------------------------------------------------------------------------------------ serving

def test_only_a_ready_database_thumbnail_with_a_real_hash_is_served():
    pool = FakePool()
    assert asyncio.run(t.served_bytes(pool, "a" * 64)) == b"WEBP"
    assert asyncio.run(t.served_bytes(pool, "../etc/passwd")) is None
    assert asyncio.run(t.served_bytes(pool, "A" * 64)) is None


def test_url_for_prefers_the_public_bucket(monkeypatch):
    assert t.url_for(None, None) is None
    assert t.url_for("b" * 64, "db") == f"https://mcp.example/v1/ways/thumbnails/{'b' * 64}.webp"
    monkeypatch.setenv("OBJECT_STORAGE_PUBLIC_BASE", "https://img.example")
    assert t.url_for("b" * 64, "public") == f"https://img.example/thumbs/{'b' * 64}.webp"


# ---------------------------------------------------------------------------------------------------- generation

def test_generation_draws_screens_and_stores_a_ready_thumbnail(monkeypatch):
    prompts = []

    async def image(prompt: str, size: str):
        prompts.append((prompt, size))
        return _png(1280, 720, pattern=True), 0.1

    async def clear(_webp, **_):
        return t.Screen("clear", "fake")
    monkeypatch.setattr(t, "screen_image", clear)
    pool = FakePool()
    out = asyncio.run(t.generate(pool, "s1", image_fn=image, providers=[]))
    assert out["status"] == "ready" and out["thumb_url"].endswith(".webp")
    assert prompts[0][1] == "1280x720" and "Never: text" in prompts[0][0]
    assert "Security audit of a web app" in prompts[0][0]
    ready = [args for sql, args in pool.writes if "SET status = 'ready'" in sql]
    assert ready and ready[0][4] == "db"


def test_a_generated_picture_the_screen_refuses_is_not_shown(monkeypatch):
    async def image(prompt: str, size: str):
        return _png(1280, 720), 0.1

    async def refuse(_webp, **_):
        return t.Screen("reject", "fake", ["violence"])
    monkeypatch.setattr(t, "screen_image", refuse)
    pool = FakePool()
    out = asyncio.run(t.generate(pool, "s1", image_fn=image, providers=[]))
    assert out["status"] == "rejected"
    assert not any("SET status = 'ready'" in sql for sql, _ in pool.writes)


def test_a_failed_image_call_is_recorded_not_raised(monkeypatch):
    async def boom(prompt: str, size: str):
        raise RuntimeError("model down")
    pool = FakePool()
    out = asyncio.run(t.generate(pool, "s1", image_fn=boom, providers=[]))
    assert out["status"] == "failed"
    assert any("status = 'failed'" in sql for sql, _ in pool.writes)


def test_an_unpublished_way_gets_no_thumbnail():
    with pytest.raises(t.ThumbnailError, match="published"):
        asyncio.run(t.generate(FakePool(status="reviewing"), "s1", image_fn=None, providers=[]))
