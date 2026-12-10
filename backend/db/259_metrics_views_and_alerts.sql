-- 259_metrics_views_and_alerts.sql
--
-- Next free number: 261. Applies AFTER 258 (it reads `step_refutations`).
-- S08: structured token counters and the unit-economics view (docs/blinkit/slice08spec.md 3.1).
-- Strictly additive: two nullable columns and a view that is safe to recreate.

-- Structured token counters on model_attempts. `reason` stays plain text and is never parsed: the
-- numbers live in columns that can be summed.
ALTER TABLE model_attempts ADD COLUMN IF NOT EXISTS input_tokens  bigint;
ALTER TABLE model_attempts ADD COLUMN IF NOT EXISTS cached_tokens bigint;

CREATE INDEX IF NOT EXISTS idx_model_attempts_run_at ON model_attempts (run_id, at);

-- Rollup per room + procedure version for unit economics and margin alarms. Zero duplicated money:
-- every paisa comes from `room_settlements`, the row of record, and the costs from their own tables.
CREATE OR REPLACE VIEW v_way_unit_economics AS
SELECT
    wr.id                                            AS run_id,
    wr.procedure_row_id,
    p.achieves_goal_id                               AS goal_id,
    wr.status                                        AS run_status,
    wr.started_at                                    AS created_at,
    rs.gross_paise,
    rs.fee_paise,
    rs.creator_paise,
    rs.verifier_paise,
    rs.upstream_paise,
    rs.model_paise,
    rs.tool_paise,
    rs.reviewer_paise,
    rs.platform_paise,
    COALESCE(ma.model_cost_usd, 0)::numeric(12,6)    AS model_cost_usd,
    COALESCE(ma.cached_tokens, 0)                    AS cached_tokens,
    COALESCE(ma.input_tokens, 0)                     AS input_tokens,
    COALESCE(tc.tool_cost_usd, 0)::numeric(12,6)     AS tool_cost_usd,
    COALESCE(sr.refutation_count, 0)                 AS refutation_count
FROM way_runs wr
LEFT JOIN procedures p            ON p.id = wr.procedure_row_id
LEFT JOIN room_settlements rs     ON rs.room_id = wr.id
LEFT JOIN (
    SELECT run_id,
           SUM(cost_usd) AS model_cost_usd,
           SUM(COALESCE(cached_tokens, 0)) AS cached_tokens,
           SUM(COALESCE(input_tokens, 0))  AS input_tokens
      FROM model_attempts
     GROUP BY run_id
) ma ON ma.run_id = wr.id
LEFT JOIN (
    SELECT run_id, SUM(cost_usd) AS tool_cost_usd
      FROM tool_calls
     GROUP BY run_id
) tc ON tc.run_id = wr.id
LEFT JOIN (
    SELECT run_id, COUNT(*) AS refutation_count
      FROM step_refutations
     GROUP BY run_id
) sr ON sr.run_id = wr.id::text;

COMMENT ON VIEW v_way_unit_economics IS
    'One row per room: money from room_settlements, costs from model_attempts/tool_calls, refutations from step_refutations.';
