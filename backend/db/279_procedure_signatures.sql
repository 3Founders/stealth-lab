-- Slice 23 ("Mathlib for Ways"): Normalized Step & Procedure Signature Index
-- Supports Tier-1 exact? matching (locator/tool/title), Tier-2 Loogle I/O subtyping,
-- and Tier-3 LeanSearch RRF (k=60) hybrid retrieval + yank-not-delete governance.

CREATE TABLE IF NOT EXISTS procedure_signatures (
    procedure_row_id UUID PRIMARY KEY REFERENCES procedures(id) ON DELETE CASCADE,
    submission_id    UUID,
    title            TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    approval_status  TEXT NOT NULL DEFAULT 'ai_approved',
    input_types      TEXT[] NOT NULL DEFAULT '{}',
    output_types     TEXT[] NOT NULL DEFAULT '{}',
    input_keys       TEXT[] NOT NULL DEFAULT '{}',
    output_keys      TEXT[] NOT NULL DEFAULT '{}',
    tool_handles     TEXT[] NOT NULL DEFAULT '{}',
    locator_digests  TEXT[] NOT NULL DEFAULT '{}',
    step_count       INTEGER NOT NULL DEFAULT 1,
    pass_rate        DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    verified_runs    INTEGER NOT NULL DEFAULT 0,
    p50_latency_ms   INTEGER,
    price_paise      INTEGER,
    summary_text     TEXT NOT NULL DEFAULT '',
    search_tsv       TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(title, '') || ' ' || coalesce(summary_text, ''))
    ) STORED,
    yanked_at        TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_proc_sig_norm_title ON procedure_signatures (normalized_title);
CREATE INDEX IF NOT EXISTS idx_proc_sig_io_in ON procedure_signatures USING GIN (input_types);
CREATE INDEX IF NOT EXISTS idx_proc_sig_io_out ON procedure_signatures USING GIN (output_types);
CREATE INDEX IF NOT EXISTS idx_proc_sig_tools ON procedure_signatures USING GIN (tool_handles);
CREATE INDEX IF NOT EXISTS idx_proc_sig_locators ON procedure_signatures USING GIN (locator_digests);
CREATE INDEX IF NOT EXISTS idx_proc_sig_tsv ON procedure_signatures USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_proc_sig_active ON procedure_signatures (updated_at DESC) WHERE yanked_at IS NULL;
