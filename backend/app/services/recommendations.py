"""Discovery cards for a room (docs/blinkit/slice09spec.md).

The ranking reads ONLY public signals: a Way's declared Goal edges, the Goal hierarchy, whether a
Way is verified, and public popularity as a fallback. It never looks at an uploaded blob, a field,
a chat message or a private display name - the card is a suggestion, not a report on the buyer.

Two anti-popularity-bias rules shape the list:

  * quality per IMPRESSION, not lifetime run count. A Way shown a thousand times with two starts is
    not better than one shown twenty times with five starts.
  * at least one EXPLORATION slot for a cold-start verified Way, so a new good Way can be found at
    all. UCB1 is the bonus: mean + sqrt(2 ln N / n), which shrinks as the new Way is shown.
"""
from __future__ import annotations

import math
import random
from typing import Any, Iterable, Optional

#: How many cards a room shows, and how many of them are reserved for exploration.
DEFAULT_LIMIT = 6
EXPLORATION_SLOTS = 1

#: A Way below this many impressions is "cold start": it gets the exploration bonus, not a ranking it
#: has not earned.
COLD_START_IMPRESSIONS = 20

#: Generic types that match almost everything and shouldn't trigger a "type_chain" badge on their own.
_GENERIC_CHAIN_TYPES = frozenset({"text", "any", "string", ""})


def position_propensity(position: int) -> float:
    """Examination propensity at slot `position` (0-indexed) for IPS debiasing (Slice 29)."""
    return 1.0 / math.log2(max(0, int(position)) + 2.0)


def thompson_score(
    shown: int,
    started: int,
    *,
    verified: bool = False,
    pass_rate: float = 0.0,
    avg_position: float = 0.0,
    rng: Optional[random.Random] = None,
) -> float:
    """Beta-Bernoulli Thompson Sampling with metadata-informed priors & IPS debiasing (Slice 29).

    Handles delayed feedback far more gracefully than deterministic UCB1: posterior sampling
    naturally varies exploration across requests even before conversion logs land.
    """
    shown_n = max(0, int(shown or 0))
    started_n = max(0, min(shown_n, int(started or 0))) if shown_n > 0 else max(0, int(started or 0))
    pr = max(0.0, min(1.0, float(pass_rate or 0.0)))
    # Informed priors: verified services start with higher optimistic mass than unverified ones.
    if verified:
        alpha_0 = 2.0 + 1.5 * pr
        beta_0 = 4.0
    else:
        alpha_0 = 1.0
        beta_0 = 6.0
    # Inverse Propensity Scoring (IPS) weight capped at 2.5x to control variance.
    prop = max(0.4, position_propensity(int(round(avg_position))))
    ips_weight = min(2.5, 1.0 / prop)
    alpha = alpha_0 + started_n * ips_weight
    beta = beta_0 + max(0.0, float(shown_n - started_n))
    gen = rng if rng is not None else random
    return float(gen.betavariate(alpha, beta))


def quality(shown: int, started: int, *, total_shown: int = 0) -> float:
    """Starts per impression, smoothed, with a UCB1 exploration bonus for thin evidence."""
    shown = max(0, int(shown or 0))
    started = max(0, int(started or 0))
    mean = (started + 1) / (shown + 2)             # Laplace-smoothed: no 0/0, no 1/0
    if shown >= COLD_START_IMPRESSIONS or total_shown <= 0:
        return mean
    return mean + math.sqrt(2 * math.log(max(2, total_shown)) / (shown + 1))


