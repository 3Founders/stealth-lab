-- 256_settlement_upstream_inside_pool.sql
--
-- Next free number: 257.
--
-- 255 added `room_settlements_upstream_inside_check`: `upstream_paise <= creator_paise + verifier_paise`.
-- That was wrong as soon as an upstream royalty is a real share of net receipts: at 2500 bps of net
-- (10% of gross) with the 25% supply pool, the upstream cut legitimately exceeds what is left to the
-- creator and verifier, and the row was refused. The invariant that actually matters is the pool
-- bound, which 255 already has (`creator + verifier + upstream <= 25% of net receipts`), and the
-- deterministic precedence is expressed in `way_pricing.settlement_split` (upstream comes out of the
-- pool first). Drop the over-strict constraint; keep the pool.

ALTER TABLE room_settlements DROP CONSTRAINT IF EXISTS room_settlements_upstream_inside_check;

COMMENT ON COLUMN room_settlements.upstream_paise IS
    'A parent repo royalty, deducted INSIDE the 25% supply pool before the creator and verifier are paid.';
