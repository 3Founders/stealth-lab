-- 278_keenable_platform_tool.sql
-- Seed Keenable Search (https://api.keenable.ai/mcp) as a verified platform tool
-- in `tool_registrations` + `tool_manifest_pins` and allow R0 egress in `tool_policies`.
-- Keyless out of the box; automatically upgrades to 100k/mo authenticated tier when KEENABLE_API_KEY is set.

WITH seed(id, label, kind, url, auth_url, pricing_model, retention_policy, processing_region, privacy_url, docs_url, description, tools_arr) AS (
    VALUES (
        '01950000-0000-7000-8000-000000000012'::uuid,
        'Keenable Search',
        'remote_mcp',
        'https://api.keenable.ai/mcp',
        'https://app.keenable.ai/console',
        'free',
        'ephemeral_30d',
        'US',
        'https://trust.keenable.ai',
        'https://docs.keenable.ai',
        'Independent AI-native web search (100B+ index, Time Machine, site/date filters) and clean-Markdown page reader with prompt extraction. Works keyless or with KEENABLE_API_KEY.',
        ARRAY['search_web_pages', 'fetch_page_content']
    )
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
    FROM seed s
    ON CONFLICT (owner_id, url) DO NOTHING
    RETURNING id, url
)
INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
SELECT
    COALESCE(i.id, existing.id) AS registration_id,
    t.tool_name,
    md5(s.url || ':' || t.tool_name)
FROM seed s
LEFT JOIN inserted i ON i.url = s.url
LEFT JOIN tool_registrations existing ON existing.owner_id = 'kell-platform' AND existing.url = s.url
CROSS JOIN LATERAL unnest(s.tools_arr) AS t(tool_name)
WHERE COALESCE(i.id, existing.id) IS NOT NULL
ON CONFLICT DO NOTHING;

INSERT INTO tool_policies (server, tool, risk, effect, data_classes, max_calls, egress, note)
SELECT 'keenable', NULL, 'R0', 'allow', ARRAY['PUBLIC_SOURCE'], 60,
       ARRAY['api.keenable.ai'], 'Keenable public web search and page fetch'
WHERE NOT EXISTS (
    SELECT 1 FROM tool_policies WHERE server = 'keenable' AND tool IS NULL
);

INSERT INTO tool_policies (server, tool, risk, effect, data_classes, max_calls, egress, note)
SELECT 'ai.keenable/keenable', NULL, 'R0', 'allow', ARRAY['PUBLIC_SOURCE'], 60,
       ARRAY['api.keenable.ai'], 'Keenable public web search and page fetch'
WHERE NOT EXISTS (
    SELECT 1 FROM tool_policies WHERE server = 'ai.keenable/keenable' AND tool IS NULL
);