def rank(candidates: Iterable[dict[str, Any]], *, limit: int = DEFAULT_LIMIT,
         exploration: int = EXPLORATION_SLOTS,
         allow_repeat_creators: bool = False,
         use_thompson: bool = True,
         seed: Optional[int] = None) -> list[dict[str, Any]]:
    """Order the cards: quality/Thompson Sampling first, ONE per creator, then reserved exploration slot(s).

    The exploration slots are RESERVED, not merely "any leftovers": a cold-start verified Way is picked
    into a marked slot even when an established Way would have out-scored it, which is the only way a
    new Way is ever shown at all. `exploration_slot` says which cards were picked that way, so the
    event log can measure whether the bet paid off.

    Pure, so the rules are testable without a database.
    """
    rows = [dict(c) for c in candidates]
    total_shown = sum(int(r.get("shown", 0) or 0) for r in rows)
    rng = random.Random(seed) if seed is not None else None

    def score(row: dict[str, Any]) -> float:
        base = float(row.get("base_score", 0.0) or 0.0)
        chain_boost = 0.08 if row.get("chain_reason") else 0.0
        if use_thompson:
            ts = thompson_score(
                row.get("shown", 0),
                row.get("started", 0),
                verified=bool(row.get("verified")),
                pass_rate=float(row.get("pass_rate", 0.0) or 0.0),
                avg_position=float(row.get("avg_position", 0.0) or 0.0),
                rng=rng,
            )
            return (0.75 * base + 0.25 * ts + chain_boost) if base > 0.0 else (ts + chain_boost)
        q = quality(row.get("shown", 0), row.get("started", 0), total_shown=total_shown)
        return (0.75 * base + 0.25 * q + chain_boost) if base > 0.0 else (q + chain_boost)

    scored_rows = [(score(r), bool(r.get("verified")), r) for r in rows]
    scored_rows.sort(key=lambda t: (t[0], t[1]), reverse=True)
    rows = [r for _, _, r in scored_rows]
    cold = [r for r in rows if int(r.get("shown", 0) or 0) < COLD_START_IMPRESSIONS and r.get("verified")]
    established = [r for r in rows if r not in cold]

    picked: list[dict[str, Any]] = []
    seen: set[str] = set()

    def take(row: dict[str, Any], *, slot: bool) -> bool:
        creator = str(row.get("creator_user_id") or "")
        if creator and creator in seen:
            return False                                   # at most one card per creator
        picked.append({**row, "exploration_slot": slot})
        if creator:
            seen.add(creator)
        return True

    slots = max(0, min(int(exploration), int(limit)))
    for row in established:
        if len(picked) >= max(0, int(limit) - slots):
            break
        take(row, slot=False)
    for row in cold:
        if len(picked) >= int(limit):
            break
        take(row, slot=True)
    # Not enough of one kind: fill the remainder in rank order, unmarked unless it was already cold.
    for row in rows:
        if len(picked) >= int(limit):
            break
        if any(p["id"] == row["id"] for p in picked):
            continue
        take(row, slot=False)
    # Early marketplace backfill: when fewer than `limit` distinct creators exist, relax the per-creator cap
    # AFTER the diversity pass so the rail still shows `limit` Ways instead of only 1 card.
    if allow_repeat_creators and len(picked) < int(limit):
        picked_ids = {p["id"] for p in picked}
        for row in rows:
            if len(picked) >= int(limit):
                break
            if row["id"] in picked_ids:
                continue
            picked.append({**row, "exploration_slot": False})
            picked_ids.add(row["id"])

    for position, item in enumerate(picked):
        item["position"] = position
    return picked[: int(limit)]


