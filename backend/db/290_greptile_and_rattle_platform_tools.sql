-- 290_greptile_and_rattle_platform_tools.sql
-- Seed Greptile (https://api.greptile.com/mcp) and Rattle Formal Verifier (AnTT / kell-rattle)
-- as verified platform tools in `tool_registrations` + `tool_manifest_pins` and `tool_policies`.

WITH seed(id, label, kind, url, auth_url, pricing_model, retention_policy, processing_region, privacy_url, docs_url, description, tools_arr) AS (
    VALUES
        (
            '01950000-0000-7000-8000-000000000013'::uuid,
            'Greptile',
            'remote_mcp',
            'https://api.greptile.com/mcp',
            'https://app.greptile.com/api',
            'byo_only',
            'zero_data_retention',
            'US',
            'https://www.greptile.com/privacy',
            'https://www.greptile.com/docs/mcp',
            'AI codebase intelligence & PR review MCP server: semantic repository search, cross-file querying, PR/merge-request review inspection, architecture knowledge base, and persistent custom review rules.',
            ARRAY[
                'index_repository',
                'query_repository',
                'search_repository',
                'get_repository_info',
                'list_repositories',
                'get_merge_request',
                'get_code_review',
                'get_knowledge_base_document',
                'get_custom_context',
                'create_custom_context'
            ]
        ),
        (
            '01950000-0000-7000-8000-000000000014'::uuid,
            'Rattle Verifier (AnTT)',
            'https',
            'https://mcp.kell.org.in/v1/tools/rattle',
            'https://github.com/anthropics/rattle',
            'free',
            'zero_data_retention',
            'US/IN',
            'https://www.kell.org.in/privacy',
            'https://github.com/anthropics/rattle',
            'Air-gapped formal verification sandbox (`# kell-template: kell-rattle`) powered by Rattle + AnTT proof assistant: check requires/ensures contracts, verify x86-64 compilation, and benchmark verified binaries.',
            ARRAY[
                'verify_rattle_contract',
                'check_antt_proof',
                'compile_rattle_x86',
                'benchmark_rattle_binary'
            ]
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
SELECT 'greptile', NULL, 'R1', 'allow', ARRAY['PUBLIC_SOURCE', 'INTERNAL_CODE'], 60,
       ARRAY['api.greptile.com'], 'Greptile codebase indexing, semantic query, PR review, and custom rules MCP'
WHERE NOT EXISTS (
    SELECT 1 FROM tool_policies WHERE server = 'greptile' AND tool IS NULL
);

INSERT INTO tool_policies (server, tool, risk, effect, data_classes, max_calls, egress, note)
SELECT 'rattle', NULL, 'R0', 'allow', ARRAY['PUBLIC_SOURCE', 'INTERNAL_CODE'], 60,
       ARRAY[]::text[], 'Air-gapped Rattle + AnTT formal verification sandbox (zero egress)'
WHERE NOT EXISTS (
    SELECT 1 FROM tool_policies WHERE server = 'rattle' AND tool IS NULL
);
