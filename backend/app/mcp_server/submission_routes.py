"""Goal submission over HTTP (docs/goal_submission.md). Signed-in callers only; everyone sees and changes only their own.

    POST /v1/goals/submissions/preview          {goal, description, steps}  -> the mode it will be filed under
    POST /v1/goals/submissions/refine           {goal, description, steps, mode, instruction?}  -> the same Way rewritten
                                                (improve | specialize | abstract), shown and not stored
    POST /v1/goals/submissions                  {goal, description, steps}  -> stored and reviewed, step by step
    GET  /v1/goals/submissions                  -> the caller's submissions
    GET  /v1/goals/submissions/{id}             -> one, with each step's state and the reason for a rejection
    GET  /v1/goals/submissions/{id}/reviews     -> public: ratings and comments, newest first
    POST /v1/goals/submissions/{id}/thumbnail   {image_b64}  -> your own thumbnail, screened (ready | held | refused)
    DELETE /v1/goals/submissions/{id}/thumbnail -> back to the generated one
    POST /v1/goals/submissions/{id}/thumbnail/regenerate  -> a new generated look (a few a day)
    GET  /v1/ways/thumbnails/{sha256}.webp      -> public: a ready thumbnail kept in the database
    GET  /v1/goals/objections/categories        -> public: the standard objection categories
    POST /v1/goals/submissions/{id}/objections  {target, category, description, screenshot_b64?}  -> an objection
    GET  /v1/goals/objections                   -> moderators (KELL_MODERATORS): the review queue + held uploads
    GET  /v1/goals/objections/{id}/screenshot   -> moderators: the private screenshot
    POST /v1/goals/objections/{id}              {uphold, note}  -> moderators: decide
    GET  /v1/goals/thumbnails/{id}/image        -> moderators: a held upload
    POST /v1/goals/thumbnails/{id}              {approve, reason}  -> moderators: decide on a held upload
    POST /v1/goals/submissions/{id}/reviews     {rating, body}  -> your review (edits your earlier one)
    POST /v1/goals/submissions/{id}/suggestions {body}  -> an improvement suggestion, emailed to the Way's creator
    GET  /v1/goals/submissions/{id}/suggestions -> the creator's own suggestions
    POST /v1/goals/submissions/{id}/steps/{n}   {kind, description | prompt, locator}  -> fix step n, reviewed again
    POST /v1/goals/submissions/{id}/steps       {steps: [{order, ...}]}  -> fix several steps, reviewed together
    POST /v1/goals/submissions/{id}/rewrite     {instruction}  -> kell's rewrite of the steps, a proposal (nothing stored)
    POST /v1/goals/submissions/{id}/runs        {input}  -> run the approved Way; it pauses at a human step
    GET  /v1/goals/runs                         ?all=1  -> the caller's runs, newest first (open ones unless all=1)
    GET  /v1/goals/runs/{run_id}
    POST /v1/goals/runs/{run_id}/done           {note, files?}  -> the person did the step the run waits on, or answered
                                                the question a step asked (the step runs again with it); it continues
    POST /v1/goals/runs/{run_id}/add            {text, files?}  -> add anything to a running run
    GET  /v1/goals/runs/{run_id}/added/{name}   -> a file the person added, back to them
    POST /v1/goals/runs/{run_id}/cancel         -> stop the run
    GET  /v1/goals/runs/{run_id}/artifacts/{name}  -> one file this run produced, as a download
    GET  /v1/goals/runs/{run_id}/artifacts.zip     -> all of them, as one archive

All the work is in app/submissions/api.py, shared with the MCP tools and the CLI.
"""
from __future__ import annotations

from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from app.mcp_server.room_routes import _error, _json, cors_headers


