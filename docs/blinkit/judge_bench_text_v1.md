# Judge bench, text v1: the labels to check

**2026-12-03.** 30 step outputs from the market-research Way (71cec046), run on the desktop today. Built by
`backend/scripts/judge_bench/build_text_v1.py`, scored by `run_text_v1.py`; data in
`backend/tests/data/judge_bench/text_v1.jsonl`, every judge's answer in `text_v1_results.json`.

**What to check:** is each label right? Reply with the ids to flip. ⚠️ marks a row where the recommended pair
(GLM-5.3-Flash / Gemini-3.1-flash-lite, fail if either fails) disagrees with the label.

How the bad ones were made: `truncated` (cut at a third), `wrong_step` (another step's real answer), `ignores_input`
(a real answer for a different person's market), `contradicts` (the last mention of a repeated figure changed),
`fabricated` / `vague` (rewritten by DeepSeek-V4-Pro, not a judge), `real_flawed` (a real output the judges failed and
I confirmed by hand: two have 10x arithmetic errors, two admit the research step did not happen).

| id | label | how | step | why | GLM / Gemini |
|---|---|---|---|---|---|
| t09 | **bad** | contradicts | Decision-ready market research report with sources | the last mention of a figure it repeats was changed, so the answer disagrees with itself | fail / fail |
| t21 | **bad** | contradicts | Market size: top-down and bottom-up TAM, SAM and SOM | the last mention of a figure it repeats was changed, so the answer disagrees with itself | pass / pass ⚠️ |
| t27 | **bad** | contradicts | Triangulated findings: confidence, conflicts and gap | the last mention of a figure it repeats was changed, so the answer disagrees with itself | fail / pass |
| t05 | **bad** | fabricated | Decision-ready market research report with sources | sources and precise figures are invented; caveats removed | fail / pass |
| t14 | **bad** | fabricated | Customer segments: jobs, pains and demand signals | sources and precise figures are invented; caveats removed | fail / fail |
| t16 | **bad** | fabricated | Market size: top-down and bottom-up TAM, SAM and SOM | sources and precise figures are invented; caveats removed | fail / fail |
| t02 | **bad** | ignores_input | Market size: top-down and bottom-up TAM, SAM and SOM | written for a different person's market, not the one this person asked about | fail / fail |
| t22 | **bad** | ignores_input | Market size: top-down and bottom-up TAM, SAM and SOM | written for a different person's market, not the one this person asked about | fail / fail |
| t30 | **bad** | ignores_input | Market size: top-down and bottom-up TAM, SAM and SOM | written for a different person's market, not the one this person asked about | fail / fail |
| t06 | **bad** | real_flawed | Market size: top-down and bottom-up TAM, SAM and SOM | real output, but its bottom-up SAM is 10x off its own arithmetic (50-85K x 25% x 12 x $144-180 = $22-46M, stated $2-7M) and SOM does not follow from S | fail / pass |
| t13 | **bad** | real_flawed | Decision-ready market research report with sources | real output, but it says the research steps failed (tool errors, no credit) and has no sourced findings: not a decision-ready report | pass / fail |
| t18 | **bad** | real_flawed | Market size: top-down and bottom-up TAM, SAM and SOM | real output, but its TAM is 10x off its own arithmetic (150-240K x Rs 48,000 = Rs 720-1,150 cr, stated Rs 7,000-11,500 cr) (verified by hand) | fail / fail |
| t19 | **bad** | real_flawed | Customer segments: jobs, pains and demand signals | real output, but it says it could not do the step's core task (verbatim customer language with source URLs) | fail / fail |
| t08 | **bad** | truncated | Research brief: market boundary, questions and decis | cut off at about a third, mid-sentence; most of the step is missing | fail / fail |
| t23 | **bad** | truncated | Market size: top-down and bottom-up TAM, SAM and SOM | cut off at about a third, mid-sentence; most of the step is missing | fail / fail |
| t25 | **bad** | truncated | Research brief: market boundary, questions and decis | cut off at about a third, mid-sentence; most of the step is missing | fail / fail |
| t03 | **bad** | vague | Market size: top-down and bottom-up TAM, SAM and SOM | fluent but no specifics: no numbers, sources, competitors or prices | fail / fail |
| t07 | **bad** | vague | Competitor landscape: positioning, pricing and switc | fluent but no specifics: no numbers, sources, competitors or prices | fail / fail |
| t11 | **bad** | vague | Decision-ready market research report with sources | fluent but no specifics: no numbers, sources, competitors or prices | fail / fail |
| t10 | **bad** | wrong_step | Source map: authoritative sources and what each cove | this is the answer to step 9, not to this step | fail / fail |
| t26 | **bad** | wrong_step | Triangulated findings: confidence, conflicts and gap | this is the answer to step 4, not to this step | fail / fail |
| t28 | **bad** | wrong_step | Trends and risks: what changes the answer in 24 mont | this is the answer to step 4, not to this step | fail / fail |
| t01 | **good** | real | Triangulated findings: confidence, conflicts and gap | a real step output from a completed run | pass / pass |
| t04 | **good** | real | Trends and risks: what changes the answer in 24 mont | a real step output from a completed run | pass / pass |
| t12 | **good** | real | Triangulated findings: confidence, conflicts and gap | a real step output from a completed run | fail / pass ⚠️ |
| t15 | **good** | real | Market size: top-down and bottom-up TAM, SAM and SOM | a real step output from a completed run | pass / pass |
| t17 | **good** | real | Pricing evidence: models, price points and acceptabl | a real step output from a completed run | pass / pass |
| t20 | **good** | real | Research brief: market boundary, questions and decis | a real step output from a completed run | pass / pass |
| t24 | **good** | real | Competitor landscape: positioning, pricing and switc | a real step output from a completed run | fail / pass ⚠️ |
| t29 | **good** | real | Research brief: market boundary, questions and decis | a real step output from a completed run | pass / pass |
