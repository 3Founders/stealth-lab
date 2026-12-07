---
htn_type: procedure
version: "1.0"
implements: vendor-invoice-payout.goal
execution_mode: cloud_canvas
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 35.00
settlement: escrow
---
# Vendor invoice — thorough path

The same contract, checked more ways. The extraction and the vendor lookup run in parallel
(`2a`/`2b`), the line items are checked twice inside `2a`, the bank details are verified by a
second provider (`2c`), and only then does the reconcile step join the branches.

## Steps

1. [Tokenise the vendor's PII][wasm][https://cdn.polsia.example/verifiers/pii-tokenizer.wasm]
   - trust: SessionSandbox
   - max_cost_inr: 1
   - inputs: { raw_text: $.invoice_text, vendor_gstin_hint: $.vendor_gstin }
   - outputs: { scrubbed_text: $.scrubbed_text, vendor_gstin: $.vendor_gstin, token_vault_id: $.token_vault_id }

2a. [Extract the line items][http][https://cdn.polsia.example/steps/extract-lines]
    - trust: PinnedDomain
    - max_cost_inr: 3
    - inputs: { text: $.scrubbed_text }
    - outputs: { line_items: $.line_items, gross_inr: $.gross_inr }

2a.1. [Normalise the HSN codes][http][https://cdn.polsia.example/steps/normalise-hsn]
     - trust: PinnedDomain
     - max_cost_inr: 1
     - inputs: { line_items: $.line_items }
     - outputs: { line_items: $.line_items }

2a.2. [Read the TDS section and rate][http][https://cdn.polsia.example/steps/tds-classify]
     - trust: PinnedDomain
     - max_cost_inr: 2
     - inputs: { text: $.scrubbed_text, gross_inr: $.gross_inr }
     - outputs: { tds_section: $.section, tds_rate_pct: $.rate, net_payable_inr: $.net_payable_inr }

2b. [Look up the vendor's master record][http][https://cdn.polsia.example/steps/vendor-master]
    - trust: PinnedDomain
    - max_cost_inr: 1
    - inputs: { gstin: $.vendor_gstin }
    - outputs: { vendor_name: $.legal_name, payment_terms_days: $.terms }

2c. [Verify the bank account][http][https://cdn.polsia.example/steps/bank-verify]
    - trust: PinnedDomain
    - max_cost_inr: 2
    - inputs: { vault_token: $.token_vault_id, vendor_gstin: $.vendor_gstin }
    - outputs: { account_verified: $.verified }

3. [Reconcile the two branches][http][https://cdn.polsia.example/steps/reconcile]
   - trust: PinnedDomain
   - max_cost_inr: 2
   - inputs: { gross_inr: $.gross_inr, net_payable_inr: $.net_payable_inr, vendor_name: $.vendor_name, account_verified: $.account_verified }
   - outputs: { payable_inr: $.payable_inr }

4. [Post the payment instruction][http][https://cdn.polsia.example/steps/post-payment]
   - trust: PinnedDomain
   - max_cost_inr: 2
   - commit: true
   - inputs: { amount_inr: $.payable_inr, vendor_gstin: $.vendor_gstin, vault_token: $.token_vault_id }
   - outputs: { payment_ref: $.payment_ref }