def register(server: Any, gate: Any, pool_getter: Callable[[], Any]) -> None:
    from app.submissions import api

    async def _begin(request: Request) -> tuple[Any, Any, Any]:
        """-> (subject, pool, None) or (None, None, error response)."""
        if request.method == "OPTIONS":
            return None, None, Response(status_code=204, headers=cors_headers(request))
        subject, refusal = await gate.subject(request)
        if refusal is not None:
            return None, None, _error(request, refusal[0], refusal[1])
        pool = pool_getter()
        if pool is None:
            return None, None, _error(request, "the server is starting; retry shortly", 503)
        return subject, pool, None

    async def _body(request: Request) -> dict:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, dict) else {}

    async def _answer(request: Request, call: Any) -> Response:
        try:
            return _json(request, await call)
        except api.ERRORS as exc:
            status = 404 if isinstance(exc, LookupError) else 400
            return _error(request, str(exc).strip("'\""), status)

    @server.custom_route("/v1/goals/submissions/preview", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_preview(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            return _json(request, api.preview(await _body(request)))
        except api.ERRORS as exc:
            return _error(request, str(exc), 400)

    @server.custom_route("/v1/goals/submissions/refine", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_refine(request: Request) -> Response:
        # Before the `{submission_id}` route below, or "refine" would be read as an id.
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        mode = str(body.pop("mode", "") or "")
        instruction = str(body.pop("instruction", "") or "")
        return await _answer(request, api.refine(pool, subject, body, mode=mode, instruction=instruction))

    @server.custom_route("/v1/goals/submissions/match-steps", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_match_steps(request: Request) -> Response:
        """Slice 29: 4-stage hybrid + cross-encoder + Thompson Sampling step-reuse matcher."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        from app.submissions import step_library

        body = await _body(request)
        title = str(body.get("title") or body.get("goal_name") or "")
        description = str(body.get("description") or "")
        steps = body.get("steps") if isinstance(body.get("steps"), list) else []
        exclude_id = body.get("exclude_submission_id")
        # Slice 33 P0-3: Live typing debounces default to fast lexical BM25/trigram (0 embed + 0 Voyage rerank);
        # pass `use_dense=True` for explicit deep semantic matching.
        use_dense = bool(body.get("use_dense"))
        embedder = None
        if use_dense:
            try:
                from app.services.embeddings import Embedder

                embedder = Embedder()
            except Exception:  # noqa: BLE001 -- graceful degradation when no embedding key configured
                embedder = None
        return await _answer(
            request,
            step_library.match_steps(
                pool,
                title=title,
                description=description,
                steps=steps,
                exclude_submission_id=str(exclude_id) if exclude_id else None,
                embedder=embedder,
                use_rerank=use_dense,
            ),
        )

    @server.custom_route("/v1/goals/submissions/reuse-events", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_reuse_events(request: Request) -> Response:
        """Slice 29: record studio_step_reuse bandit telemetry (`shown`, `reused`, `dismissed`)."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        from app.services import recommendations as rec_svc

        body = await _body(request)
        event_kind = str(body.get("event_kind") or "").strip().lower()
        if event_kind not in ("shown", "reused", "dismissed"):
            return _error(request, "event_kind must be shown, reused, or dismissed", 422)
        recommended_id = str(body.get("recommended_id") or body.get("procedure_row_id") or "").strip() or None
        creator_user_id = str(body.get("creator_user_id") or "").strip() or None
        reason_tag = str(body.get("reason_tag") or "step_reuse")[:60]
        position = int(body.get("position") or 0)
        exploration_slot = bool(body.get("exploration_slot"))
        try:
            await rec_svc.record_event(
                pool,
                event_kind=event_kind,
                viewer_sub=str(subject or ""),
                recommended_id=recommended_id,
                creator_user_id=creator_user_id,
                reason_tag=reason_tag,
                position=position,
                exploration_slot=exploration_slot,
                surface="studio_step_reuse",
            )
        except Exception:  # noqa: BLE001 -- telemetry must never fail authoring
            pass
        return _json(request, {"ok": True})

    @server.custom_route("/v1/goals/submissions", methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
    async def submissions(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        if request.method == "GET":
            return _json(request, {"submissions": await api.mine(pool, subject)})
        return await _answer(request, api.submit(pool, subject, await _body(request)))

    @server.custom_route("/v1/goals/submissions/public", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def submissions_public(request: Request) -> Response:
        """The published-Ways catalogue. PUBLIC: the homepage and task search read it without an account.

        Registered BEFORE `/{submission_id}` or "public" would be read as an id. Only approved Ways;
        the owner, the reviewer and the internal goal ids are never in the projection.
        """
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        q = str(request.query_params.get("q") or "")[:200]
        goal_id = (request.query_params.get("goal_id") or "").strip()[:64]     # an invalid id is ignored downstream
        try:
            limit = int(request.query_params.get("limit") or 12)
        except ValueError:
            limit = 12
        try:
            offset = int(request.query_params.get("offset") or 0)
        except ValueError:
            offset = 0
        cursor = (request.query_params.get("cursor") or "").strip()[:256] or None
        limit = max(1, min(limit, 50))
        offset = max(0, min(offset, 10_000))
        # Fetch one extra row to answer `has_more` without a second count query; the extra row is
        # never returned. A client can then stop cleanly instead of asking for one empty page.
        rows = await api.list_public(pool, q=q, goal_id=goal_id, limit=limit + 1, offset=offset, cursor=cursor)
        ways = rows[:limit]
        from app.submissions.feed_projection import encode_keyset_cursor
        next_cursor = (
            encode_keyset_cursor(ways[-1]["created_at"], ways[-1]["id"])
            if len(rows) > limit and ways and ways[-1].get("created_at")
            else None
        )
        resp = _json(request, {"ways": ways, "has_more": len(rows) > limit,
                               "next_offset": offset + len(ways),
                               "next_cursor": next_cursor})
        resp.headers["Cache-Control"] = "public, max-age=15, stale-while-revalidate=60"
        return resp

    @server.custom_route("/v1/goals/submissions/social-batch", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submissions_social_batch(request: Request) -> Response:
        """Slice 30: Batched signed-in viewer overlay (`liked`, `reposted`, `saved`, `hidden`) for <=50 Ways."""
        from app.services import way_social

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        body = await _body(request)
        raw_ids = body.get("way_ids")
        if not isinstance(raw_ids, list):
            return _error(request, "way_ids must be a list", 400)
        way_ids = [str(x).strip() for x in raw_ids[:50] if str(x).strip()]
        viewer_sub = None
        if request.headers.get("authorization"):
            subj, refusal = await gate.subject(request)
            if refusal is None and subj:
                viewer_sub = subj
        viewer_by_id = await way_social.batch_viewer_state(pool, way_ids, viewer_user_id=viewer_sub)
        return _json(request, {"viewer_by_id": viewer_by_id})

    @server.custom_route("/v1/goals/public/{goal_id}", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def goal_public_detail(request: Request) -> Response:
        """Public canonical Goal detail + its `abstracts` (broader parent) and `specializes` (narrower child) Goals.

        Accepts a canonical `goals.id` UUID, or a `goal_submissions.id` / `procedures.id` UUID (resolved to its Goal).
        """
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        raw_id = (request.path_params.get("goal_id") or "").strip()
        try:
            import uuid as _uuid
            clean_id = str(_uuid.UUID(raw_id))
        except ValueError:
            return _error(request, "invalid goal id", 400)

        # Resolve either direct goals.id, goal_submissions.id -> goal_id, or procedures.id -> achieves_goal_id
        goal_row = await pool.fetchrow(
            """SELECT id::text AS id, canonical_name, COALESCE(description, objective, '') AS description,
                      COALESCE(aliases, ARRAY[]::text[]) AS aliases
                 FROM goals
                WHERE id = $1::uuid AND t_invalid IS NULL
                LIMIT 1""",
            clean_id,
        )
        if goal_row is None:
            goal_row = await pool.fetchrow(
                """SELECT g.id::text AS id, g.canonical_name, COALESCE(g.description, g.objective, '') AS description,
                          COALESCE(g.aliases, ARRAY[]::text[]) AS aliases
                     FROM goal_submissions s
                     LEFT JOIN procedures p ON p.id = s.parent_procedure_id
                     JOIN goals g ON g.id = COALESCE(s.goal_id, p.achieves_goal_id)
                    WHERE (s.id = $1::uuid OR s.parent_procedure_id = $1::uuid)
                      AND g.t_invalid IS NULL
                    LIMIT 1""",
                clean_id,
            )
        if goal_row is None:
            goal_row = await pool.fetchrow(
                """SELECT g.id::text AS id, g.canonical_name, COALESCE(g.description, g.objective, '') AS description,
                          COALESCE(g.aliases, ARRAY[]::text[]) AS aliases
                     FROM procedures p
                     JOIN goals g ON g.id = p.achieves_goal_id
                    WHERE p.id = $1::uuid AND g.t_invalid IS NULL
                    LIMIT 1""",
                clean_id,
            )
        if goal_row is None:
            return _json(request, {"goal": None, "specializes": [], "abstracts": []})

        gid = str(goal_row["id"])
        proc_count = await pool.fetchval(
            """SELECT count(DISTINCT s.id)
                 FROM goal_submissions s
                 LEFT JOIN procedures p ON p.id = s.parent_procedure_id
                WHERE s.status IN ('approved', 'ai_approved')
                  AND s.hidden_at IS NULL
                  AND (s.goal_id = $1::uuid OR p.achieves_goal_id = $1::uuid)""",
            gid,
        )

        # Narrower / child Goals that specialize THIS goal (r.abstract_goal_id = gid -> r.specific_goal_id)
        spec_rows = await pool.fetch(
            """SELECT sg.id::text AS id, sg.canonical_name,
                      COALESCE(sg.description, sg.objective, '') AS description,
                      r.status, COALESCE(r.confidence, 0.0) AS confidence,
                      (SELECT count(DISTINCT s.id)
                         FROM goal_submissions s
                         LEFT JOIN procedures p ON p.id = s.parent_procedure_id
                        WHERE s.status IN ('approved', 'ai_approved') AND s.hidden_at IS NULL
                          AND (s.goal_id = sg.id OR p.achieves_goal_id = sg.id)) AS procedure_count
                 FROM goal_relations r
                 JOIN goals sg ON sg.id = r.specific_goal_id
                WHERE r.abstract_goal_id = $1::uuid
                  AND sg.t_invalid IS NULL
                  AND r.status IN ('accepted', 'proposed')
                ORDER BY (r.status = 'accepted') DESC, procedure_count DESC, confidence DESC
                LIMIT 12""",
            gid,
        )
        # Broader / parent Goals that THIS goal specializes (r.specific_goal_id = gid -> r.abstract_goal_id)
        abs_rows = await pool.fetch(
            """SELECT ag.id::text AS id, ag.canonical_name,
                      COALESCE(ag.description, ag.objective, '') AS description,
                      r.status, COALESCE(r.confidence, 0.0) AS confidence,
                      (SELECT count(DISTINCT s.id)
                         FROM goal_submissions s
                         LEFT JOIN procedures p ON p.id = s.parent_procedure_id
                        WHERE s.status IN ('approved', 'ai_approved') AND s.hidden_at IS NULL
                          AND (s.goal_id = ag.id OR p.achieves_goal_id = ag.id)) AS procedure_count
                 FROM goal_relations r
                 JOIN goals ag ON ag.id = r.abstract_goal_id
                WHERE r.specific_goal_id = $1::uuid
                  AND ag.t_invalid IS NULL
                  AND r.status IN ('accepted', 'proposed')
                ORDER BY (r.status = 'accepted') DESC, procedure_count DESC, confidence DESC
                LIMIT 12""",
            gid,
        )

        def _rel(r: Any) -> dict:
            return {
                "id": str(r["id"]),
                "canonical_name": str(r["canonical_name"]),
                "description": str(r["description"] or ""),
                "status": str(r["status"] or "proposed"),
                "confidence": float(r["confidence"] or 0.0),
                "procedure_count": int(r["procedure_count"] or 0),
            }

        resp = _json(
            request,
            {
                "goal": {
                    "id": gid,
                    "canonical_name": str(goal_row["canonical_name"]),
                    "description": str(goal_row["description"] or ""),
                    "aliases": list(goal_row["aliases"] or []),
                    "procedure_count": int(proc_count or 0),
                },
                "specializes": [_rel(r) for r in spec_rows],
                "abstracts": [_rel(r) for r in abs_rows],
            },
        )
        resp.headers["Cache-Control"] = "public, max-age=15, stale-while-revalidate=60"
        return resp

    @server.custom_route("/v1/goals/submissions/{submission_id}", methods=["GET", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
    async def submission_get(request: Request) -> Response:
        # PUBLIC GET. A Way page is a sales page, so GET is readable without an account (docs/procedure_outputs.md).
        # PATCH updates safe listing metadata; DELETE soft-deletes (withdraws) the procedure while keeping Goals & edges intact.
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        if request.method == "DELETE":
            subject, pool, err = await _begin(request)
            if err is not None:
                return err
            from app.submissions import store as _store
            return await _answer(request, _store.withdraw(pool, request.path_params["submission_id"], subject))
        if request.method == "PATCH":
            subject, pool, err = await _begin(request)
            if err is not None:
                return err
            body = await _body(request)
            from app.submissions import store as _store
            description = body["description"] if "description" in body else None
            hidden = bool(body["hidden"]) if "hidden" in body and body["hidden"] is not None else None
            return await _answer(
                request,
                _store.update_listing(
                    pool,
                    request.path_params["submission_id"],
                    subject,
                    description=description,
                    hidden=hidden,
                ),
            )
        viewer, refusal = await gate.optional_subject(request)
        if refusal is not None:
            return _error(request, refusal[0], refusal[1])
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        submission_id = request.path_params["submission_id"]
        try:
            found = await api.get_public(pool, viewer, submission_id)
        except LookupError:
            found = None
        except ValueError:
            # A malformed id is a 404 to a reader, not a 500: there is no such Way, whoever asked.
            found = None
        if found is None:
            return _error(request, "no such Way", 404)
        return _json(request, found)

    # ---- the Way's thumbnail (app/services/way_thumbnails.py). The author only; every upload is screened.
    THUMB_BODY_MAX = 7 * 1024 * 1024 + 512 * 1024      # a 5 MB image as base64 in JSON, with room for the wrapper

    @server.custom_route("/v1/goals/submissions/{submission_id}/thumbnail", methods=["POST", "DELETE", "OPTIONS"],
                         include_in_schema=False)
    async def submission_thumbnail(request: Request) -> Response:
        """POST {image_b64} -> the author's own picture (screened; ready, held or refused with the reason).
        DELETE -> back to the generated picture."""
        import base64
        import binascii

        from app.services import way_thumbnails as thumbs

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        sid = request.path_params["submission_id"]
        try:
            if request.method == "DELETE":
                return _json(request, await thumbs.remove_custom(pool, subject, sid))
            raw = await request.body()
            if len(raw) > THUMB_BODY_MAX:
                return _error(request, "the image is over 5 MB", 413)
            try:
                import json as _json_mod
                body = _json_mod.loads(raw or b"{}")
                b64 = str(body.get("image_b64") or "") if isinstance(body, dict) else ""
                if b64.startswith("data:"):
                    b64 = b64.split(",", 1)[-1]
                data = base64.b64decode(b64, validate=True)
            except (ValueError, binascii.Error):
                return _error(request, "send {image_b64}: the image as base64", 400)
            if not data:
                return _error(request, "send {image_b64}: the image as base64", 400)
            out = await thumbs.upload(pool, subject, sid, data)
            out.update(await thumbs.view(pool, sid, owner=True))
            return _json(request, out)
        except LookupError as exc:
            return _error(request, str(exc), 404)
        except thumbs.ThumbnailError as exc:
            return _error(request, str(exc), 400)

    @server.custom_route("/v1/goals/submissions/{submission_id}/thumbnail/regenerate", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_thumbnail_regenerate(request: Request) -> Response:
        """A new generated look for the author's Way (a different style or palette), a few times a day."""
        from app.services import way_thumbnails as thumbs

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        sid = request.path_params["submission_id"]
        try:
            out = await thumbs.regenerate(pool, subject, sid)
            out.update(await thumbs.view(pool, sid, owner=True))
            return _json(request, out)
        except LookupError as exc:
            return _error(request, str(exc), 404)
        except thumbs.ThumbnailError as exc:
            return _error(request, str(exc), 400)

    @server.custom_route("/v1/goals/submissions/{submission_id}/thumbnail/suggestions",
                         methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
    async def submission_thumbnail_suggestions(request: Request) -> Response:
        """A buyer's private thumbnail suggestion. GET: the creator's pending ones. POST {image_b64, note?}."""
        import base64
        import binascii
        import json as _json_mod

        from app.services import way_thumbnail_suggestions as suggestions
        from app.services import way_thumbnails as thumbs

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        sid = request.path_params["submission_id"]
        try:
            if request.method == "GET":
                return _json(request, {"suggestions": await suggestions.for_creator(
                    pool, submission_id=sid, owner_id=subject)})
            raw = await request.body()
            if len(raw) > THUMB_BODY_MAX:
                return _error(request, "the image is over 5 MB", 413)
            try:
                body = _json_mod.loads(raw or b"{}")
                b64 = str(body.get("image_b64") or "") if isinstance(body, dict) else ""
                if b64.startswith("data:"):
                    b64 = b64.split(",", 1)[-1]
                data = base64.b64decode(b64, validate=True)
            except (ValueError, binascii.Error):
                return _error(request, "send {image_b64}: the image as base64", 400)
            if not data:
                return _error(request, "send {image_b64}: the image as base64", 400)
            note = str(body.get("note") or "") if isinstance(body, dict) else ""
            return _json(request, await suggestions.add(
                pool, submission_id=sid, author_user_id=subject, data=data, note=note))
        except LookupError as exc:
            return _error(request, str(exc), 404)
        except (suggestions.ThumbnailSuggestionError, thumbs.ThumbnailError) as exc:
            return _error(request, str(exc), 400)

    @server.custom_route("/v1/goals/thumbnail-suggestions/{suggestion_id}",
                         methods=["POST", "OPTIONS"], include_in_schema=False)
    async def thumbnail_suggestion_decide(request: Request) -> Response:
        """The Way's creator accepts or dismisses one suggestion. {accept: true|false}."""
        import json as _json_mod

        from app.services import way_thumbnail_suggestions as suggestions
        from app.services import way_thumbnails as thumbs

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            body = _json_mod.loads(await request.body() or b"{}")
            accept = bool(body.get("accept")) if isinstance(body, dict) else False
            return _json(request, await suggestions.decide(
                pool, suggestion_id=request.path_params["suggestion_id"], owner_id=subject, accept=accept))
        except LookupError as exc:
            return _error(request, str(exc), 404)
        except (suggestions.ThumbnailSuggestionError, thumbs.ThumbnailError) as exc:
            return _error(request, str(exc), 400)

    # ---- objections to a Way or its thumbnail (app/services/way_objections.py), and the team's review queue.
    OBJECTION_BODY_MAX = 11 * 1024 * 1024 + 512 * 1024    # an 8 MB screenshot as base64 in JSON, with room to spare

    @server.custom_route("/v1/goals/objections/categories", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def objection_categories(request: Request) -> Response:
        """PUBLIC. The standard categories, so the dialog and the server never disagree on the list."""
        from app.services import way_objections

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        return _json(request, {"categories": way_objections.categories()})

    @server.custom_route("/v1/goals/submissions/{submission_id}/objections", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_objection(request: Request) -> Response:
        """{target: way|thumbnail, category, description, screenshot_b64?} -> filed, re-checked, maybe hidden."""
        import base64
        import binascii
        import json as _json_mod

        from app.services import way_objections

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        raw = await request.body()
        if len(raw) > OBJECTION_BODY_MAX:
            return _error(request, "the screenshot is over 8 MB", 413)
        try:
            body = _json_mod.loads(raw or b"{}")
        except ValueError:
            return _error(request, "send JSON", 400)
        if not isinstance(body, dict):
            return _error(request, "send JSON", 400)
        shot = None
        b64 = str(body.get("screenshot_b64") or "")
        if b64:
            try:
                shot = base64.b64decode(b64.split(",", 1)[-1] if b64.startswith("data:") else b64, validate=True)
            except (ValueError, binascii.Error):
                return _error(request, "the screenshot was not valid base64", 400)
        try:
            return _json(request, await way_objections.file(
                pool, subject, request.path_params["submission_id"], target=str(body.get("target") or ""),
                category=str(body.get("category") or ""), description=str(body.get("description") or ""),
                screenshot=shot))
        except LookupError as exc:
            return _error(request, str(exc), 404)
        except way_objections.ObjectionError as exc:
            return _error(request, str(exc), 400)
        except ValueError:
            return _error(request, "no published Way with that id", 404)

    async def _moderator(request: Request) -> tuple[Any, Any, Any]:
        from app.services import way_objections

        subject, pool, early = await _begin(request)
        if early is not None:
            return None, None, early
        if not await way_objections.is_moderator(pool, subject):
            return None, None, _error(request, "only kell's moderators can read the review queue", 403)
        return subject, pool, None

    @server.custom_route("/v1/goals/objections", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def objection_queue(request: Request) -> Response:
        """Moderators: open objections (urgent first) and uploads held by the image screen."""
        from app.services import way_objections, way_thumbnails

        subject, pool, early = await _moderator(request)
        if early is not None:
            return early
        status = str(request.query_params.get("status") or "open")
        if status not in ("open", "upheld", "dismissed"):
            status = "open"
        return _json(request, {"objections": await way_objections.queue(pool, status=status),
                               "held_thumbnails": await way_thumbnails.held(pool) if status == "open" else []})

    @server.custom_route("/v1/goals/objections/{objection_id}/screenshot", methods=["GET", "OPTIONS"],
                         include_in_schema=False)
    async def objection_screenshot(request: Request) -> Response:
        from app.services import way_objections

        subject, pool, early = await _moderator(request)
        if early is not None:
            return early
        try:
            data = await way_objections.screenshot_bytes(pool, request.path_params["objection_id"])
        except ValueError:
            data = None
        if not data:
            return _error(request, "no screenshot", 404)
        return Response(data, media_type="image/webp", headers={**cors_headers(request), "Cache-Control": "no-store",
                                                                "X-Content-Type-Options": "nosniff"})

    @server.custom_route("/v1/goals/objections/{objection_id}", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def objection_decide(request: Request) -> Response:
        """{uphold: bool, note} -> the decision, applied to every open objection on the same target."""
        from app.services import way_objections

        subject, pool, early = await _moderator(request)
        if early is not None:
            return early
        body = await _body(request)
        if not isinstance(body.get("uphold"), bool):
            return _error(request, "send {uphold: true|false, note}", 400)
        try:
            return _json(request, await way_objections.decide(pool, request.path_params["objection_id"],
                                                              uphold=body["uphold"], actor=subject,
                                                              note=str(body.get("note") or "")))
        except (LookupError, ValueError):
            return _error(request, "no objection with that id", 404)

    @server.custom_route("/v1/goals/thumbnails/{thumb_id}/image", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def held_thumbnail_image(request: Request) -> Response:
        """Moderators: a held upload, to decide on it. Never public."""
        from app.services import way_thumbnails

        subject, pool, early = await _moderator(request)
        if early is not None:
            return early
        try:
            data = await way_thumbnails.held_image(pool, request.path_params["thumb_id"])
        except ValueError:
            data = None
        if not data:
            return _error(request, "no held thumbnail with that id", 404)
        return Response(bytes(data), media_type="image/webp",
                        headers={**cors_headers(request), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @server.custom_route("/v1/goals/thumbnails/{thumb_id}", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def held_thumbnail_decide(request: Request) -> Response:
        """Moderators: {approve: bool, reason} on a held upload."""
        from app.services import way_thumbnails

        subject, pool, early = await _moderator(request)
        if early is not None:
            return early
        body = await _body(request)
        if not isinstance(body.get("approve"), bool):
            return _error(request, "send {approve: true|false, reason}", 400)
        try:
            return _json(request, await way_thumbnails.decide(pool, request.path_params["thumb_id"],
                                                              approve=body["approve"], actor=subject,
                                                              reason=str(body.get("reason") or "")))
        except (LookupError, ValueError):
            return _error(request, "no held thumbnail with that id", 404)

    @server.custom_route("/v1/ways/thumbnails/{name}", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def way_thumbnail_file(request: Request) -> Response:
        """PUBLIC. A ready thumbnail kept in the database (no public bucket configured). Content-addressed, so it is
        cached for a year; only a READY thumbnail is ever served (way_thumbnails.served_bytes)."""
        from app.services import way_thumbnails as thumbs

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        name = request.path_params["name"]
        data = await thumbs.served_bytes(pool, name[:-5] if name.endswith(".webp") else "")
        if not data:
            return Response(status_code=404, headers=cors_headers(request))
        return Response(bytes(data), media_type="image/webp", headers={
            **cors_headers(request), "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})

    @server.custom_route("/v1/goals/submissions/{submission_id}/reviews", methods=["GET", "POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_reviews(request: Request) -> Response:
        """Reviews on a Way. GET is public (a buyer reads them before paying); POST needs a person.

        Opinion lives here and measurement lives in the evidence panel: a rating never changes a
        success rate, and this endpoint never returns one.
        """
        from app.services import way_reviews

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        submission_id = request.path_params["submission_id"]
        if request.method == "GET":
            try:
                limit = int(request.query_params.get("limit") or 50)
            except ValueError:
                limit = 50
            try:
                return _json(request, await way_reviews.list_for(pool, submission_id, limit=limit))
            except ValueError:
                return _error(request, "no such Way", 404)
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        try:
            review = await way_reviews.upsert(
                pool, submission_id=submission_id, author_user_id=subject,
                rating=body.get("rating"), body=body.get("body"),
                procedure_row_id=(str(body.get("procedure_row_id")) if body.get("procedure_row_id") else None),
                source="website")
        except LookupError:
            return _error(request, "no such Way", 404)
        except way_reviews.ReviewError as exc:
            return _error(request, str(exc), 400)
        return _json(request, {"review": review}, 201)

    @server.custom_route("/v1/goals/submissions/{submission_id}/social", methods=["GET", "OPTIONS"],
                         include_in_schema=False)
    async def submission_social(request: Request) -> Response:
        """Likes, reposts, saves, comments & viewer state on a Way. Public GET with optional Bearer auth."""
        from app.services import way_social

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        pool = pool_getter()
        if pool is None:
            return _error(request, "the server is starting; retry shortly", 503)
        viewer_sub = None
        if request.headers.get("authorization"):
            subj, refusal = await gate.subject(request)
            if refusal is None and subj:
                viewer_sub = subj
        submission_id = request.path_params["submission_id"]
        try:
            limit = int(request.query_params.get("limit") or 50)
        except ValueError:
            limit = 50
        try:
            data = await way_social.get_social(pool, submission_id, viewer_user_id=viewer_sub, limit=limit)
        except LookupError:
            return _error(request, "no such Way", 404)
        return _json(request, data)

    @server.custom_route("/v1/goals/submissions/{submission_id}/reactions", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_reactions(request: Request) -> Response:
        """Toggle or set a like, repost, save, or hide reaction on a Way."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        submission_id = request.path_params["submission_id"]
        body = await _body(request)
        active_val = body.get("active")
        active = bool(active_val) if isinstance(active_val, bool) else None
        try:
            res = await way_social.set_reaction(
                pool, submission_id=submission_id, user_id=subject,
                kind=body.get("kind"), active=active, source="website")
        except LookupError:
            return _error(request, "no such Way", 404)
        except way_social.SocialError as exc:
            return _error(request, str(exc), 400)
        return _json(request, res)

    @server.custom_route("/v1/goals/submissions/{submission_id}/comments", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_comments(request: Request) -> Response:
        """Post a comment or reply on a Way (supports multiple comments per user)."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        submission_id = request.path_params["submission_id"]
        body = await _body(request)
        try:
            comment = await way_social.add_comment(
                pool,
                submission_id=submission_id,
                author_user_id=subject,
                body=body.get("body"),
                parent_id=(str(body.get("parent_id")) if body.get("parent_id") else None),
                rating=body.get("rating"),
                source="website",
            )
        except LookupError:
            return _error(request, "no such Way", 404)
        except way_social.SocialError as exc:
            return _error(request, str(exc), 400)
        return _json(request, {"comment": comment}, 201)

    @server.custom_route("/v1/goals/submissions/{submission_id}/comments/{comment_id}",
                         methods=["DELETE", "OPTIONS"], include_in_schema=False)
    async def submission_comment_delete(request: Request) -> Response:
        """Delete (soft-hide) the caller's own comment."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            await way_social.delete_comment(
                pool,
                submission_id=request.path_params["submission_id"],
                comment_id=request.path_params["comment_id"],
                user_id=subject,
            )
        except LookupError:
            return _error(request, "no such comment", 404)
        return _json(request, {"deleted": True})

    @server.custom_route("/v1/goals/comments/{comment_id}/vote", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def comment_vote(request: Request) -> Response:
        """Toggle or set an upvote on a comment."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        active_val = body.get("active")
        active = bool(active_val) if isinstance(active_val, bool) else None
        try:
            res = await way_social.toggle_comment_vote(
                pool,
                comment_id=request.path_params["comment_id"],
                user_id=subject,
                active=active,
                source="website",
            )
        except LookupError:
            return _error(request, "no such comment", 404)
        except way_social.SocialError as exc:
            return _error(request, str(exc), 400)
        return _json(request, res)

    @server.custom_route("/v1/goals/feed/hidden", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def feed_hidden(request: Request) -> Response:
        """Return submission IDs this user has removed from their feed."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return _json(request, {"hidden_ids": await way_social.list_hidden_ids(pool, subject)})

    @server.custom_route("/v1/goals/notifications/stream", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def social_notifications_stream(request: Request) -> Response:
        """Live Server-Sent Events (SSE) stream of incoming social notifications for the signed-in user."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return StreamingResponse(
            way_social.stream_notifications(pool, subject, request.is_disconnected),
            media_type="text/event-stream",
            headers={
                **cors_headers(request),
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    @server.custom_route("/v1/goals/notifications", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def social_notifications(request: Request) -> Response:
        """Return likes, reposts, comments, and comment upvotes for the signed-in user."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            limit = int(request.query_params.get("limit") or 50)
        except ValueError:
            limit = 50
        return _json(request, await way_social.list_notifications(pool, subject, limit=limit))

    @server.custom_route("/v1/goals/notifications/read", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def social_notifications_read(request: Request) -> Response:
        """Mark one or all notifications as read."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        nid = str(body.get("id")) if body.get("id") else None
        return _json(request, await way_social.mark_notifications_read(pool, subject, notification_id=nid))

    @server.custom_route("/v1/goals/profile/saved", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def profile_saved_collections(request: Request) -> Response:
        """Return the signed-in user's Saved, Liked, and Reposted Ways for their Profile."""
        from app.services import way_social

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            limit = int(request.query_params.get("limit") or 50)
        except ValueError:
            limit = 50
        return _json(request, await way_social.list_user_collections(pool, subject, limit=limit))

    @server.custom_route("/v1/goals/submissions/{submission_id}/suggestions", methods=["GET", "POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_suggestions(request: Request) -> Response:
        """"Propose an improvement" (db/237). POST {body}: a signed-in person's suggestion, emailed to the creator.
        GET: the creator's own suggestions (anyone else gets 404)."""
        from app.services import way_suggestions

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        submission_id = request.path_params["submission_id"]
        if request.method == "GET":
            try:
                return _json(request, {"suggestions": await way_suggestions.for_creator(
                    pool, submission_id=submission_id, owner_id=subject)})
            except LookupError:
                return _error(request, "no such Way", 404)
        body = await _body(request)
        try:
            out = await way_suggestions.add(pool, submission_id=submission_id, author_user_id=subject,
                                            body=body.get("body"))
        except LookupError:
            return _error(request, "no such Way", 404)
        except way_suggestions.SuggestionError as exc:
            return _error(request, str(exc), 400)
        return _json(request, out, 201)

    @server.custom_route("/v1/goals/submissions/{submission_id}/steps/{order:int}", methods=["POST", "DELETE", "OPTIONS"],
                         include_in_schema=False)
    async def submission_fix_step(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        order = request.path_params["order"]
        if request.method == "DELETE":
            # A step taken out of a Way that is still being written (not only a failed one): the rest close the gap and
            # are reviewed again, because a Way that lost a step is not the Way that passed.
            return await _answer(request, api.remove_step(pool, subject, request.path_params["submission_id"], order))
        return await _answer(request, api.fix_step(pool, subject, request.path_params["submission_id"],
                                                   order, await _body(request)))

    @server.custom_route("/v1/goals/submissions/{submission_id}/steps", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_fix_steps(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        return await _answer(request, api.fix_steps(pool, subject, request.path_params["submission_id"], body.get("steps")))

    @server.custom_route("/v1/goals/submissions/{submission_id}/rewrite", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def submission_rewrite(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        return await _answer(request, api.rewrite(pool, subject, request.path_params["submission_id"],
                                                  str(body.get("instruction") or "")))

    @server.custom_route("/v1/goals/submissions/{submission_id}/suggestions", methods=["GET", "OPTIONS"],
                         include_in_schema=False)
    async def submission_suggestions(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        # Searched when asked, never stored: a remembered suggestion goes stale when a Way is renamed or deleted
        # (owner's call, 2026-11-18), and a dead "try this instead" is worse than none.
        return await _answer(request, api.suggestions(pool, subject, request.path_params["submission_id"]))

    @server.custom_route("/v1/goals/submissions/{submission_id}/related", methods=["GET", "OPTIONS"],
                         include_in_schema=False)
    async def submission_related(request: Request) -> Response:
        """Related Ways for the rail, and the ones offered after the final output (both labelled honestly)."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await _answer(request, api.related_ways(pool, request.path_params["submission_id"]))

    @server.custom_route("/v1/goals/submissions/{submission_id}/steps/cost", methods=["GET", "OPTIONS"],
                         include_in_schema=False)
    async def submission_step_cost(request: Request) -> Response:
        """The price split per step, so a restart from step N is priced as steps N..end."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await _answer(request, api.step_costs(pool, request.path_params["submission_id"]))

    @server.custom_route("/v1/goals/submissions/{submission_id}/steps/{order:int}/inputs",
                         methods=["PUT", "OPTIONS"], include_in_schema=False)
    async def submission_step_inputs(request: Request) -> Response:
        """The author declares what a step asks the buyer for. Prompts stay immutable; inputs are the editable part."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        return await _answer(request, api.set_step_inputs(
            pool, subject, request.path_params["submission_id"], int(request.path_params["order"]),
            body.get("inputs")))

    @server.custom_route("/v1/goals/submissions/{submission_id}/runs", methods=["POST", "OPTIONS"],
                         include_in_schema=False)
    async def submission_run(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        body = await _body(request)
        # "session": the caller's own agent does the AI steps and reports each one (the desktop app runs them on the
        # person's computer); anything else is the website's headless run.
        mode = "session" if body.get("mode") == "session" else "headless"
        return await _answer(request, api.start_run(pool, subject, request.path_params["submission_id"],
                                                    str(body.get("input") or ""), mode=mode,
                                                    inputs=body.get("inputs")))

    @server.custom_route("/v1/goals/runs", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def runs_mine(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        open_only = request.query_params.get("all") not in ("1", "true")
        return _json(request, {"runs": await api.my_runs(pool, subject, open_only=open_only)})

    @server.custom_route("/v1/goals/runs/{run_id}/cancel", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def run_cancel(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await _answer(request, api.cancel_run(pool, subject, request.path_params["run_id"]))

    @server.custom_route("/v1/goals/runs/{run_id}", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def run_get(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await _answer(request, api.get_run(pool, subject, request.path_params["run_id"]))

    @server.custom_route("/v1/goals/runs/{run_id}/artifacts/{name}", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def artifact_one(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await api.download_artifact(pool, subject, request.path_params["run_id"],
                                           request.path_params["name"], request)

    @server.custom_route("/v1/goals/runs/{run_id}/artifacts.zip", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def artifact_all(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        return await api.download_artifacts_zip(pool, subject, request.path_params["run_id"], request)

    @server.custom_route("/v1/goals/runs/{run_id}/report", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def run_report(request: Request) -> Response:
        """A session's result for the step its run waits on: {output} or {failed}, plus the files the step wrote as
        [{name, b64}] (the desktop app's engine wrote them on the person's computer). Stored like a headless step's."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        if int(request.headers.get("content-length") or 0) > api.MAX_REPORT_BYTES:
            return _error(request, "the step's files are too large to report in one go", 413)
        body = await _body(request)
        return await _answer(request, api.report_step(pool, subject, request.path_params["run_id"],
                                                      output=body.get("output"), failed=str(body.get("failed") or ""),
                                                      files=body.get("files")))

    @server.custom_route("/v1/goals/runs/{run_id}/done", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def run_done(request: Request) -> Response:
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        if int(request.headers.get("content-length") or 0) > api.MAX_REPORT_BYTES:
            return _error(request, "those files are too large to send in one go", 413)
        body = await _body(request)
        return await _answer(request, api.finish_step(pool, subject, request.path_params["run_id"],
                                                      str(body.get("note") or ""), files=body.get("files")))

    @server.custom_route("/v1/goals/runs/{run_id}/add", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def run_add(request: Request) -> Response:
        """{text, files: [{name, b64}]} -> added to the running run; every step that has not run yet reads it."""
        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        if int(request.headers.get("content-length") or 0) > api.MAX_REPORT_BYTES:
            return _error(request, "those files are too large to send in one go", 413)
        body = await _body(request)
        return await _answer(request, api.add_to_run(pool, subject, request.path_params["run_id"],
                                                     text=str(body.get("text") or ""), files=body.get("files")))

    @server.custom_route("/v1/goals/runs/{run_id}/added/{name}", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def run_added_file(request: Request) -> Response:
        """One file the person added to their run, back to them (the desktop saves these into the run's folder)."""
        from app.execution import way_runs

        subject, pool, early = await _begin(request)
        if early is not None:
            return early
        try:
            found = await way_runs.added_file(pool, request.path_params["run_id"], owner_id=subject,
                                              name=request.path_params["name"])
        except LookupError:
            found = None
        if not found:
            return _error(request, "no such file in this run", 404)
        name, data = found
        safe = name.replace('"', "")
        return Response(data, media_type="application/octet-stream", headers={
            **cors_headers(request), "Content-Disposition": f'attachment; filename="{safe}"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
