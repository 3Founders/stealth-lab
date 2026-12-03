"""
Objections to a published Way or to its thumbnail (owner, 2026-12-03).

The automated screens are not right every time: the content screen passes a Way's text, the image screen passes
its picture, and either can miss. So anyone signed in can raise an objection from the Way page: a standard category,
a description, and optionally a screenshot. This module files it and feeds it back to kell's team.

On arrival (all before the person gets an answer):

  1. Stored with its reporter. One open objection per person per target: a repeat changes nothing and says so.
     At most 20 objections a day from one person.
  2. A serious category re-runs the screen on what was objected to -- the image screen on the thumbnail
     (way_thumbnails.screen_image), the content screen on the Way's text (economy.content_screen). If the screen
     now agrees, the thumbnail or the Way is hidden at once and the objection is marked upheld by the re-check.
  3. Child sexual exploitation is never left up while it waits: the target is hidden at once, whatever the screen
     says, and the objection is logged at ERROR for the team's follow-up.
  4. Otherwise enough different people hide it pending review: 2 for a thumbnail, 3 for a Way.
  5. The team is emailed (CONTACT_NOTIFY_TO / KELL_MODERATION_EMAIL) with what was objected to and what was done.

Hidden means: a thumbnail goes back to `held` (the Way shows its other picture, or a new generated one is drawn);
a Way gets `goal_submissions.hidden_at`, which takes it off the catalogue and its public page and stops new runs,
while its author still sees it with the reason. Nothing is deleted. The review queue (`queue`, `decide`) upholds
an objection (the hide stands, or is applied now) or dismisses it (what was hidden for it comes back).

The screenshot is evidence and stays private: normalised and re-encoded (no metadata), kept in the private object
store or the database, and read only through the admin route. It is never public and never screened away -- a
screenshot of something objectionable is exactly what the reviewer needs to see.
"""
from __future__ import annotations

import io
import logging
import os
from typing import Any, Optional

import httpx

log = logging.getLogger(__name__)

# The standard set (the categories the large platforms share). key -> (label shown to the person, hint).
CATEGORIES: dict[str, tuple[str, str]] = {
    "sexual": ("Nudity or sexual content", "Explicit or suggestive images or text."),
    "child_safety": ("Child sexual exploitation", "Anything that sexualises or endangers a minor."),
    "violence": ("Violence or graphic content", "Gore, injury, or content that promotes violence."),
    "hate": ("Hate speech or symbols", "Attacks on people for who they are."),
    "harassment": ("Harassment, bullying or abuse", "Targets, threatens or demeans a person."),
    "self_harm": ("Suicide or self-harm", "Promotes or instructs self-harm."),
    "illegal": ("Illegal or dangerous activity", "Drugs, weapons, or other regulated or dangerous goods."),
    "malicious": ("Malware, hacking or a security risk", "Steals data, attacks systems, or hides harmful commands."),
    "scam": ("Scam, fraud or spam", "Tricks people out of money or information, or floods the catalogue."),
    "misleading": ("Misleading or doesn't do what it says", "The Way or its picture misrepresents what you get."),
    "ip": ("Copyright or trademark infringement", "Uses someone else's work, logo or brand without permission."),
    "privacy": ("Private or personal information", "Exposes someone's personal details."),
    "other": ("Something else", "Tell us what is wrong."),
}
# These re-run the screen at once.
SERIOUS = {"sexual", "child_safety", "violence", "hate", "harassment", "self_harm", "illegal", "malicious"}
ZERO_TOLERANCE = {"child_safety"}
HIDE_THUMBNAIL_AFTER = int(os.environ.get("KELL_HIDE_THUMB_AFTER_OBJECTIONS", "2"))
HIDE_WAY_AFTER = int(os.environ.get("KELL_HIDE_WAY_AFTER_OBJECTIONS", "3"))
PER_DAY = 20
MAX_DESCRIPTION = 2000
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
SCREENSHOT_MAX_W = 1920


class ObjectionError(ValueError):
    """A refusal safe to show the person."""


def categories() -> list[dict]:
    return [{"key": k, "label": v[0], "hint": v[1]} for k, v in CATEGORIES.items()]


# ------------------------------------------------------------------------------------------------- the screenshot

