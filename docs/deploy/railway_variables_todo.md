# Railway variables to set (kell-mcp)

The owner sets Railway variables by hand; this is the running list of what is still to do. Move a line to "Done" once
it is set. Values are never written here.

Railway -> project -> service **kell-mcp** -> Variables. A change redeploys the service (about 30 s of 502s).

## To do

| Variable | Set it to | What it turns on | Added |
| --- | --- | --- | --- |
| `WAY_AUTO_REFUND` | `on` | A purchase whose run failed twice is refunded through Razorpay automatically. Unset: the refund is recorded as owed and an email goes to `KELL_MODERATION_EMAIL`, and someone refunds it in the Razorpay dashboard. | 2026-12-03 |
| `KELL_MODERATORS` | comma-separated emails of moderators | Who can act on thumbnail objections. Unset: nobody can. | 2026-12-03 |
| `KELL_MODERATION_EMAIL` | the inbox for moderation and refund notices | Where objection and "refund owed" emails go. | 2026-12-03 |
| `OPENAI_API_KEY` + `THUMB_IMAGE_PROVIDER` | the key, and `openai` | Optional: Way thumbnails drawn by gpt-image-1. Or set only `THUMB_IMAGE_MODEL` to pick another model on the default provider. | 2026-12-03 |
| `EXA_API_KEY` | top up the existing key's credit (or a new key) | Web search inside Ways. The key is out of credit, so research steps return nothing (seen on the market-research Way). | 2026-12-03 |
| `AGENT37_API_KEY` | top up the Agent37 balance (key already set) | The per-run sandbox agent. Balance was $0 on 2026-11-28. | 2026-11-28 |

## Later (do not set yet)

| Variable | Set it to | When |
| --- | --- | --- |
| `RUN_JUDGE` | `enforce` | Once real runs show the judge rarely fails good work. Unset means `revise`: a failed step reruns once with the reasons and the run never fails on the verdict. `shadow` only records; `off` disables. |
| `STEP_CHECKS` | leave unset (`on`) | Set `off` only to disable the per-step checks in an emergency. |
| `DESIGN_CHECK_CHROMIUM` | path to a Chromium binary | Only if Chromium is added to the image at a non-standard path. Without a browser the design review is skipped and never fails a run. |

## Done

| Variable | Set on |
| --- | --- |
