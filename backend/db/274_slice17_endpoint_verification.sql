-- 274_slice17_endpoint_verification.sql
--
-- Next free number: 275.
--
-- Slice 17 (docs/blinkit/toolmodelroutingslice17spec.md):
--   1. Creator-Verified Endpoint Passport columns on `tool_registrations` and `custom_model_listings`
--      (5-state trust_tier, enforceable ZDR retention_policy, domain ownership proof, drift grace,
--       denormalized rolling 7d telemetry for O(1) catalog reads, and semantic vetting metadata).
--   2. Immutable `endpoint_verifications` audit ledger.
--   3. `source_visibility` ('sealed' | 'open_source') on `procedures` and `goal_submissions` for
--      Way IP protection on public MCP / SKILL.md surfaces.
--   4. Pre-seed 11 official platform MCP registrations (`source='platform'`, `trust_tier='verified'`)
--      so dropping uncurated `tool_cards` from catalog & Way review causes zero regressions.
--
-- Fully additive and idempotent.

-- ---------------------------------------------------------------------------
-- 1. tool_registrations passport + telemetry columns
-- ---------------------------------------------------------------------------
ALTER TABLE tool_registrations
    ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'creator',
    ADD COLUMN IF NOT EXISTS trust_tier text NOT NULL DEFAULT 'unreviewed',
    ADD COLUMN IF NOT EXISTS retention_policy text NOT NULL DEFAULT 'unknown',
    ADD COLUMN IF NOT EXISTS processing_region text,
    ADD COLUMN IF NOT EXISTS privacy_url text,
    ADD COLUMN IF NOT EXISTS docs_url text,
    ADD COLUMN IF NOT EXISTS maintainer_contact text,
    ADD COLUMN IF NOT EXISTS domain_verified_at timestamptz,
    ADD COLUMN IF NOT EXISTS domain_challenge_nonce text,
    ADD COLUMN IF NOT EXISTS last_smoke_test_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_smoke_test_ok boolean,
    ADD COLUMN IF NOT EXISTS drift_detected_at timestamptz,
    ADD COLUMN IF NOT EXISTS consecutive_probe_failures integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS quarantine_reason text,
    ADD COLUMN IF NOT EXISTS calls_7d integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS success_rate_7d double precision,
    ADD COLUMN IF NOT EXISTS p50_ms_7d integer,
    ADD COLUMN IF NOT EXISTS telemetry_updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS allowed_tools jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS semantic_vet_json jsonb,
    ADD COLUMN IF NOT EXISTS oauth_metadata_json jsonb,
    ADD COLUMN IF NOT EXISTS description text;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_registrations_source_check') THEN
        ALTER TABLE tool_registrations
            ADD CONSTRAINT tool_registrations_source_check
            CHECK (source IN ('platform', 'creator'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_registrations_trust_tier_check') THEN
        ALTER TABLE tool_registrations
            ADD CONSTRAINT tool_registrations_trust_tier_check
            CHECK (trust_tier IN ('unreviewed', 'creator_attested', 'verified', 'drift_pending', 'quarantined'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_registrations_retention_policy_check') THEN
        ALTER TABLE tool_registrations
            ADD CONSTRAINT tool_registrations_retention_policy_check
            CHECK (retention_policy IN ('zero_data_retention', 'ephemeral_30d', 'retains_for_training', 'unknown'));
    END IF;
END $$;

-- Backfill already-approved public registrations so existing live tools remain callable in catalog & review.
UPDATE tool_registrations
   SET trust_tier = CASE
           WHEN lower(url) LIKE '%mcp.kell.org.in%' OR lower(url) LIKE '%mcp.exa.ai%' THEN 'verified'
           ELSE 'creator_attested'
       END,
       source = CASE
           WHEN lower(url) LIKE '%mcp.kell.org.in%' OR lower(url) LIKE '%mcp.exa.ai%' THEN 'platform'
           ELSE source
       END
 WHERE approved_at IS NOT NULL
   AND disabled_at IS NULL
   AND trust_tier = 'unreviewed';

CREATE INDEX IF NOT EXISTS idx_tool_registrations_catalog_live
    ON tool_registrations (visibility, trust_tier, source)
    WHERE disabled_at IS NULL;

-- ---------------------------------------------------------------------------
-- 2. custom_model_listings passport + telemetry columns
-- ---------------------------------------------------------------------------
ALTER TABLE custom_model_listings
    ADD COLUMN IF NOT EXISTS trust_tier text NOT NULL DEFAULT 'unreviewed',
    ADD COLUMN IF NOT EXISTS retention_policy text NOT NULL DEFAULT 'unknown',
    ADD COLUMN IF NOT EXISTS processing_region text,
    ADD COLUMN IF NOT EXISTS privacy_url text,
    ADD COLUMN IF NOT EXISTS docs_url text,
    ADD COLUMN IF NOT EXISTS maintainer_contact text,
    ADD COLUMN IF NOT EXISTS base_url text,
    ADD COLUMN IF NOT EXISTS domain_verified_at timestamptz,
    ADD COLUMN IF NOT EXISTS domain_challenge_nonce text,
    ADD COLUMN IF NOT EXISTS last_smoke_test_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_smoke_test_ok boolean,
    ADD COLUMN IF NOT EXISTS drift_detected_at timestamptz,
    ADD COLUMN IF NOT EXISTS consecutive_probe_failures integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS quarantine_reason text,
    ADD COLUMN IF NOT EXISTS calls_7d integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS success_rate_7d double precision,
    ADD COLUMN IF NOT EXISTS p50_ms_7d integer,
    ADD COLUMN IF NOT EXISTS telemetry_updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS fingerprint_probes_json jsonb,
    ADD COLUMN IF NOT EXISTS semantic_vet_json jsonb,
    ADD COLUMN IF NOT EXISTS notes text;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'custom_model_listings_trust_tier_check') THEN
        ALTER TABLE custom_model_listings
            ADD CONSTRAINT custom_model_listings_trust_tier_check
            CHECK (trust_tier IN ('unreviewed', 'creator_attested', 'verified', 'drift_pending', 'quarantined'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'custom_model_listings_retention_policy_check') THEN
        ALTER TABLE custom_model_listings
            ADD CONSTRAINT custom_model_listings_retention_policy_check
            CHECK (retention_policy IN ('zero_data_retention', 'ephemeral_30d', 'retains_for_training', 'unknown'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_custom_model_listings_catalog_live
    ON custom_model_listings (visibility, trust_tier)
    WHERE revoked_at IS NULL;

-- ---------------------------------------------------------------------------
-- 3. Immutable endpoint_verifications audit ledger
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS endpoint_verifications (
    id                          uuid PRIMARY KEY,
    endpoint_kind               text NOT NULL CHECK (endpoint_kind IN ('tool', 'model')),
    endpoint_id                 uuid NOT NULL,
    actor_id                    text NOT NULL,
    from_tier                   text,
    to_tier                     text NOT NULL,
    manifest_or_fingerprint_hash text,
    attestation_json            jsonb,
    smoke_test_json             jsonb,
    domain_proof_method         text,
    reason                      text,
    created_at                  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_endpoint_verifications_lookup
    ON endpoint_verifications (endpoint_kind, endpoint_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- 4. Sealed Way visibility on procedures and goal_submissions (§6.1)
-- ---------------------------------------------------------------------------
ALTER TABLE procedures
    ADD COLUMN IF NOT EXISTS source_visibility text NOT NULL DEFAULT 'sealed';

ALTER TABLE goal_submissions
    ADD COLUMN IF NOT EXISTS source_visibility text NOT NULL DEFAULT 'sealed';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'procedures_source_visibility_check') THEN
        ALTER TABLE procedures
            ADD CONSTRAINT procedures_source_visibility_check
            CHECK (source_visibility IN ('sealed', 'open_source'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'goal_submissions_source_visibility_check') THEN
        ALTER TABLE goal_submissions
            ADD CONSTRAINT goal_submissions_source_visibility_check
            CHECK (source_visibility IN ('sealed', 'open_source'));
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 5. Pre-seed 11 official platform MCPs (Phase A zero-regression seed, §3)
-- ---------------------------------------------------------------------------
WITH seeds(id, label, kind, url, auth_url, pricing_model, retention_policy, processing_region, privacy_url, docs_url, description, tools_arr) AS (
    VALUES
        ('01950000-0000-7000-8000-000000000001'::uuid, 'Kell Web', 'https', 'https://mcp.kell.org.in/v1/tools/web', 'https://www.kell.org.in', 'free', 'zero_data_retention', 'US/IN', 'https://www.kell.org.in/privacy', 'https://www.kell.org.in/docs', 'Keyless live web search, page fetch to Markdown, and GitHub repo reader.', ARRAY['web_search', 'web_fetch', 'fetch_github_repo']),
        ('01950000-0000-7000-8000-000000000002'::uuid, 'Exa Search', 'remote_mcp', 'https://mcp.exa.ai/mcp', 'https://dashboard.exa.ai/api-keys', 'free', 'ephemeral_30d', 'US', 'https://exa.ai/privacy-policy', 'https://docs.exa.ai', 'Neural web search and deep page content extraction via Exa MCP.', ARRAY['web_search_exa', 'web_fetch_exa', 'get_code_context_exa']),
        ('01950000-0000-7000-8000-000000000003'::uuid, 'GitHub', 'remote_mcp', 'https://api.githubcopilot.com/mcp/', 'https://github.com/settings/tokens', 'byo_only', 'ephemeral_30d', 'US', 'https://docs.github.com/en/site-policy/privacy-policies', 'https://github.com/github/github-mcp-server', 'Official GitHub remote MCP for repositories, issues, PRs, and code search.', ARRAY['search_repositories', 'get_file_contents', 'list_issues', 'create_issue', 'list_pull_requests']),
        ('01950000-0000-7000-8000-000000000004'::uuid, 'Linear', 'remote_mcp', 'https://mcp.linear.app/mcp', 'https://linear.app/settings/api', 'byo_only', 'ephemeral_30d', 'US', 'https://linear.app/privacy', 'https://linear.app/docs/mcp', 'Official Linear MCP for issues, projects, cycles, and team roadmaps.', ARRAY['list_issues', 'get_issue', 'create_issue', 'update_issue', 'list_projects']),
        ('01950000-0000-7000-8000-000000000005'::uuid, 'Notion', 'remote_mcp', 'https://mcp.notion.com/mcp', 'https://www.notion.so/my-integrations', 'byo_only', 'ephemeral_30d', 'US', 'https://www.notion.so/privacy', 'https://developers.notion.com/docs/mcp', 'Official Notion MCP for searching, reading, and creating workspace pages and databases.', ARRAY['search', 'fetch', 'create_pages', 'update_page']),
        ('01950000-0000-7000-8000-000000000006'::uuid, 'Stripe', 'remote_mcp', 'https://mcp.stripe.com', 'https://dashboard.stripe.com/apikeys', 'byo_only', 'zero_data_retention', 'US/EU', 'https://stripe.com/privacy', 'https://docs.stripe.com/mcp', 'Official Stripe MCP for customers, invoices, subscriptions, and payment links.', ARRAY['list_customers', 'list_invoices', 'create_payment_link', 'retrieve_balance']),
        ('01950000-0000-7000-8000-000000000007'::uuid, 'Slack', 'remote_mcp', 'https://mcp.slack.com/mcp', 'https://api.slack.com/apps', 'byo_only', 'ephemeral_30d', 'US', 'https://slack.com/trust/privacy/privacy-policy', 'https://api.slack.com', 'Official Slack MCP for channels, thread history, and team messaging.', ARRAY['list_channels', 'get_channel_history', 'post_message', 'search_messages']),
        ('01950000-0000-7000-8000-000000000008'::uuid, 'Supabase', 'remote_mcp', 'https://mcp.supabase.com/mcp', 'https://supabase.com/dashboard/account/tokens', 'byo_only', 'ephemeral_30d', 'US/EU', 'https://supabase.com/privacy', 'https://supabase.com/docs/guides/getting-started/mcp', 'Official Supabase MCP for Postgres schema inspection, SQL execution, and projects.', ARRAY['list_projects', 'list_tables', 'execute_sql', 'apply_migration']),
        ('01950000-0000-7000-8000-000000000009'::uuid, 'Cloudflare', 'remote_mcp', 'https://docs.mcp.cloudflare.com/mcp', 'https://dash.cloudflare.com/profile/api-tokens', 'free', 'zero_data_retention', 'GLOBAL', 'https://www.cloudflare.com/privacypolicy/', 'https://developers.cloudflare.com/agents/model-context-protocol/', 'Official Cloudflare MCP for docs search, Workers, KV, D1, and R2.', ARRAY['search_cloudflare_documentation', 'workers_list', 'kv_namespaces_list']),
        ('01950000-0000-7000-8000-000000000010'::uuid, 'Figma', 'remote_mcp', 'https://mcp.figma.com/mcp', 'https://www.figma.com/developers/api', 'byo_only', 'ephemeral_30d', 'US', 'https://www.figma.com/legal/privacy/', 'https://help.figma.com/hc/en-us/articles/32132100833559', 'Official Figma MCP for design tokens, frames, components, and code context.', ARRAY['get_design_context', 'get_variable_defs', 'get_metadata', 'get_screenshot']),
        ('01950000-0000-7000-8000-000000000011'::uuid, 'Composio', 'remote_mcp', 'https://mcp.composio.dev/mcp', 'https://app.composio.dev/settings', 'byo_only', 'ephemeral_30d', 'US', 'https://composio.dev/privacy', 'https://docs.composio.dev/mcp', 'Managed OAuth SaaS connector gateway spanning 250+ productivity and CRM apps.', ARRAY['search_tools', 'execute_action', 'initiate_connection'])
),
inserted AS (
    INSERT INTO tool_registrations (
        id, owner_id, label, kind, url, auth_url, visibility, pricing_model, unit_price_paise,
        manifest_sha256, approved_at, source, trust_tier, retention_policy, processing_region,
        privacy_url, docs_url, description, allowed_tools, domain_verified_at
    )
    SELECT
        s.id, 'kell-platform', s.label, s.kind, s.url, s.auth_url, 'public', s.pricing_model, 0,
        md5(s.url || ':' || array_to_string(s.tools_arr, ',')), now(), 'platform', 'verified',
        s.retention_policy, s.processing_region, s.privacy_url, s.docs_url, s.description,
        to_jsonb(s.tools_arr), now()
    FROM seeds s
    ON CONFLICT (owner_id, url) DO NOTHING
    RETURNING id, url
)
INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
SELECT
    COALESCE(i.id, existing.id) AS registration_id,
    t.tool_name,
    md5(s.url || ':' || t.tool_name)
FROM seeds s
LEFT JOIN inserted i ON i.url = s.url
LEFT JOIN tool_registrations existing ON existing.owner_id = 'kell-platform' AND existing.url = s.url
CROSS JOIN LATERAL unnest(s.tools_arr) AS t(tool_name)
WHERE COALESCE(i.id, existing.id) IS NOT NULL
ON CONFLICT DO NOTHING;
