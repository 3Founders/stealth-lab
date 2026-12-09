-- 252_custom_model_listing_visibility.sql
--
-- Next free number: 253. (S04's tool_credentials takes 253.)
--
-- `251_user_provider_keys.sql` created `custom_model_listings` without two columns the slice's own
-- contract (docs/blinkit/slice03spec.md 3.1) declares and the gateway now reads:
--
--   visibility            private | public  -- a `public` listing is how a buyer runs a creator's
--                                              model with ZERO keys of their own (3.2)
--   allowed_data_classes  the IFC/ZDR declaration for that endpoint (3.3)
--
-- Without them `resolve_for_run` cannot tell a public listing (zero buyer keys) from a private one,
-- and cannot gate a strict data class on the endpoint's declaration. Additive and idempotent: 251
-- is applied and immutable, so the columns arrive here rather than in it.

ALTER TABLE custom_model_listings
    ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'private';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'custom_model_listings_visibility_check'
    ) THEN
        ALTER TABLE custom_model_listings
            ADD CONSTRAINT custom_model_listings_visibility_check
            CHECK (visibility IN ('private', 'public'));
    END IF;
END $$;

ALTER TABLE custom_model_listings
    ADD COLUMN IF NOT EXISTS allowed_data_classes text[] NOT NULL DEFAULT ARRAY['public']::text[];

COMMENT ON COLUMN custom_model_listings.visibility IS
    'public = any buyer may run this model on the creator''s key (no buyer key needed); private = only its owner.';

COMMENT ON COLUMN custom_model_listings.allowed_data_classes IS
    'The data classes this endpoint is approved for. A class outside this list is refused (422), and a strict class also needs zdr=true.';

-- Looking a model up by name is the run-start read (resolve_for_run), so it gets an index.
CREATE INDEX IF NOT EXISTS idx_custom_model_listings_model
    ON custom_model_listings (model)
    WHERE revoked_at IS NULL;
