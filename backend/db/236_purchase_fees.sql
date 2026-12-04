-- 236: Razorpay's actual fee on each paid purchase (docs/blinkit/marketplace_pricing_and_quality.md §10.1, §10.4).
--
-- The fee was assumed (2% + GST on the fee); international cards, UPI and EMI differ. The creator-ledger sweep reads
-- each paid purchase's payment back from Razorpay (GET /v1/payments/{id}) and stores `fee` (which includes the GST on
-- the fee) and `tax`. NULL = not read yet; way_margins then uses the assumed rate and says so.
--
-- Additive and idempotent. Next free number: 237.

ALTER TABLE procedure_purchases
    ADD COLUMN IF NOT EXISTS fee_paise     integer,
    ADD COLUMN IF NOT EXISTS fee_tax_paise integer;

CREATE INDEX IF NOT EXISTS idx_procedure_purchases_fee_unread ON procedure_purchases (granted_at)
    WHERE fee_paise IS NULL AND payment_ref IS NOT NULL AND status IN ('paid', 'refunded');
