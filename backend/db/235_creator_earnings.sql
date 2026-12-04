-- 235: what creators earn from their Ways, and the payouts that move it to them
-- (docs/blinkit/marketplace_pricing_and_quality.md D2, §10.8; app/services/creator_earnings.py).
--
-- One earning per used-up purchase: 25% of net receipts (price minus GST and the payment fee), held for 7 days so a
-- refund can come out first, then payable. A refund before payout reverses the earning; a refund after payout adds a
-- negative earning that nets against the creator's next payout. Payouts go through RazorpayX only when
-- CREATOR_PAYOUTS=on; until then the ledger only records.
--
-- creator_earnings.status: held -> payable -> paid | reversed. An earning inside a payout that has not finished has
-- payout_id set and status still 'payable'; a failed payout clears payout_id so the money is paid next time.
-- No bank account number or UPI id is stored here: only RazorpayX's contact and fund-account ids and a masked label.
--
-- Additive and idempotent. Next free number: 236.

CREATE TABLE IF NOT EXISTS creator_payouts (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_user_id    text NOT NULL,
    amount_paise       integer NOT NULL CHECK (amount_paise > 0),
    status             text NOT NULL DEFAULT 'created'
        CHECK (status IN ('created', 'queued', 'pending', 'processing', 'processed', 'reversed', 'cancelled',
                          'failed', 'rejected')),
    razorpay_payout_id text,
    error              text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_creator_payouts_open ON creator_payouts (created_at)
    WHERE status IN ('created', 'queued', 'pending', 'processing');
CREATE INDEX IF NOT EXISTS idx_creator_payouts_creator ON creator_payouts (creator_user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS creator_earnings (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    purchase_id      uuid NOT NULL,
    kind             text NOT NULL DEFAULT 'sale' CHECK (kind IN ('sale', 'refund_debit')),
    creator_user_id  text NOT NULL,
    procedure_row_id uuid,
    gross_paise      integer NOT NULL,                -- what the buyer paid
    amount_paise     integer NOT NULL,                -- the creator's share; negative for a refund debit
    status           text NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'payable', 'paid', 'reversed')),
    available_at     timestamptz NOT NULL,            -- end of the hold
    payout_id        uuid REFERENCES creator_payouts (id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (purchase_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_creator_earnings_creator ON creator_earnings (creator_user_id, status);
CREATE INDEX IF NOT EXISTS idx_creator_earnings_held ON creator_earnings (available_at) WHERE status = 'held';

CREATE TABLE IF NOT EXISTS creator_payout_accounts (
    creator_user_id  text PRIMARY KEY,
    contact_id       text NOT NULL,
    fund_account_id  text NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('bank_account', 'vpa')),
    label            text NOT NULL,                   -- masked, e.g. "HDFC0001234 ****6789" or "a***@okhdfc"
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
