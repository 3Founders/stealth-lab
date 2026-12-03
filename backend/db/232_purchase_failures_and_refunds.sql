-- 232: close the pay-per-run gaps (docs/blinkit/marketplace_pricing_and_quality.md §1.1).
--
-- 1. Free retries never ended: a failed run released its purchase every time, so a Way that keeps failing was retried
--    forever at kell's cost. Now each failure is counted on the purchase; the second one stops retrying and the
--    payment is owed back (refund_state = 'due'), refunded automatically when WAY_AUTO_REFUND is on, otherwise by a
--    person from the email the team gets.
-- 2. Cancel after output: a run cancelled after it produced output gave the purchase back. Now such a purchase is
--    used (consumed_reason = 'cancelled_after_output'); a cancel before any output still gives it back.
--
-- refund_state: NULL = nothing owed | 'due' = owed, not yet asked of Razorpay | 'requested' = Razorpay accepted the
-- refund, waiting for its webhook | 'failed' = Razorpay refused, a person must act | 'done' = refunded.
-- `status` still becomes 'refunded' only from the verified refund webhook (refund_by_payment), as before.
--
-- Additive and idempotent. Next free number: 233.

ALTER TABLE procedure_purchases
    ADD COLUMN IF NOT EXISTS failed_attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS consumed_reason text,
    ADD COLUMN IF NOT EXISTS refund_state    text
        CHECK (refund_state IS NULL OR refund_state IN ('due', 'requested', 'failed', 'done')),
    ADD COLUMN IF NOT EXISTS refund_reason   text,
    ADD COLUMN IF NOT EXISTS refund_ref      text,          -- Razorpay refund id, once requested
    ADD COLUMN IF NOT EXISTS refund_error    text;

-- The team's queue: purchases kell owes back and has not finished refunding.
CREATE INDEX IF NOT EXISTS idx_procedure_purchases_refund_open
    ON procedure_purchases (created_at) WHERE refund_state IN ('due', 'failed');