def screenshot_webp(data: bytes) -> bytes:
    """A screenshot as evidence: any PNG/JPEG/WebP, re-encoded (no metadata), at most 1920 wide, NOT cropped."""
    from PIL import Image

    from app.services import way_thumbnails as thumbs

    if len(data) > MAX_SCREENSHOT_BYTES:
        raise ObjectionError(f"the screenshot is over {MAX_SCREENSHOT_BYTES // (1024 * 1024)} MB")
    if thumbs.sniff(data) is None:
        raise ObjectionError("attach the screenshot as a PNG, JPEG or WebP image")
    Image.MAX_IMAGE_PIXELS = thumbs.MAX_PIXELS
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > thumbs.MAX_PIXELS:
            raise ObjectionError("the screenshot is too large to process")
        img.load()
    except ObjectionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ObjectionError("the screenshot could not be read") from exc
    img = img.convert("RGB")
    if img.width > SCREENSHOT_MAX_W:
        img = img.resize((SCREENSHOT_MAX_W, max(1, round(img.height * SCREENSHOT_MAX_W / img.width))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=82, method=4)
    return buf.getvalue()


async def _keep_private(webp: bytes) -> tuple[Optional[str], Optional[bytes]]:
    """-> (locator in the private store, None) or (None, bytes for the database). Never the public bucket."""
    from app.services import object_storage as obs

    store = obs.get_store()
    if store is not None and store.backend in ("s3", "file"):
        try:
            _sha, locator = await store.put(webp, content_type="image/webp")
            return locator, None
        except Exception as exc:  # noqa: BLE001 -- the database still holds it
            log.warning("objection screenshot: private store failed (%s); kept in the database", type(exc).__name__)
    return None, webp


async def screenshot_bytes(pool: Any, objection_id: str) -> Optional[bytes]:
    """For the review queue only."""
    from app.services import object_storage as obs

    row = await pool.fetchrow("SELECT screenshot, screenshot_locator FROM way_objections WHERE id = $1::uuid",
                              objection_id)
    if row is None:
        return None
    if row["screenshot"]:
        return bytes(row["screenshot"])
    if row["screenshot_locator"]:
        store = obs.get_store()
        return await store.get(row["screenshot_locator"]) if store else None
    return None


# ------------------------------------------------------------------------------------------------------- filing

async def _way(pool: Any, submission_id: str) -> dict:
    row = await pool.fetchrow(
        "SELECT id::text AS id, goal_name, description, status, owner_id, hidden_at FROM goal_submissions "
        "WHERE id = $1::uuid", str(submission_id))
    if row is None or row["status"] not in ("approved", "ai_approved"):
        raise LookupError("no published Way with that id")
    return dict(row)


async def _way_text(pool: Any, way: dict) -> dict:
    steps = await pool.fetch(
        "SELECT step_order, kind, title, description, prompt FROM goal_submission_steps WHERE submission_id = $1::uuid "
        "ORDER BY step_order", way["id"])
    return {"goal": way["goal_name"], "description": way["description"],
            "steps": [{k: s[k] for k in ("step_order", "kind", "title", "description", "prompt") if s[k]} for s in steps]}


async def file(pool: Any, reporter: str, submission_id: str, *, target: str, category: str, description: str = "",
               screenshot: Optional[bytes] = None, image_screen: Any = None, text_screen: Any = None,
               notify: Any = None) -> dict:
    """File one objection and act on it. -> {id, status, hidden, note} for the person who raised it."""
    from app.services import way_thumbnails as thumbs

    if not reporter:
        raise ObjectionError("sign in to raise an objection")
    if target not in ("way", "thumbnail"):
        raise ObjectionError("object to the Way or to its thumbnail")
    if category not in CATEGORIES:
        raise ObjectionError("choose what is wrong from the list")
    description = (description or "").strip()[:MAX_DESCRIPTION]
    if category == "other" and len(description) < 10:
        raise ObjectionError("describe the problem in a sentence or two")
    way = await _way(pool, submission_id)
    if await pool.fetchval("SELECT count(*) FROM way_objections WHERE reporter = $1 "
                           "AND created_at > now() - interval '1 day'", reporter) >= PER_DAY:
        raise ObjectionError("you have raised many objections today; try again tomorrow")

    thumb = await thumbs.active(pool, way["id"]) if target == "thumbnail" else None
    if target == "thumbnail" and thumb is None:
        raise ObjectionError("this Way has no thumbnail right now")

    locator = webp = sha = None
    if screenshot:
        shot = screenshot_webp(screenshot)
        import hashlib
        sha = hashlib.sha256(shot).hexdigest()
        locator, webp = await _keep_private(shot)

    oid = await pool.fetchval(
        """INSERT INTO way_objections (submission_id, target, thumbnail_id, category, description, reporter,
                                       screenshot, screenshot_locator, screenshot_sha)
           VALUES ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9)
           ON CONFLICT DO NOTHING RETURNING id::text""",
        way["id"], target, thumb["id"] if thumb else None, category, description, reporter, webp, locator, sha)
    if oid is None:
        return {"id": None, "status": "open", "hidden": False,
                "note": "you already raised an objection about this; it is with our team"}

    auto: dict[str, Any] = {"category": category}
    hidden = False
    if target == "thumbnail":
        hidden = await _act_on_thumbnail(pool, way, thumb, category, auto, image_screen=image_screen)
    else:
        hidden = await _act_on_way(pool, way, category, auto, text_screen=text_screen)
    if category in ZERO_TOLERANCE:
        log.error("objection %s: child sexual exploitation reported on Way %s (%s); target hidden pending review",
                  oid, way["id"], target)
    await pool.execute("UPDATE way_objections SET auto = $2::jsonb, status = CASE WHEN $3 THEN 'upheld' ELSE status END, "
                       "decided_by = CASE WHEN $3 THEN 'system:rescreen' ELSE decided_by END, "
                       "decided_at = CASE WHEN $3 THEN now() ELSE decided_at END WHERE id = $1::uuid",
                       oid, auto, bool(auto.get("screen_agreed")))
    try:
        await (notify or notify_team)(pool, {**way, "objection_id": oid, "target": target, "category": category,
                                             "description": description, "auto": auto, "has_screenshot": bool(sha)})
    except Exception:  # noqa: BLE001 -- a failed email never loses the objection; the queue still has it
        log.warning("objection %s: team notification failed", oid)
    return {"id": oid, "status": "upheld" if auto.get("screen_agreed") else "open", "hidden": hidden,
            "note": ("thanks: it is hidden while our team reviews it" if hidden
                     else "thanks: our team will review it")}


async def _act_on_thumbnail(pool: Any, way: dict, thumb: dict, category: str, auto: dict, *,
                            image_screen: Any = None) -> bool:
    from app.services import way_thumbnails as thumbs

    why = ""
    if category in SERIOUS:
        data = await _thumb_bytes(pool, thumb)
        verdict = await (image_screen or thumbs.screen_image)(data) if data else None
        auto["screen"] = verdict.as_dict() if verdict else None
        if verdict is not None and verdict.decision != "clear":
            auto["screen_agreed"] = True
            why = f"the image screen agreed on re-check ({verdict.decision})"
    if not why and category in ZERO_TOLERANCE:
        why = "reported as child sexual exploitation"
    if not why:
        n = await pool.fetchval("SELECT count(DISTINCT reporter) FROM way_objections WHERE thumbnail_id = $1::uuid "
                                "AND status = 'open'", thumb["id"])
        auto["objections"] = int(n or 0)
        if n >= HIDE_THUMBNAIL_AFTER:
            why = f"{n} people objected"
    if not why:
        return False
    await pool.execute("UPDATE way_thumbnails SET status = 'held', reason = $2 WHERE id = $1::uuid AND status = 'ready'",
                       thumb["id"], f"objection: {why}"[:300])
    auto["hid"] = "thumbnail"
    if thumb.get("source") == "generated":
        thumbs.ensure_soon(pool, [way["id"]])           # a new picture, in a different look, while this one waits
    return True


async def _thumb_bytes(pool: Any, thumb: dict) -> Optional[bytes]:
    """The picture as it is served, for the re-check."""
    from app.services import way_thumbnails as thumbs

    if not thumb.get("sha256"):
        return None
    if thumb.get("stored_in") == "db":
        data = await thumbs.served_bytes(pool, thumb["sha256"])
        return bytes(data) if data else None
    url = thumbs.url_for(thumb["sha256"], thumb.get("stored_in"))
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(url)
        return r.content if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


async def _act_on_way(pool: Any, way: dict, category: str, auto: dict, *, text_screen: Any = None) -> bool:
    why = ""
    if category in SERIOUS:
        if text_screen is None:
            from app.economy.content_screen import screen_contribution as text_screen
        verdict = (await text_screen({**(await _way_text(pool, way)), "reported_as": category})).as_dict()
        auto["screen"] = verdict
        flagged = not verdict.get("allowed", True) and "unscreened" not in (verdict.get("categories") or [])
        if flagged:
            auto["screen_agreed"] = True
            why = f"the content screen agreed on re-check: {verdict.get('reason') or 'flagged'}"
    if not why and category in ZERO_TOLERANCE:
        why = "reported as child sexual exploitation"
    if not why:
        n = await pool.fetchval("SELECT count(DISTINCT reporter) FROM way_objections WHERE submission_id = $1::uuid "
                                "AND target = 'way' AND status = 'open'", way["id"])
        auto["objections"] = int(n or 0)
        if n >= HIDE_WAY_AFTER:
            why = f"{n} people objected"
    if not why or way.get("hidden_at"):
        return bool(way.get("hidden_at"))
    await pool.execute("UPDATE goal_submissions SET hidden_at = now(), hidden_reason = $2 WHERE id = $1::uuid "
                       "AND hidden_at IS NULL", way["id"], f"Hidden while our team reviews an objection: {why}"[:400])
    auto["hid"] = "way"
    return True


# ------------------------------------------------------------------------------------------ feeding it back to us

async def is_moderator(pool: Any, subject: Optional[str]) -> bool:
    """Who may read the review queue and decide: KELL_MODERATORS, a comma-separated list of account subjects or
    email addresses. Empty (the default) means nobody -- the queue is closed until someone is named."""
    if not subject:
        return False
    named = {x.strip().lower() for x in (os.environ.get("KELL_MODERATORS") or "").split(",") if x.strip()}
    if not named:
        return False
    if subject.lower() in named:
        return True
    from app.submissions.notify import owner_email
    try:
        email = await owner_email(pool, subject)
    except Exception:  # noqa: BLE001
        return False
    return bool(email) and email.strip().lower() in named


def _team_address() -> Optional[str]:
    from app.config import settings
    return (os.environ.get("KELL_MODERATION_EMAIL") or getattr(settings, "contact_notify_to", None) or "").strip() or None


def _site() -> str:
    return (os.environ.get("KELL_SITE_URL") or "https://www.kell.org.in").rstrip("/")


async def notify_team(pool: Any, info: dict, *, client: Optional[httpx.AsyncClient] = None) -> bool:
    """One plain-text email to kell's moderation address per objection. The reporter's words are in the body only."""
    from app.config import settings
    from app.submissions.notify import RESEND_URL

    key, sender, to = settings.resend_api_key, (os.environ.get("SUBMISSION_NOTIFY_FROM")
                                                or settings.contact_notify_from), _team_address()
    if not (key and sender and to):
        log.info("objection %s: team email not sent (email not configured)", info.get("objection_id"))
        return False
    label = CATEGORIES.get(info["category"], (info["category"], ""))[0]
    auto = info.get("auto") or {}
    urgent = info["category"] in ZERO_TOLERANCE or auto.get("hid")
    subject = (f"{'[URGENT] ' if urgent else ''}Objection: {label} on "
               f"{'the thumbnail of ' if info['target'] == 'thumbnail' else ''}\"{(info.get('goal_name') or '')[:80]}\"")
    lines = [
        f"Way: {info.get('goal_name')}",
        f"Page: {_site()}/way/{info['id']}",
        f"Objected to: {'its thumbnail' if info['target'] == 'thumbnail' else 'the Way itself'}",
        f"Category: {label}",
        f"Screenshot attached: {'yes (in the review queue)' if info.get('has_screenshot') else 'no'}",
        "",
        "What they said:",
        (info.get("description") or "(nothing)")[:MAX_DESCRIPTION],
        "",
        f"Automatic action: {('hid the ' + auto['hid']) if auto.get('hid') else 'none yet'}",
        f"Re-check: {auto.get('screen', {}).get('decision') or auto.get('screen', {}).get('reason') or 'not run'}"
        if auto.get("screen") else "Re-check: not run for this category",
        "",
        f"Objection id: {info['objection_id']}",
        f"Review it: {_site()}/moderation",
    ]
    payload = {"from": sender, "to": [to], "subject": subject[:200], "text": "\n".join(lines)}
    own = client is None
    client = client or httpx.AsyncClient(timeout=10)
    try:
        r = await client.post(RESEND_URL, json=payload, headers={"Authorization": f"Bearer {key}"})
        return 200 <= r.status_code < 300
    except httpx.HTTPError:
        return False
    finally:
        if own:
            await client.aclose()


async def queue(pool: Any, *, status: str = "open", limit: int = 100) -> list[dict]:
    """The review queue: open objections, urgent ones first, then the most-objected-to, then oldest."""
    rows = await pool.fetch(
        """SELECT o.id::text AS id, o.submission_id::text AS submission_id, g.goal_name, o.target, o.category,
                  o.description, o.reporter, o.auto, o.status, o.created_at, o.thumbnail_id::text AS thumbnail_id,
                  (o.screenshot IS NOT NULL OR o.screenshot_locator IS NOT NULL) AS has_screenshot,
                  g.hidden_at IS NOT NULL AS way_hidden,
                  count(*) OVER (PARTITION BY o.submission_id, o.target) AS on_target
           FROM way_objections o JOIN goal_submissions g ON g.id = o.submission_id
           WHERE o.status = $1
           ORDER BY (o.category = 'child_safety') DESC, (o.auto->>'hid' IS NOT NULL) DESC,
                    count(*) OVER (PARTITION BY o.submission_id, o.target) DESC, o.created_at
           LIMIT $2""", status, int(limit))
    out = []
    for r in rows:
        d = dict(r)
        d["created_at"] = d["created_at"].isoformat() if hasattr(d["created_at"], "isoformat") else d["created_at"]
        d["category_label"] = CATEGORIES.get(d["category"], (d["category"], ""))[0]
        out.append(d)
    return out


async def decide(pool: Any, objection_id: str, *, uphold: bool, actor: str, note: str = "") -> dict:
    """A reviewer's decision. Upholding applies the hide if it is not in place; dismissing brings back what was
    hidden for this target, once no other open objection on it remains. Every open objection on the same target
    is decided together, so the queue does not ask twice."""
    from app.services import way_thumbnails as thumbs

    o = await pool.fetchrow("SELECT id::text AS id, submission_id::text AS sid, target, thumbnail_id::text AS tid "
                            "FROM way_objections WHERE id = $1::uuid", objection_id)
    if o is None:
        raise LookupError("no objection with that id")
    status = "upheld" if uphold else "dismissed"
    decided = await pool.fetch(
        """UPDATE way_objections SET status = $4, decided_by = $5, decision_note = $6, decided_at = now()
           WHERE submission_id = $1::uuid AND target = $2 AND (status = 'open' OR id = $3::uuid)
           RETURNING id::text""", o["sid"], o["target"], objection_id, status, actor, (note or "")[:1000])
    if o["target"] == "thumbnail" and o["tid"]:
        if uphold:
            await pool.execute("UPDATE way_thumbnails SET status = 'rejected', webp = NULL, decided_at = now(), "
                               "reason = $2 WHERE id = $1::uuid AND status IN ('ready', 'held')", o["tid"],
                               ("removed after an objection: " + (note or "upheld on review"))[:300])
            thumbs.ensure_soon(pool, [o["sid"]])
        else:
            await pool.execute("UPDATE way_thumbnails SET status = 'ready', reason = NULL WHERE id = $1::uuid "
                               "AND status = 'held' AND reason LIKE 'objection:%'", o["tid"])
    elif o["target"] == "way":
        if uphold:
            await pool.execute("UPDATE goal_submissions SET hidden_at = coalesce(hidden_at, now()), hidden_reason = $2 "
                               "WHERE id = $1::uuid", o["sid"],
                               ("Removed after review of an objection" + (f": {note}" if note else ""))[:400])
        else:
            await pool.execute("UPDATE goal_submissions SET hidden_at = NULL, hidden_reason = NULL "
                               "WHERE id = $1::uuid", o["sid"])
    return {"id": objection_id, "status": status, "decided": len(decided)}
