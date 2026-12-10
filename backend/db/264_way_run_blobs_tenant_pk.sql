-- 264_way_run_blobs_tenant_pk.sql
--
-- Next free number: 265.
--
-- S07 closure (docs/blinkit/slice07spec.md, revision.md 3B #2/3C): `way_run_blobs` keyed blobs by
-- `digest` ALONE. Two tenants that happen to store the same known bytes therefore collided on one
-- primary key, and whichever wrote second either failed or could read the other's row. The kernel
-- already names a blob by (room_key, digest); this makes the table agree with that.
--
-- Additive and idempotent. Safe on a database where the primary key is already the two-column form.

DO $$
DECLARE
    pk_cols text[];
BEGIN
    SELECT array_agg(a.attname ORDER BY a.attname)
      INTO pk_cols
      FROM pg_constraint c
      JOIN pg_class t ON t.oid = c.conrelid
      CROSS JOIN LATERAL unnest(c.conkey) AS k(attnum)
      JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
     WHERE t.relname = 'way_run_blobs' AND c.contype = 'p';

    IF pk_cols IS NOT NULL AND pk_cols = ARRAY['digest'] THEN
        ALTER TABLE way_run_blobs DROP CONSTRAINT way_run_blobs_pkey;
        ALTER TABLE way_run_blobs ADD CONSTRAINT way_run_blobs_pkey PRIMARY KEY (room_key, digest);
    END IF;
END $$;

-- The old single-column unique path must not survive as a second gate on a re-run.
DROP INDEX IF EXISTS way_run_blobs_digest_key;

COMMENT ON TABLE way_run_blobs IS
    'Sealed room blobs keyed by (room_key, digest). Ciphertext only; the key is never stored here.';
