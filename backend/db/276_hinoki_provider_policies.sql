-- 276_hinoki_provider_policies.sql
--
-- Additive and idempotent: wire Hinoki (`hinoki-offensive` at https://inference.hinoki.security/v1)
-- into platform egress policies (`model_provider_policies`) and default wallet/pilot account
-- policies (`org_policies`), mirroring 185_zdr_provider_policies.sql.

INSERT INTO model_provider_policies
    (provider, model, region, retention_policy, training_or_improvement_use, dpa_available, allowed_data_classes, policy_version, notes)
SELECT 'hinoki', '*', 'US', 'zero-retention (owner declaration)', FALSE, FALSE,
       ARRAY['PUBLIC_SOURCE','PUBLIC_DERIVED','GLOBAL_PROCEDURE','USER_PRIVATE','ORG_PRIVATE'], 'zdr-v1',
       'Hinoki API (https://inference.hinoki.security/v1) on kell''s platform connection: hinoki-offensive for authorized security audits.'
 WHERE NOT EXISTS (
    SELECT 1 FROM model_provider_policies m
     WHERE m.provider = 'hinoki' AND m.model = '*' AND m.policy_version = 'zdr-v1' AND m.tenant_id IS NULL
 );

UPDATE org_policies
   SET allowed_providers = CASE
           WHEN NOT ('hinoki' = ANY(allowed_providers)) THEN array_append(allowed_providers, 'hinoki')
           ELSE allowed_providers
       END,
       allowed_models = CASE
           WHEN NOT ('hinoki-offensive' = ANY(allowed_models)) THEN array_append(allowed_models, 'hinoki-offensive')
           ELSE allowed_models
       END
 WHERE updated_by IN ('wallet_account', 'pilot_purchase')
   AND (NOT ('hinoki' = ANY(allowed_providers)) OR NOT ('hinoki-offensive' = ANY(allowed_models)));
