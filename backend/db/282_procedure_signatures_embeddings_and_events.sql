-- 282_procedure_signatures_embeddings_and_events.sql
--
-- Slice 29: Unified Semantic Composition & Bandit Recommendation Engine.
-- Adds dense pgvector embeddings + creator attribution to `procedure_signatures`
-- and surface/position tracking to `way_recommendation_events` for Thompson Sampling + IPS.

ALTER TABLE procedure_signatures
    ADD COLUMN IF NOT EXISTS embedding       VECTOR(1024),
    ADD COLUMN IF NOT EXISTS embedding_model TEXT,
    ADD COLUMN IF NOT EXISTS creator_user_id TEXT;

CREATE INDEX IF NOT EXISTS idx_proc_sig_embedding_hnsw
    ON procedure_signatures
    USING hnsw (embedding vector_cosine_ops)
    WHERE yanked_at IS NULL AND embedding IS NOT NULL;

ALTER TABLE way_recommendation_events
    ADD COLUMN IF NOT EXISTS surface  TEXT NOT NULL DEFAULT 'room_rail',
    ADD COLUMN IF NOT EXISTS position INTEGER;

CREATE INDEX IF NOT EXISTS idx_way_rec_events_surface_rec
    ON way_recommendation_events (surface, recommended_id, event_kind);
