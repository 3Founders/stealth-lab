# Indian SME finance — the day-1 pack

One contract, two implementations, and the fixture you replay them against. Everything here is a
real document the kernel parses and runs; nothing is a sketch.

```text
vendor-invoice-payout.goal            the contract: inputs, sanitizer, verification, ₹35 ceiling
vendor-invoice-fast.proce             three steps and a person          (shorthand spelling)
vendor-invoice-thorough.procedure.md  parallel branches, five checks    (explicit spelling)
fixtures/sample-invoice-workspace.html  a verified run, as workspace.html
.github/workflows/publish-htn.yml     build verifiers → validate → sign → Pages
```

## Try it

```powershell
# from htn-kernel/
cargo run -p htn-cli -- validate examples/indian-sme-finance/vendor-invoice-fast.proce
cargo run -p htn-cli -- validate examples/indian-sme-finance/vendor-invoice-thorough.procedure.md

# both spellings name the same contract
cargo run -p htn-cli -- validate examples/indian-sme-finance/vendor-invoice-fast.proce `
  --goal examples/indian-sme-finance/vendor-invoice-payout.goal

# the fixture is a real document: read it, then strip its private values
cargo run -p htn-cli -- export-repro `
  examples/indian-sme-finance/fixtures/sample-invoice-workspace.html --out repro.html
```

`htn validate` prints the fork-join DAG, the budget, the verifiers and the steps that will commit.
It exits non-zero on an information-flow violation, a templated URL, a budget overrun or a
filename that contradicts `htn_type:` — so CI can gate on it.

## What the two implementations differ on

| | fast | thorough |
|---|---|---|
| steps | 3 | 8 |
| parallel branches | none | `2a` / `2b` / `2c` |
| cost ceiling used | ₹5 of ₹35 | ₹16 of ₹35 |
| extraction checks | one | HSN normalisation and TDS classification, separately |
| bank verification | vault token only | a second provider (`2c`) |
| dispute window | 24 h | 24 h |

Both are candidates for the same goal, so both can be registered and the clearinghouse decides
which one a purchase runs — the fast one at 5% first, then 20%, then on merit.

## The fixture

`fixtures/sample-invoice-workspace.html` is a `workspace.html` from a verified run: three steps
`DONE`, the arithmetic verifier `DONE`, the human sign-off `SKIPPED` because ₹1,180 is below the
₹25,000 threshold. It carries two `PRIVATE` fields — the invoice text and the bank account — which
is exactly what `htn export-repro` exists to strip:

```text
$ htn export-repro fixtures/sample-invoice-workspace.html | grep -c 50100293847123
0
```

It is also the shape a Stage 0 shadow replay replays a challenger against, so it is useful as a
test corpus and not only as documentation.

## Publishing

The workflow is a template: copy it to `.github/workflows/publish-htn.yml` at the root of the
repository you publish. It checks out the kernel, builds the two verifiers for
`wasm32-unknown-unknown`, validates every document in all six spellings, signs
`.well-known/htn.json` with `HTN_MANIFEST_KEY`, and deploys to Pages.

Two things to know before you rely on it:

* `HTN_MANIFEST_KEY` is a 32-byte Ed25519 seed in hex. Keep it in repository secrets; the manifest
  is only as trustworthy as the key that signs it.
* A registry pins your **public** key. Print it once with `htn sign-manifest` (it is echoed on
  every run) and give it to whoever operates the registry — never fetch it from the same host as
  the manifest.

## Honest scope

The GST/TDS verifier checks that the numbers on the page agree with each other and with the
section the invoice claims. It is arithmetic, not tax advice: it does not know whether 194C
applies to a given contract, whether the vendor holds a lower-deduction certificate, or whether
GST is reverse-charged. The PII tokenizer is a set of pattern matches for well-formed Indian
identifiers, not an entity recogniser — a name or an address passes through it, and its own
`redaction_count` says how much it actually replaced.

The `bank_account` input is declared `PRIVATE` and never read by a step: the procedures use the
sanitizer's `token_vault_id` instead. That is the point — a payment instruction that carried the
account number would be the rule-of-two violation the IFC pass refuses.