def _uuid(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if text.startswith("run-"):
        text = text[4:]
    return text or None


async def for_room(pool: Any, *, room: dict[str, Any], viewer_sub: str,
                   limit: int = DEFAULT_LIMIT, ads_enabled: bool = False,
                   ad_free: bool = False) -> dict[str, Any]:
    """The cards for one room. Never inspects private data; the caller caps this in time."""
    goal_id = room.get("goal_id") or room.get("achieves_goal_id")
    run_id = _uuid(room.get("way_run_id"))

    # Public signals only. `way_recommendation_events` is the public impression/start record.
    try:
        rows = await pool.fetch(
            """SELECT p.id::text AS id, gs.id::text AS submission_id, p.name, p.display_name, gs.goal_name, p.goal, p.price_paise,
                      p.owner_id AS creator_user_id, p.verification_state,
                      (p.verification_state = 'verified') AS verified,
                      COALESCE(e.shown, 0) AS shown, COALESCE(e.started, 0) AS started
                 FROM procedures p
                 LEFT JOIN LATERAL (
                      SELECT g.id, g.goal_name
                        FROM goal_submissions g
                       WHERE g.parent_procedure_id = p.id AND g.hidden_at IS NULL
                       ORDER BY g.created_at DESC LIMIT 1
                 ) gs ON true
                 LEFT JOIN (
                      SELECT recommended_id,
                             count(*) FILTER (WHERE event_kind = 'shown') AS shown,
                             count(*) FILTER (WHERE event_kind = 'started') AS started
                        FROM way_recommendation_events
                       GROUP BY recommended_id
                 ) e ON e.recommended_id = p.id
                WHERE p.approval_status IN ('approved', 'ai_approved')
                  AND p.visibility = 'public'
                  AND p.owner_id <> $1
                  AND ($2::uuid IS NULL OR p.achieves_goal_id = $2::uuid
                       OR p.achieves_goal_id IN (SELECT child_goal_id FROM goal_hierarchy
                                                  WHERE parent_goal_id = $2::uuid))
                ORDER BY COALESCE(e.started, 0)::float / (COALESCE(e.shown, 0) + 1) DESC,
                         p.created_at DESC
                LIMIT 40""", str(viewer_sub or ""), goal_id)
    except Exception:  # noqa: BLE001 -- a schema without goal_hierarchy falls back to public popularity
        rows = await pool.fetch(
            """SELECT p.id::text AS id, p.name, p.display_name, p.goal, p.price_paise,
                      p.owner_id AS creator_user_id, p.verification_state,
                      (p.verification_state = 'verified') AS verified, 0 AS shown, 0 AS started
                 FROM procedures p
                WHERE p.approval_status IN ('approved', 'ai_approved') AND p.visibility = 'public'
                ORDER BY p.measured_runs DESC NULLS LAST, p.created_at DESC LIMIT 40""")

    candidates = [dict(r) for r in rows or []]

    # Slice 29: Type-directed next-service chaining (strictly PUBLIC signals only: reads the
    # current procedure's declared `output_types` from `procedure_signatures`, never private blobs/fields).
    try:
        proc_id_hint = _uuid(room.get("procedure_id") or room.get("procedure_row_id"))
        if not proc_id_hint and run_id:
            proc_id_hint = await pool.fetchval(
                "SELECT procedure_row_id::text FROM way_runs WHERE id = $1::uuid",
                run_id,
            )
        if proc_id_hint:
            out_types = await pool.fetchval(
                "SELECT output_types FROM procedure_signatures WHERE procedure_row_id = $1::uuid AND yanked_at IS NULL",
                proc_id_hint,
            )
            specific_outs = [
                str(t).strip().lower()
                for t in (out_types or [])
                if str(t).strip().lower() not in _GENERIC_CHAIN_TYPES
            ]
            if specific_outs:
                chain_rows = await pool.fetch(
                    """SELECT p.id::text AS id, ps.submission_id::text AS submission_id,
                              p.name, p.display_name, ps.title AS goal_name, p.goal, p.price_paise,
                              p.owner_id AS creator_user_id, p.verification_state,
                              (p.verification_state = 'verified') AS verified,
                              ps.input_types, ps.pass_rate,
                              COALESCE(e.shown, 0) AS shown, COALESCE(e.started, 0) AS started,
                              COALESCE(e.avg_pos, 0.0) AS avg_position
                         FROM procedure_signatures ps
                         JOIN procedures p ON p.id = ps.procedure_row_id
                         LEFT JOIN (
                              SELECT recommended_id,
                                     count(*) FILTER (WHERE event_kind = 'shown') AS shown,
                                     count(*) FILTER (WHERE event_kind = 'started') AS started,
                                     AVG(COALESCE(position, 0)) FILTER (WHERE event_kind = 'shown') AS avg_pos
                                FROM way_recommendation_events
                               GROUP BY recommended_id
                         ) e ON e.recommended_id = p.id
                        WHERE ps.yanked_at IS NULL
                          AND p.id <> $1::uuid
                          AND p.visibility = 'public'
                          AND p.approval_status IN ('approved', 'ai_approved')
                          AND ps.input_types && $2::text[]
                        ORDER BY ps.verified_runs DESC, ps.updated_at DESC
                        LIMIT 16""",
                    proc_id_hint,
                    specific_outs,
                )
                seen_ids = {str(c.get("id")) for c in candidates}
                for cr in chain_rows or []:
                    d = dict(cr)
                    in_t = [str(x).strip().lower() for x in (d.pop("input_types", None) or [])]
                    overlap = [t for t in specific_outs if t in in_t]
                    if not overlap:
                        continue
                    reason = f"Accepts {overlap[0]} from this run"
                    if str(d.get("id")) in seen_ids:
                        for existing in candidates:
                            if str(existing.get("id")) == str(d.get("id")):
                                existing["chain_reason"] = reason
                                break
                    else:
                        d["chain_reason"] = reason
                        candidates.append(d)
                        seen_ids.add(str(d.get("id")))
    except Exception:  # noqa: BLE001 -- procedure_signatures may not exist in minimal test fakes
        pass

    # Early catalogue fallback: if strict goal + other-creator filtering returned fewer than `limit` Ways
    # (e.g. a narrow Goal or the founder browsing their own platform), backfill with other approved public Ways.
    if len(candidates) < int(limit):
        try:
            more = await pool.fetch(
                """SELECT p.id::text AS id, gs.id::text AS submission_id, p.name, p.display_name, gs.goal_name,
                          p.goal, p.price_paise, p.owner_id AS creator_user_id, p.verification_state,
                          (p.verification_state = 'verified') AS verified, 0 AS shown, 0 AS started
                     FROM goal_submissions gs
                     JOIN procedures p ON p.id = gs.parent_procedure_id
                    WHERE gs.status IN ('approved', 'ai_approved')
                      AND gs.hidden_at IS NULL
                    ORDER BY gs.created_at DESC
                    LIMIT 24""",
            )
            seen_ids = {str(c.get("id")) for c in candidates}
            current_sub = str(room.get("way_submission_id") or "")
            for r in more or []:
                d = dict(r)
                if str(d.get("id")) in seen_ids or (current_sub and str(d.get("submission_id") or "") == current_sub):
                    continue
                candidates.append(d)
                seen_ids.add(str(d.get("id")))
        except Exception:  # noqa: BLE001 -- minimal test fakes without goal_submissions
            pass

    items = rank(candidates, limit=limit, allow_repeat_creators=True)
    creators = await creator_chips(pool, [str(i.get("creator_user_id") or "") for i in items])
    for item in items:
        creator = creators.get(str(item.get("creator_user_id") or ""), {})
        item["creator"] = {"sub": item.get("creator_user_id"),
                           "name": creator.get("name"), "username": creator.get("username"),
                           "avatar_url": creator.get("avatar_url")}
        # Prefer human-written title (display_name -> submission goal_name -> goal) over the internal slug `p.name`.
        # This preserves spaces AND any intentional hyphens the author typed, without ever showing slugified hyphens.
        human_title = (
            (item.pop("display_name", None) or "").strip()
            or (item.pop("goal_name", None) or "").strip()
            or (item.get("goal") or "").strip()
        )
        sub_id = item.pop("submission_id", None)
        item["way_id"] = str(sub_id) if sub_id else str(item.get("id") or "")
        item["title"] = human_title or item.get("name")
        if item.get("chain_reason"):
            item["reason_tag"] = "type_chain"
        else:
            item["reason_tag"] = "goal_sibling" if goal_id else "popular"
        item.pop("shown", None), item.pop("started", None), item.pop("verified", None)
        item.pop("avg_position", None), item.pop("base_score", None)

    sponsored = None
    # Two gates, in two layers: this one keeps a PAID room free of ads even if the ad service is
    # replaced by a fake; served_card repeats it so a caller that skips this function is safe.
    if ads_enabled and not ad_free and not room.get("purchase_id") and not room.get("paid") \
            and room.get("room_type") in (None, "chat"):
        from app.services import ads as ads_service

        sponsored = await ads_service.served_card(pool, room=room, viewer_sub=viewer_sub)
    return {"items": items, "sponsored": sponsored}


async def creator_chips(pool: Any, subs: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Creator metadata for a batch of owner subs -> {sub: {name, username, avatar_url}}."""
    wanted = sorted({s for s in subs if s})
    if not wanted:
        return {}
    try:
        rows = await pool.fetch(
            """SELECT u.external_subject AS sub, u.id::text AS id, u.display_name, cp.username
                 FROM users u LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                WHERE u.external_subject = ANY($1::text[]) OR u.id::text = ANY($1::text[])""", wanted)
    except Exception:  # noqa: BLE001 -- no profiles table: chips are simply absent
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        username = row.get("username") if hasattr(row, "get") else None
        if not username:
            continue
        for key in (row.get("sub"), row.get("id")):
            if key:
                out[str(key)] = {"name": row.get("display_name"),
                                 "username": username,
                                 "avatar_url": f"/v1/contributors/by-username/{username}/avatar"}
    return out


async def file_authors_for_room(pool: Any, *, room_key: str) -> dict[str, dict[str, Any]]:
    """Who uploaded each of a room's files -> {sha256: {sub, name, display_name}}.

    One query on `room_blobs` for the room the page is opening, so `/open` can draw a per-file
    creator chip without a second round trip. Display fields only.
    """
    try:
        rows = await pool.fetch(
            """SELECT b.sha256 AS digest, b.created_by, b.display_name,
                      (SELECT u.display_name FROM users u
                        WHERE u.external_subject = b.created_by OR u.id::text = b.created_by
                        LIMIT 1) AS name
                 FROM room_blobs b WHERE b.room_key = $1""", str(room_key))
    except Exception:  # noqa: BLE001 -- no blobs table: no chips
        return {}
    return {row["digest"]: {"sub": row["created_by"], "name": row["name"],
                            "display_name": row["display_name"]} for row in rows or []}


async def file_attribution(pool: Any, *, room_id: str, digests: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Who made each uploaded blob, for `/open` and RunFilePanel -> {digest: {...}}.

    `room_blobs.created_by` is the uploader; a child Way's creator is the blob's originating
    `procedures.owner_id`. Public fields only: no field values, no chat.
    """
    wanted = [d for d in digests if d]
    if not wanted:
        return {}
    try:
        rows = await pool.fetch(
            """SELECT b.sha256 AS digest, b.created_by, b.display_name,
                      (SELECT u.display_name FROM users u
                        WHERE u.external_subject = b.created_by OR u.id::text = b.created_by LIMIT 1) AS name
                 FROM room_blobs b
                WHERE b.room_key = $1::uuid AND b.sha256 = ANY($2::text[])""", str(room_id), wanted)
    except Exception:  # noqa: BLE001
        return {}
    return {row["digest"]: {"sub": row["created_by"], "name": row["name"],
                            "display_name": row["display_name"]} for row in rows or []}


async def record_event(pool: Any, *, event_kind: str, viewer_sub: str,
                       recommended_id: Optional[str] = None, source_room_id: Optional[str] = None,
                       source_goal_id: Optional[str] = None, creator_user_id: Optional[str] = None,
                       reason_tag: str = "", position: int = 0,
                       exploration_slot: bool = False, surface: str = "room_rail") -> None:
    """Record shown / clicked / started / reused / dismissed with slot & surface for Thompson Sampling + IPS."""
    if event_kind not in ("shown", "clicked", "started", "reused", "dismissed"):
        raise ValueError("event_kind must be shown, clicked, started, reused, or dismissed")
    clean_surface = surface if surface in ("room_rail", "studio_step_reuse") else "room_rail"
    try:
        await pool.execute(
            """INSERT INTO way_recommendation_events
                 (source_room_id, source_goal_id, recommended_id, creator_user_id, reason_tag, position,
                  exploration_slot, viewer_sub, event_kind, surface)
               VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9, $10)""",
            _uuid(source_room_id), source_goal_id, recommended_id, creator_user_id, (reason_tag or "")[:60],
            max(0, int(position)), bool(exploration_slot), str(viewer_sub or ""), event_kind, clean_surface)
    except Exception:  # noqa: BLE001 -- fallback when migration 282 has not added `surface` yet
        await pool.execute(
            """INSERT INTO way_recommendation_events
                 (source_room_id, source_goal_id, recommended_id, creator_user_id, reason_tag, position,
                  exploration_slot, viewer_sub, event_kind)
               VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9)""",
            _uuid(source_room_id), source_goal_id, recommended_id, creator_user_id, (reason_tag or "")[:60],
            max(0, int(position)), bool(exploration_slot), str(viewer_sub or ""), event_kind)
