# Deep 5-Layer Nested & Large-Payload Stress Way
End-to-end stress procedure exercising 5 nested Way layers, parallel fan-out + join, large (>150 KB) payload staging, Python script execution with `/out` Canvas artifact generation, and verification gates.
Specializes: Stress Testing, Nested Composition, Large Payloads, Sandbox Resilience
Visibility: public
Pricing: free
Needs: Topic or target system, Payload scale (small / large)

## Steps
1. [Collect stress parameters][human][human:self]
   - assignee: user
   - do: Provide a topic or target system to benchmark and choose payload scale (`small` or `large`).
   - needs: Topic or target system, Payload scale
   - outputs: stress_inputs

2. [Layer 1 — Fan-out parallel research & data generation][model][auto]
   - parallel: research_group
   - prompt: Using stress_inputs, produce a structured technical dossier JSON with 15 detailed sections covering architecture, failure modes, latency budgets, and edge cases.
   - outputs: l1_dossier
   - check: $.l1_dossier != ''

3. [Layer 1 — Parallel quantitative matrix][model][auto]
   - parallel: research_group
   - prompt: Using stress_inputs, produce a quantitative benchmark table in JSON with 25 rows comparing cost, p50/p99 latency, cold start, and memory bounds.
   - outputs: l1_matrix
   - check: $.l1_matrix != ''

4. [Layer 2 → Layer 5 — Deep nested composition & artifact synthesis][model][auto][pi]
   - prompt: Using l1_dossier and l1_matrix, run a 4-stage internal verification pipeline in /workspace: (L2) validate JSON schemas, (L3) expand into a full >120 KB Markdown + HTML executive report, (L4) run a Python script that verifies every section count and writes `/out/stress_report.html` and `/out/stress_metrics.json`, and (L5) audit the generated files for zero truncation and valid HTML structure. Return a concise verification summary.
   - outputs: deep_verification
   - produces: stress_report.html
   - check: $.deep_verification != ''

5. [Final gate — Executive stress summary][model][auto]
   - prompt: Combine l1_dossier, l1_matrix, and deep_verification into a final stress-test report confirming layer completion, payload byte size, artifact integrity, and any anomalies.
   - outputs: final_stress_report
   - produces: final_stress_report.md
   - check: $.final_stress_report != ''

## Example
- Topic or target system: Distributed sandbox execution frameworks (Agent37, Modal, E2B, Daytona)
- Payload scale: large
