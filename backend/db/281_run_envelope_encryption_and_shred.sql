-- 281_run_envelope_encryption_and_shred.sql
--
-- Slice 25: Per-run envelope encryption (`wrapped_dek`) and zero-retention crypto-shredding
-- (`retention_policy`, `shredded_at`) on `way_runs`.
--
-- Every sensitive column in `way_runs`, `way_run_callbacks`, `step_refutations`, `room_state`,
-- `room_revisions`, `room_kernel_events`, and `room_step_journal` is sealed under the run's
-- unique 32-byte DEK (`ke2:<b64>` for TEXT, `{"_ke2":"<b64>"}` for JSONB).
-- Setting `wrapped_dek = NULL` and `shredded_at = now()` cryptographically destroys every
-- ciphertext for that run (including in historical backups/WALs).

ALTER TABLE way_runs
    ADD COLUMN IF NOT EXISTS wrapped_dek TEXT,
    ADD COLUMN IF NOT EXISTS retention_policy TEXT NOT NULL DEFAULT 'standard',
    ADD COLUMN IF NOT EXISTS shredded_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_way_runs_shredded_at
    ON way_runs (shredded_at)
    WHERE shredded_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_way_runs_retention_terminal
    ON way_runs (retention_policy, updated_at)
    WHERE retention_policy IN ('zero_retention', 'ephemeral_24h')
      AND shredded_at IS NULL;
