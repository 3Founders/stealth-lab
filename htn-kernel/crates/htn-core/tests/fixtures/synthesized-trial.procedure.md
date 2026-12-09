---
htn_type: procedure
version: "1.0"
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 50
sandbox: agent37
github_repo: kothari-nikunj/nock
github_commit: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
---
# kothari-nikunj/nock

Imported from `kothari-nikunj/nock` at commit `aaaaaaaaaaaa`, entry `README.md`.

## Inputs

- `ref_script_bb`: string (sensitivity: INTERNAL) — the frozen upstream source
- `input_json`: object (sensitivity: INTERNAL) — the values the source should run on
- `reviewed`: boolean (sensitivity: INTERNAL) — a person has read the import
- `notes`: string (sensitivity: INTERNAL) — what the reviewer wants recorded

## Steps

1. [Read the repository][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 5
   - model_name: gpt-4o-mini
   - system: "You read software repositories. Answer only from the text you are given."
   - prompt: |
       Repository: kothari-nikunj/nock
       Commit: aaaaaaaaaaaa
       Entry point: README.md

       --- source begins ---
       # nock

       HTTP mocking for node.

       ```yaml
       value: { { .Values.replicas }}
       ```
       --- source ends ---

       In five lines: what this repository does, and one thing a buyer could use it for.
   - outputs: { summary: $.text }
