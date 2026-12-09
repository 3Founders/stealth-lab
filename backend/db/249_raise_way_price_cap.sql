-- 249_raise_way_price_cap.sql
--
-- Next free number: 250.
--
-- A Way's derived price was capped at Rs 1,000 (db/216), from the brief's Rs 100-200 band. Pricing is
-- derived from measured cost (docs/blinkit/marketplace_pricing_and_quality.md, D3), and the doc's own
-- worked example is a heavier Way at about Rs 1,107 - above the cap that was supposed to hold it. A
-- derived price that cannot be stored is a Way that cannot be sold, so the ceiling moves to Rs 10,000
-- (1,000,000 paise): high enough for a composed, multi-agent Way, still bounded so a runaway estimate
-- cannot list a Way at an absurd number.
--
-- The price is still never typed. app/services/auto_price.py derives it from a measured run, and
-- procedure_billing.set_price refuses a Way that has never run (pricing_discussions.md D6).
--
-- Additive and idempotent: the old constraint is dropped by name if it exists (Postgres names an
-- inline CHECK <table>_<column>_check) and re-added.

ALTER TABLE procedures DROP CONSTRAINT IF EXISTS procedures_price_paise_check;

ALTER TABLE procedures
    ADD CONSTRAINT procedures_price_paise_check
    CHECK (price_paise IS NULL OR price_paise BETWEEN 0 AND 1000000);
