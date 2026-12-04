# Railway variables to set (kell-mcp)

The owner sets Railway variables by hand; this is the running list of what is still to do. Move a line to "Done" once
it is set. Values are never written here.

Railway -> project -> service **kell-mcp** -> Variables. A change redeploys the service (about 30 s of 502s).

## To do

| Variable | Set it to | What it turns on | Added |
| --- | --- | --- | --- |
| `WAY_AUTO_REFUND` | `on` | A purchase whose run failed twice is refunded through Razorpay automatically. Unset: the refund is recorded as owed and an email goes to `KELL_MODERATION_EMAIL`, and someone refunds it in the Razorpay dashboard. | 2026-12-03 |
| `KELL_MODERATORS` | comma-separated emails of moderators | Who can act on thumbnail objections, and (once built) start server-side sample runs. Unset: nobody can. | 2026-12-03 |
| `RAZORPAYX_ACCOUNT_NUMBER` | the RazorpayX account payouts are paid from | Needed for creator payouts. | 2026-12-04 |
| `RAZORPAYX_KEY_ID` / `RAZORPAYX_KEY_SECRET` | RazorpayX API keys (only if they differ from `RAZORPAY_KEY_ID`/`SECRET`) | Creator payouts and payout-account checks. | 2026-12-04 |
| `AGENT37_USD_PER_HOUR` | what one Agent37 instance costs per hour, in USD | Sandbox time counted in margins (/moderation/margins). Unset: shown as ₹0 and flagged. | 2026-12-04 |
| `CREATOR_PAYOUTS` | `on` | Pays creators' balances of Rs 500+ through RazorpayX after the 7-day hold, and lets creators register a bank account or UPI id. Unset: the ledger only records. **Only after a CA confirms the TDS on payouts.** | 2026-12-04 |
| `KELL_MODERATION_EMAIL` | the inbox for moderation and refund notices | Where objection and "refund owed" emails go. | 2026-12-03 |
| `OPENAI_API_KEY` + `THUMB_IMAGE_PROVIDER` | the key, and `openai` | Optional: Way thumbnails drawn by gpt-image-1. Or set only `THUMB_IMAGE_MODEL` to pick another model on the default provider. | 2026-12-03 |
| `EXA_API_KEY` | top up the existing key's credit (or a new key) | Web search inside Ways. The key is out of credit, so research steps return nothing (seen on the market-research Way). | 2026-12-03 |
| `AGENT37_API_KEY` | top up the Agent37 balance (key already set) | The per-run sandbox agent. Balance was $0 on 2026-11-28. | 2026-11-28 |

## Later (do not set yet)

| Variable | Set it to | When |
| --- | --- | --- |
| `RUN_JUDGE` | `enforce` | Once real runs show the judge rarely fails good work. Unset means `revise`: a failed step reruns once with the reasons and the run never fails on the verdict. `shadow` only records; `off` disables. |
| `STEP_CHECKS` | leave unset (`on`) | Set `off` only to disable the per-step checks in an emergency. |
| `KELL_INR_PER_USD` | today's rate, e.g. `85` | Optional; default 90. Converts model spend (dollars) to rupees for wallet top-ups and, from cc9230b5, for Way prices and per-run caps. Set it only if the default drifts far from the real rate. |
| `DESIGN_CHECK_CHROMIUM` | path to a Chromium binary | Only if Chromium is added to the image at a non-standard path. Without a browser the design review is skipped and never fails a run. |

## Done

| Variable | Set on |
| --- | --- |
