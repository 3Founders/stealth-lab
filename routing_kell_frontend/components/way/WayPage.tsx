"use client";

/**
 * One Way (/way/[id]): everything a sceptical reader needs before they run it.
 *
 * The order is the page's whole argument. Identity first, then OUTPUT — before the description — because a
 * reader who does not believe it works should not be asked to read how. Then the price for one output, what it
 * does, the decomposition, history, provenance and reviews. A right-hand rail carries related Ways and honest
 * links out; reviews are opinion and never feed the capability numbers.
 * See docs/KELL.md §4 for why each section sits where it does.
 *
 * Two rules this file enforces in code rather than in a style guide:
 *
 *  1. Never a bare percentage. Every rate is rendered with its interval through <Rate/>, which REFUSES to
 *     draw a number without one. A Way with no evidence renders an honest "not measured", never "0%" and
 *     never "100%".
 *  2. The version is always visible next to the name. A Way's identity is (id, version) — a label alone can
 *     lie (see docs/KELL.md §2.4: 5.5% of skill edits move no version), so the version is never hidden
 *     behind a tooltip.
 *
 * Data comes from the hosted submissions API (backend/app/mcp_server/submission_routes.py), the same object
 * the desktop and the rooms show. Nothing here invents a field: a section with no backing data says so.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import ExampleOutputCanvas, { type ExampleRunData } from "@/components/way/ExampleOutputCanvas";
import { useRouter } from "next/navigation";
import { getAccessToken } from "@/lib/session";
import { MCP_ORIGIN } from "@/lib/connector";
import { rateFor, priceLabel } from "@/lib/way-rate";
import { type CostEstimate, type WayInputDef } from "@/components/way/WayChat";
import WayThumb from "@/components/way/WayThumb";
import PersonAvatar from "@/components/chat/PersonAvatar";
import TierLimitBanner, { tierLimitFrom, type TierLimit } from "@/components/way/TierLimitBanner";
import { type ThumbnailState } from "@/components/way/WayThumbTools";
import ObjectionDialog, { type ObjectionTarget } from "@/components/way/ObjectionDialog";
import "@/app/way/way.css";
import "@/app/way/chat.css";
import "@/app/way/run-panel.css";

function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  return (parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}` : parts[0].slice(0, 2)).toUpperCase();
}

type Step = {
  order: number;
  kind: "human" | "automated";
  title: string;
  description: string;
  prompt: string;
  locator: { type: string; value: string } | null;
  status: "reviewing" | "ai_approved" | "approved" | "rejected";
  reason: string;
  revision: number;
  goal_match?: { decision?: string; goal?: string | null } | null;
};

export type Submission = {
  id: string;
  goal_name: string;
  description: string;
  mode: string;
  mode_label: string;
  /** Who made it (S05 §3.7). The public projection carries a name and a username, never an email or an internal id. */
  creator?: { sub?: string | null; display_name?: string | null; username?: string | null } | null;
  status: "reviewing" | "needs_changes" | "ai_approved" | "approved" | "withdrawn";
  parent_procedure_id: string | null;
  steps: Step[];
  created_at?: string;
  updated_at?: string;
  message?: string;
  /** Per-procedure billing (docs/procedure_billing.md). Absent or null = free: the block does not render at all,
   *  because free is the default state of the world and a "₹0" badge would invent a price where none exists. */
  price_paise?: number | null;
  price_currency?: string | null;
  /** One-run purchase state for THIS person and THIS version: paid = an output is bought and not produced. */
  purchase_status?: "none" | "paid" | "used" | "refund_pending" | "refunded" | null;
  /** Number of paid, unconsumed runs this person currently holds for this Way (999 = comp/unlimited). */
  runs_remaining?: number | null;
  /** The old field, kept for clients that have not moved: paid reads as purchased, used reads as none. */
  licence_status?: "none" | "purchased" | "refunded" | null;
  /** The typical cost of ONE run, in paise - the models and tools the steps call, not the price. Absent when the
   *  Way has no measured runs yet, which the price block says rather than showing a made-up figure. */
  run_cost_paise?: number | null;
  /** What this Way takes before it can start. Absent = it needs nothing, which is the normal case. */
  inputs?: WayInputDef[];
  /** The pre-run cost RANGE (docs/pricingestimation.md). Absent once a run has measured the real figure. */
  cost_estimate?: CostEstimate | null;
  /** The artefact this version produces (docs/procedure_outputs.md). The bytes live in object storage; this is a
   *  locator plus metadata. Absent = nothing published yet, which the page says rather than hiding the section. */
  output?: WayOutput | null;
  sample_run?: ExampleRunData | null;
  /** Others like this, for the rail at the foot of the page — the "more like this" a video site would show. */
  similar?: WaySibling[];
  /** The Way's thumbnail (app/services/way_thumbnails.py). Null while it is being drawn: the text tile stands in. */
  thumb_url?: string | null;
  thumb_source?: "generated" | "custom" | null;
  /** Present only for the Way's author: the state of their upload and the limits, for the controls. */
  thumbnail?: ThumbnailState;
  /** True only for the Way's creator. The picture is theirs; everyone else may only suggest one. */
  can_edit_thumbnail?: boolean;
  /** How many steps a Way has; a stranger gets this instead of the steps themselves (2026-12-04). */
  step_count?: number;
  /** Author's view only: the Way is off the catalogue while kell's team reviews an objection (way_objections.py). */
  hidden?: boolean;
  hidden_reason?: string;
};

export type WayOutput = {
  title?: string;
  /** "pdf" | "pptx" | "docx" | "xlsx" | "png" | … — drives the fallback tile and the button label. */
  kind?: string;
  /** A time-limited or public URL to the bytes. Never a Neon row: the database stores a key, not a file. */
  url: string;
  /** A small preview image (first page / first slide), served from the CDN, not from Postgres. */
  thumb_url?: string | null;
  page_count?: number | null;
  size_bytes?: number | null;
};

export type WaySibling = {
  id: string;
  goal_name: string;
  /** A line of the Way's own description, so a thumbnail-less tile still says what it does. */
  description?: string;
  thumb_url?: string | null;
  /** Why it is here: "same Goal", "same publisher", "same output kind". Shown, not guessed. */
  relation?: string;
  price_paise?: number | null;
  price_currency?: string | null;
};

type Load =
  | { kind: "loading" }
  | { kind: "sign-in-required" }
  | { kind: "missing" }
  | { kind: "error"; message: string }
  | { kind: "ok"; way: Submission };

const STATUS_COPY: Record<string, { label: string; tone: string }> = {
  approved: { label: "Approved", tone: "good" },
  ai_approved: { label: "AI approved — not yet human-reviewed", tone: "warn" },
  reviewing: { label: "In review", tone: "quiet" },
  needs_changes: { label: "Needs changes", tone: "bad" },
  withdrawn: { label: "Withdrawn", tone: "quiet" },
};

/** The short id a reader can quote in a bug report, without the whole uuid. */

/**
 * A rate with its interval. Renders nothing numeric without `n` and a bound: this is the component that
 * makes the "never a bare percentage" rule impossible to break by accident.
 */
function Rate({ successes, total }: { successes: number | null; total: number | null }) {
  // The maths lives in lib/way-rate.ts so it can be tested: a rate without its n and interval is the exact
  // failure this page exists to correct, so the rule is enforced where a test can reach it.
  const iv = rateFor(successes, total);
  if (!iv) {
    return <span className="kwm-muted">Not measured — no run has been recorded against this version yet.</span>;
  }
  return (
    <span className="kwm-rate">
      <b>{(iv.p * 100).toFixed(1)}%</b>
      <span className="kwm-muted">
        {" "}
        ({iv.successes}/{iv.total}, 95% CI {Math.round(iv.lower * 100)}–{Math.round(iv.upper * 100)}%)
      </span>
    </span>
  );
}

/**
 * The price, and what buying it does. Present only when a price exists (docs/procedure_billing.md §7).
 *
 * Two things this deliberately does NOT do:
 *  - It does not show a price for a free Way. `priceLabel` returns null, so the block never renders.
 *  - It does not claim the purchase is complete until the gateway confirms. While the request is in flight the
 *    button says so; a failure states that nothing was charged, because that is true.
 */
/** One size a tiered Way is sold in (backend POST /v1/procedures/{id}/quote, db/234). */
export type PriceTier = { covers: string; price_paise: number; desktop_price_paise?: number };

const RUN_PRESETS = [1, 5, 10, 25] as const;

function RunCountStepper({
  runs,
  onChange,
  disabled,
}: {
  runs: number;
  onChange: (next: number) => void;
  disabled?: boolean;
}) {
  const [draft, setDraft] = useState(String(runs));
  useEffect(() => {
    setDraft(String(runs));
  }, [runs]);

  const commit = (raw: string) => {
    const parsed = parseInt(raw, 10);
    if (!Number.isFinite(parsed) || parsed < 1) {
      onChange(1);
      setDraft("1");
      return;
    }
    const clamped = Math.min(100, Math.max(1, parsed));
    onChange(clamped);
    setDraft(String(clamped));
  };

  return (
    <div className="wp-runs-picker" role="group" aria-label="Number of runs">
      <div className="wp-stepper">
        <button
          type="button"
          className="wp-step-btn"
          aria-label="Decrease runs"
          disabled={disabled || runs <= 1}
          onClick={() => onChange(Math.max(1, runs - 1))}
        >
          −
        </button>
        <input
          type="number"
          inputMode="numeric"
          min={1}
          max={100}
          step={1}
          aria-label="Number of runs to buy"
          className="wp-runs-input"
          value={draft}
          disabled={disabled}
          onChange={(e) => {
            const v = e.target.value;
            setDraft(v);
            const parsed = parseInt(v, 10);
            if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 100) {
              onChange(parsed);
            }
          }}
          onBlur={() => commit(draft)}
        />
        <button
          type="button"
          className="wp-step-btn"
          aria-label="Increase runs"
          disabled={disabled || runs >= 100}
          onClick={() => onChange(Math.min(100, runs + 1))}
        >
          +
        </button>
      </div>
      <div className="wp-run-presets" aria-label="Quick run counts">
        {RUN_PRESETS.map((n) => (
          <button
            key={n}
            type="button"
            className="wp-preset-chip"
            data-active={runs === n || undefined}
            aria-pressed={runs === n}
            disabled={disabled}
            onClick={() => onChange(n)}
          >
            {n}
          </button>
        ))}
      </div>
    </div>
  );
}

function PriceBlock({
  way,
  unitPrice,
  totalPrice,
  runs,
  onRunsChange,
  runsRemaining,
  onBuy,
  onWarm,
  busy,
  error,
  run,
  tiers,
  tier,
  onTier,
  currency,
}: {
  way: Submission;
  unitPrice: string;
  totalPrice: string;
  runs: number;
  onRunsChange: (next: number) => void;
  runsRemaining: number;
  /** The sizes this Way is sold in, smallest first; absent or one entry = a single size. */
  tiers?: PriceTier[] | null;
  tier?: number;
  onTier?: (i: number) => void;
  currency?: string;
  onBuy: () => void;
  /** Start creating the hosted checkout before the click; a Razorpay link takes seconds to make. */
  onWarm: () => void;
  busy: boolean;
  error: string | null;
  /** The run button, once this person has at least one run available. */
  run?: ReactNode;
}) {
  const [showTopUp, setShowTopUp] = useState(false);
  const hasRuns = runsRemaining > 0;
  const isUnlimited = runsRemaining >= 999;
  const used = way.purchase_status === "used";
  const refunded = way.purchase_status === "refunded" || way.licence_status === "refunded";
  // Failed twice on a purchase (backend db/232): it can never run again and the money is on its way back.
  const refundPending = way.purchase_status === "refund_pending";

  const note = used ? "You already have an earlier output. Buying more runs lets you run it again."
    : refundPending ? "Your last purchase failed twice and is being refunded."
    : refunded ? "Your earlier purchase was refunded."
    : null;
  const many = !!tiers && tiers.length > 1;
  const runNoun = runs === 1 ? "run" : "runs";
  const buyLabel = busy
    ? "Opening payment…"
    : `Buy ${runs} ${runNoun} · ${totalPrice}`;

  return (
    <section className="kwm-price wp-pricebox" aria-labelledby={hasRuns ? "kwm-run-h" : "kwm-price-h"}>
      {hasRuns ? (
        <>
          <div className="wp-bar-row">
            <div className="wp-bar-primary">
              <h2 id="kwm-run-h" className="visually-hidden">Run this Way</h2>
              {run ?? null}
              <span className="wp-runs-badge" data-tone="good" role="status">
                {isUnlimited ? "Unlimited runs" : `${runsRemaining} ${runsRemaining === 1 ? "run" : "runs"} left`}
              </span>
            </div>
            {!isUnlimited && (
              <button
                type="button"
                className="wp-topup-toggle"
                aria-expanded={showTopUp}
                onClick={() => setShowTopUp((v) => !v)}
              >
                {showTopUp ? "Hide" : "Buy more runs"}
              </button>
            )}
          </div>
          {showTopUp && !isUnlimited && (
            <div className="wp-topup-panel">
              {tiers && tiers.length > 1 && onTier && (
                <div className="kwm-tiers" role="radiogroup" aria-label="Size tier">
                  {tiers.map((t, i) => (
                    <button
                      key={i}
                      type="button"
                      role="radio"
                      aria-checked={i === tier}
                      className="kwm-tier"
                      disabled={busy}
                      onClick={() => onTier(i)}
                    >
                      <span>{t.covers}</span>
                      <b>{priceLabel(t.price_paise, way.price_currency || "INR") ?? "Free"}</b>
                    </button>
                  ))}
                </div>
              )}
              <div className="wp-buy-controls">
                <div className="wp-price-meta">
                  <p className="wp-price"><b>{unitPrice}</b><span className="kwm-muted"> per run</span></p>
                  <RunCountStepper runs={runs} onChange={onRunsChange} disabled={busy} />
                </div>
                <button
                  type="button"
                  className="kwm-cta wp-cta"
                  onClick={onBuy}
                  onMouseEnter={onWarm}
                  onFocus={onWarm}
                  onTouchStart={onWarm}
                  disabled={busy}
                  aria-busy={busy || undefined}
                >
                  {buyLabel}
                </button>
              </div>
              {error && <p className="kwm-small kwm-reject"><span className="kwm-k">not charged</span> {error}</p>}
            </div>
          )}
        </>
      ) : (
        <>
          <h2 id="kwm-price-h" className="visually-hidden">Buy runs</h2>
          <div className="wp-buy-controls">
            <div className="wp-price-meta">
              <div className="wp-price-head">
                <p className="wp-price"><b>{unitPrice}</b><span className="kwm-muted"> per run</span></p>
                <span className="wp-runs-badge" data-tone="quiet">0 runs</span>
              </div>
              <RunCountStepper runs={runs} onChange={onRunsChange} disabled={busy} />
            </div>
            <button
              type="button"
              className="kwm-cta wp-cta"
              onClick={onBuy}
              onMouseEnter={onWarm}
              onFocus={onWarm}
              onTouchStart={onWarm}
              disabled={busy}
              aria-busy={busy || undefined}
            >
              {buyLabel}
            </button>
          </div>
          {many && (
            <fieldset className="kwm-tiers">
              <legend className="kwm-small kwm-muted">Size of what you give it</legend>
              {tiers!.map((t, i) => (
                <label key={i} className="kwm-tier" data-on={i === tier || undefined}>
                  <input type="radio" name="kwm-tier" checked={i === tier} onChange={() => onTier?.(i)} disabled={busy} />
                  <span>{t.covers}</span>
                  <b>{priceLabel(t.price_paise, currency ?? "INR")}</b>
                </label>
              ))}
            </fieldset>
          )}
          {note && <p className="kwm-small kwm-muted">{note}</p>}
          {error && <p className="kwm-small kwm-reject"><span className="kwm-k">not charged</span> {error}</p>}
          <ul className="wp-promises">
            <li>Charged only if the result passes kell&apos;s quality check</li>
            <li>Free retry, and a refund if it fails twice</li>
            <li>Secure checkout</li>
          </ul>
        </>
      )}
    </section>
  );
}

/** A human byte size for an artefact ("412 KB"), or "" when unknown — never "0 B" for something that exists. */
function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export default function WayPage({ id }: { id: string }) {
  const [load, setLoad] = useState<Load>({ kind: "loading" });

  useEffect(() => {
    let live = true;
    (async () => {
      // PUBLIC BY DEFAULT. A Way page is a sales page: a reader must be able to see the artefact and the price
      // before deciding to sign in. So this always fetches, and sends the token only when there is one — the token
      // upgrades the answer (adding `purchase_status` for this person) rather than being the price of admission.
      const token = await getAccessToken();
      try {
        let res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(id)}`, {
          headers: { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        });
        // If a signed-in visitor's token is stale/expired, retry anonymously so a public Way still loads instead of
        // wrongly telling them the Way is private.
        if (res.status === 401 && token) {
          res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(id)}`, {
            headers: { Accept: "application/json" },
          });
        }
        if (!live) return;
        if (res.status === 404) return setLoad({ kind: "missing" });
        // 401 is not a wall any more. It means the server has no public view of this Way, which is the one case
        // where signing in is genuinely required — and it is now a nudge inside a page that still explains itself,
        // not a blank screen.
        if (res.status === 401) return setLoad({ kind: "sign-in-required" });
        if (!res.ok) return setLoad({ kind: "error", message: `The server answered ${res.status}.` });
        const body = await res.json();
        // The route answers {submission: {...}} on some paths and the object itself on others; accept both
        // rather than guessing, so a shape change cannot silently render an empty page.
        const way: Submission | undefined = body?.submission ?? (body?.id ? body : undefined);
        if (!way?.id) return setLoad({ kind: "missing" });
        setLoad({ kind: "ok", way });
        // "More like this" for anyone, signed in or not: the public catalogue narrowed by this Way's
        // own goal, then — when that goal is unique — other published Ways. Every tile names its
        // relation, and a failure here must never take the Way page down.
        if (!way.similar?.length) {
          type CatalogueRow = { id?: string; goal_name?: string; description?: string; price_paise?: number | null; price_currency?: string | null; thumb_url?: string | null };
          const pick = (rows: CatalogueRow[], relation: string): WaySibling[] =>
            rows
              .filter((r) => r?.id && r.id !== way.id)
              .slice(0, 10)
              .map((r) => ({
                id: String(r.id),
                goal_name: r.goal_name || "Untitled Way",
                description: r.description || "",
                relation,
                thumb_url: r.thumb_url ?? null,
                price_paise: r.price_paise ?? null,
                price_currency: r.price_currency ?? "INR",
              }));
          try {
            const q = encodeURIComponent(String(way.goal_name || "").slice(0, 80));
            let res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/public?q=${q}&limit=12`, {
              headers: { Accept: "application/json" },
            });
            let rows = res.ok ? (await res.json())?.ways : null;
            let siblings = Array.isArray(rows) ? pick(rows, "same Goal") : [];
            if (!siblings.length) {
              res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/public?limit=12`, {
                headers: { Accept: "application/json" },
              });
              rows = res.ok ? (await res.json())?.ways : null;
              siblings = Array.isArray(rows) ? pick(rows, "another published Way") : [];
            }
            if (live && siblings.length) setLoad({ kind: "ok", way: { ...way, similar: siblings } });
          } catch { /* the rail simply does not appear */ }
        }
      } catch {
        if (live) setLoad({ kind: "error", message: "Could not reach the server." });
      }
    })();
    return () => {
      live = false;
    };
  }, [id]);

  if (load.kind === "loading") {
    return (
      <section className="kwm page-hero frame grid">
        <p className="kwm-muted" role="status">
          Loading the Way…
        </p>
      </section>
    );
  }

  if (load.kind === "sign-in-required") {
    // The one case that still needs an account: the server has no public view of this Way. Say why, and keep the
    // door where the person already is rather than dumping them at a blank sign-in screen.
    return (
      <section className="kwm page-hero frame grid">
        <div className="kwm-notice">
          <p>
            This Way is not public yet, so its record is only readable to the person who owns it.{" "}
            <Link href={`/sign-in?redirect=${encodeURIComponent(`/way/${id}`)}`}>Sign in</Link> to read it.
          </p>
          <p className="kwm-small kwm-muted">
            Ways that are published are readable by anyone, without an account — the output and the price come
            first, because that is what a buyer needs to decide.
          </p>
        </div>
      </section>
    );
  }

  if (load.kind === "missing" || load.kind === "error") {
    return (
      <section className="kwm page-hero frame grid">
        <div className="kwm-notice" data-tone="bad">
          <p>
            {load.kind === "missing"
              ? "No Way with that id — it may have been withdrawn, or the link may be from another account."
              : load.message}
          </p>
          <p className="kwm-muted">
            Ways are listed on <Link href="/submit">Submit a Way</Link>.
          </p>
        </div>
      </section>
    );
  }

  const { way } = load;
  return <WayCard way={way} />;
}

/**
 * The page body itself, given the Way. Split from the loader so a preview (or a test) can render the real
 * layout from a payload without a signed-in fetch — there is still exactly one implementation of the layout.
 */
export function WayCard({ way }: { way: Submission }) {
  // Buying state lives in the card, not the loader: it is about this Way's price, and it must not survive a
  // reload as if the purchase had happened.
  const [buying, setBuying] = useState(false);
  const [buyError, setBuyError] = useState<string | null>(null);
  /** A `422 InputExceedsTier` from the checkout: shown as numbers, not as a failure. */
  const [tierLimit, setTierLimit] = useState<TierLimit | null>(null);
  // "Raise an objection": one dialog, opened about the Way.
  const [objecting, setObjecting] = useState<ObjectionTarget | null>(null);
  // The review summary, read once by the Reviews section and shown under the title.
  const [rating, setRating] = useState<{ average: number | null; count: number } | null>(null);
  // Sizes and their prices come from the backend's quote (measured costs, db/234); until it answers, or for a Way
  // without tiers, the Way's own single price stands.
  const [tiers, setTiers] = useState<PriceTier[] | null>(null);
  const [tier, setTier] = useState(0);
  const [runs, setRuns] = useState(1);
  const currency = way.price_currency ?? "INR";
  const basePrice = priceLabel(way.price_paise, currency);
  const unitPaise = tiers && tiers[tier] ? tiers[tier].price_paise : (way.price_paise ?? null);
  const price = basePrice && unitPaise
    ? priceLabel(unitPaise, currency) ?? basePrice
    : basePrice;
  const totalPrice = unitPaise
    ? priceLabel(unitPaise * runs, currency) ?? price ?? ""
    : price ?? "";
  const runsRemaining = typeof way.runs_remaining === "number"
    ? way.runs_remaining
    : (way.purchase_status === "paid" || way.licence_status === "purchased" ? 1 : 0);
  const hasRuns = runsRemaining > 0;
  const output = way.output ?? null;

  useEffect(() => {
    if (!basePrice) return;                     // free Ways have nothing to quote
    let live = true;
    fetch(`${MCP_ORIGIN}/v1/procedures/${encodeURIComponent(way.parent_procedure_id ?? way.id)}/quote`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ procedure_row_id: way.id }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((q) => {
        if (live && q && Array.isArray(q.tiers) && q.tiers.length) setTiers(q.tiers as PriceTier[]);
      })
      .catch(() => {});                          // the single price still shows; buying still works
    return () => { live = false; };
  }, [way.id, way.parent_procedure_id, basePrice]);

  function pickTier(i: number) {
    if (i === tier) return;
    tierGen.current += 1;                 // invalidate any checkout already being prepared for the old tier
    setTier(i);
    // A prepared checkout is for the old size's amount: drop it so the next one is made for this size.
    checkout.current = null;
    setReadyUrl(null);
    setBuyError(null);
    setTierLimit(null);
  }

  function changeRuns(next: number) {
    const clamped = Math.max(1, Math.min(100, Math.floor(next) || 1));
    if (clamped === runs) return;
    tierGen.current += 1;                 // invalidate any checkout prepared for the old run count
    setRuns(clamped);
    checkout.current = null;
    setReadyUrl(null);
    setBuyError(null);
    setTierLimit(null);
  }

  // The hosted checkout is created ahead of the click: a Razorpay link takes about five seconds to
  // make, so hover/focus starts the request and the click only redirects. One in-flight promise is
  // shared, so a fast hover-then-click never opens two purchases.
  const checkout = useRef<Promise<{ url: string | null; error: string | null }> | null>(null);
  // A prewarm for tier A must never redirect a click made after switching to tier B (S09 3A.3).
  const tierGen = useRef(0);
  const [readyUrl, setReadyUrl] = useState<string | null>(null);

  async function openCheckout(): Promise<{ url: string | null; error: string | null }> {
    const token = await getAccessToken();
    if (!token) return { url: null, error: null };          // buy() sends them to sign-in
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), 25000);
    try {
      const payload: Record<string, unknown> = {
        procedure_row_id: way.id,
        runs,
        buy_more: hasRuns,
      };
      if (tiers && tiers.length > 1) payload.tier = tier;
      const res = await fetch(`${MCP_ORIGIN}/v1/procedures/${encodeURIComponent(way.parent_procedure_id ?? way.id)}/purchase`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify(payload),
        signal: stop.signal,
      });
      if (res.status === 404 || res.status === 501) {
        return { url: null, error: "Buying is not open yet on this server. You have not been charged." };
      }
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        // A tier refusal is not a generic payment error: it names two numbers and possibly a larger size.
        const limit = tierLimitFrom(body);
        if (limit) {
          setTierLimit(limit);
          return { url: null, error: null };
        }
        const message = body?.error?.message || body?.error || body?.detail;
        return { url: null, error: String(message || `The server answered ${res.status}. You have not been charged.`) };
      }
      const url = body?.checkout_url || body?.redirect_url;
      return typeof url === "string" && url
        ? { url, error: null }
        : { url: null, error: "The payment could not be opened. You have not been charged." };
    } catch (err) {
      return {
        url: null,
        error: err instanceof DOMException && err.name === "AbortError"
          ? "The payment page took too long to open. You have not been charged; try again."
          : "Could not reach the server. You have not been charged.",
      };
    } finally {
      clearTimeout(timer);
    }
  }

  function prewarm() {
    if (readyUrl || checkout.current) return;
    const gen = tierGen.current
    checkout.current = openCheckout();
    checkout.current
      .then((r) => {
        if (r.url && gen === tierGen.current) setReadyUrl(r.url)
        else if (gen === tierGen.current) checkout.current = null   // a transient failure retries on the next hover
      })
      .catch(() => { if (gen === tierGen.current) checkout.current = null });
  }

  async function buy() {
    setBuying(true);
    setBuyError(null);
    setTierLimit(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        // A signed-out reader is a legitimate visitor to a sales page: buying needs an account, so send
        // them through sign-in and back to this exact Way rather than losing them to an error line.
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(`/way/${way.id}`)}`);
        return;
      }
      if (readyUrl) {
        window.location.assign(readyUrl);
        return;
      }
      if (!checkout.current) checkout.current = openCheckout();
      let result = await checkout.current;
      if (!result.url && !result.error) result = await openCheckout();
      if (result.url) {
        window.location.assign(result.url);
        return;
      }
      setBuyError(result.error || "The payment could not be opened. You have not been charged.");
    } catch {
      setBuyError("Could not reach the server. You have not been charged.");
    } finally {
      setBuying(false);
    }
  }
  const status = STATUS_COPY[way.status] ?? { label: way.status, tone: "quiet" };
  const steps = [...(way.steps || [])].sort((a, b) => a.order - b.order);
  const runnable = way.status === "approved" || way.status === "ai_approved";
  // A priced Way the reader has not bought: the page must not offer a run it cannot deliver.
  const needsPurchase = !!price && !hasRuns;

  return (
    <section className="kwm wp frame grid">
      {way.hidden && (
        <div className="kwm-notice way-hidden-note" data-tone="bad" role="status">
          <p>{way.hidden_reason || "Hidden while our team reviews an objection."}</p>
          <p className="kwm-small kwm-muted">
            Only you can see this page right now. It is off the catalogue and cannot be run until the review is done.
          </p>
        </div>
      )}

      {/* Primary 2-column hero: Example output takes the majority of the viewport on the top left,
          while the Run / Buy box, left-aligned Title + Creator details, and About sit in the right sidebar. */}
      <div className="wp-top">
        <div className="wp-output-stage" aria-label="Example output">
          {output && (
            <section className="kwm-card kwm-output wp-output-card" aria-labelledby="kwm-output-h">
              <h2 id="kwm-output-h">Example output</h2>
              <div className="kwm-output-body">
                <a className="kwm-output-preview" href={output.url} target="_blank" rel="noopener noreferrer">
                  {output.thumb_url ? (
                    <img src={output.thumb_url} alt={`${output.title || "Output"} — first page`} loading="lazy" width={320} height={226} />
                  ) : (
                    <span className="kwm-output-fallback" aria-hidden="true">
                      {output.kind === "pdf" ? "PDF" : (output.kind || "FILE").toUpperCase()}
                    </span>
                  )}
                </a>
                <div className="kwm-output-meta">
                  <b>{output.title || way.goal_name}</b>
                  <span className="kwm-small kwm-muted">
                    {(output.kind || "file").toUpperCase()}
                    {output.page_count ? ` · ${output.page_count} page${output.page_count === 1 ? "" : "s"}` : ""}
                    {typeof output.size_bytes === "number" ? ` · ${formatBytes(output.size_bytes)}` : ""}
                  </span>
                  <p>
                    <a className="kwm-cta" href={output.url} target="_blank" rel="noopener noreferrer">
                      {output.kind === "pdf" ? "Open the PDF" : "Open the example"}
                    </a>
                  </p>
                </div>
              </div>
            </section>
          )}

          {way.sample_run && (Object.keys(way.sample_run.inputs || {}).length > 0 || way.sample_run.preview || way.sample_run.content || way.sample_run.html || (way.sample_run.outputs && way.sample_run.outputs.length > 0)) ? (
            <section className="kwm-card kwm-output wp-output-card" aria-labelledby="kwm-example-run-h">
              <h2 id="kwm-example-run-h">Example output</h2>
              {Object.keys(way.sample_run.inputs || {}).length > 0 && (
                <div className="wp-example-inputs">
                  <p className="kwm-small kwm-muted wp-example-inputs-label">Example inputs used</p>
                  <dl className="wp-example-inputs-list">
                    {Object.entries(way.sample_run.inputs).map(([k, v]) => (
                      <div key={k} className="wp-example-input-row">
                        <dt className="kwm-muted">{k}</dt>
                        <dd>{v}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}
              {(way.sample_run.content || way.sample_run.html || way.sample_run.preview) && (
                <ExampleOutputCanvas title={way.goal_name} example={way.sample_run} />
              )}
            </section>
          ) : !output ? (
            <section className="kwm-card kwm-output wp-output-card wp-output-empty" aria-labelledby="kwm-example-empty-h">
              <h2 id="kwm-example-empty-h">Example output</h2>
              <p className="kwm-small kwm-muted">
                No example run output yet. Once an example run completes for this version, its deliverable will appear here.
              </p>
            </section>
          ) : null}
        </div>

        <aside className="wp-sidebar" aria-label="Run, title, and creator details">
          <div className="wp-buy" aria-label="Run or buy">
            {tierLimit && (
              <TierLimitBanner
                limit={tierLimit}
                onUpgrade={() => {
                  const next = typeof tierLimit.upgrade_tier === "number" ? tierLimit.upgrade_tier : tier + 1;
                  setTierLimit(null);
                  if (tiers && next >= 0 && next < tiers.length) pickTier(next);
                }}
              />
            )}
            {price ? (
              <PriceBlock
                way={way}
                unitPrice={price}
                totalPrice={totalPrice}
                runs={runs}
                onRunsChange={changeRuns}
                runsRemaining={runsRemaining}
                onBuy={buy}
                onWarm={prewarm}
                busy={buying}
                error={buyError}
                tiers={tiers}
                tier={tier}
                onTier={pickTier}
                currency={currency}
                run={runnable && !needsPurchase ? <OpenInRoom wayId={way.id} label="Run this" /> : null}
              />
            ) : (
              <section className="kwm-price wp-free">
                <div className="wp-bar-row">
                  <div className="wp-bar-primary">
                    {runnable ? (
                      <OpenInRoom wayId={way.id} label="Run this" />
                    ) : (
                      <p className="kwm-small kwm-muted">Not open for runs yet.</p>
                    )}
                    <span className="wp-runs-badge" data-tone="good">Free · Unlimited runs</span>
                  </div>
                </div>
              </section>
            )}
          </div>

          <header className="wp-head">
            <div className="wp-titlelock">
              <PersonAvatar
                sub={way.creator?.sub ?? undefined}
                selfSub=""
                initials={initialsOf(way.creator?.display_name || way.creator?.username || "kell")}
                photoUrl={way.creator?.sub ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(way.creator.sub)}/photo` : null}
                className="wp-avatar"
              />
              <div className="wp-titlecopy">
                <h1 className="wp-title">{way.goal_name}</h1>
                <p className="wp-byline">
                  {way.creator?.display_name || (way.creator?.username ? `@${way.creator.username}` : "kell creator")}
                  {way.creator?.display_name && way.creator?.username && (
                    <span className="wp-handle">@{way.creator.username}</span>
                  )}
                </p>
                <span className="caption">{way.mode_label || way.mode}</span>
              </div>
            </div>
            <p className="wp-sub">
              {rating && rating.count > 0 ? (
                <a href="#kwm-reviews-h" className="wp-rating">
                  <Stars value={rating.average ?? 0} /> <b>{(rating.average ?? 0).toFixed(1)}</b>
                  <span className="kwm-muted"> · {rating.count} review{rating.count === 1 ? "" : "s"}</span>
                </a>
              ) : (
                <span className="kwm-muted">No reviews yet</span>
              )}
            </p>
            <ul className="wp-facts" aria-label="About this Way">
              <li>{way.mode_label || way.mode}</li>
              {(way.step_count ?? steps.length) > 0 && <li>{way.step_count ?? steps.length} steps</li>}
              <li>{status.label}</li>
            </ul>
          </header>

          <section className="wp-about" aria-labelledby="wp-about-h">
            <h2 id="wp-about-h">About this Way</h2>
            <p>{way.description || way.goal_name}</p>
            <div className="wp-actions">
              <Link className="wp-link" href={`/studio?fork=${encodeURIComponent(way.id)}`}>
                Fork &amp; Remix in Studio
              </Link>
              <ReportMenu hasThumbnail={false} onPick={(t) => setObjecting(t)} />
              <Suggest wayId={way.id} />
            </div>
          </section>
        </aside>
      </div>

      <ObjectionDialog
        wayId={way.id}
        wayName={way.goal_name}
        open={objecting !== null}
        initialTarget={objecting ?? "way"}
        hasThumbnail={false}
        onClose={() => setObjecting(null)}
      />

      {/* The creator's own view: what buyers suggested (never shown to anyone else). */}
      {way.can_edit_thumbnail && (
        <CreatorSuggestions wayId={way.id} />
      )}

      <Reviews submissionId={way.id} onSummary={setRating} />

      <WayRail items={way.similar ?? []} wayId={way.id} />

      {way.message && <p className="kwm-small kwm-muted">Note from kell: {way.message}</p>}
    </section>
  );
}

/** One "Report" button; inside it, what is being reported (owner, 2026-12-04). */
function ReportMenu({ hasThumbnail, onPick }: { hasThumbnail: boolean; onPick: (t: ObjectionTarget) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", close); };
  }, [open]);
  const pick = (t: ObjectionTarget) => { setOpen(false); onPick(t); };
  return (
    <div className="wp-menu" ref={ref}>
      <button type="button" className="wp-link" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        Report
      </button>
      {open && (
        <div className="wp-menu-list" role="menu">
          {hasThumbnail && <button type="button" role="menuitem" onClick={() => pick("thumbnail")}>The thumbnail</button>}
          <button type="button" role="menuitem" onClick={() => pick("way")}>This Way</button>
        </div>
      )}
    </div>
  );
}

/** "Propose an improvement": a private note to the Way's creator, emailed to them (backend db/237). */
function Suggest({ wayId }: { wayId: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent">("idle");
  const [error, setError] = useState<string | null>(null);
  async function send(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    const token = await getAccessToken();
    if (!token) { window.location.assign(`/sign-in?redirect=${encodeURIComponent(`/way/${wayId}`)}`); return; }
    setState("sending");
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/suggestions`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ body: text }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) { setError(String(body?.error?.message || body?.error || `The server answered ${res.status}.`)); setState("idle"); return; }
      setText(""); setState("sent");
    } catch { setError("Could not reach the server."); setState("idle"); }
  }
  if (!open) {
    return <button type="button" className="wp-link" onClick={() => { setOpen(true); setState("idle"); }}>Propose an improvement</button>;
  }
  return (
    <form className="wp-suggest" onSubmit={send}>
      <label htmlFor={`wp-suggest-${wayId}`}>What would make this Way better? It goes to its creator.</label>
      <textarea id={`wp-suggest-${wayId}`} value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={2000}
        placeholder="For example: let me choose the citation style." />
      {error && <p className="kwm-small kwm-reject">{error}</p>}
      {state === "sent" && <p className="kwm-small kwm-muted" role="status">Sent to the creator. Thank you.</p>}
      <div className="wp-suggest-row">
        <button type="submit" className="kwm-cta" disabled={state === "sending" || text.trim().length < 10}>
          {state === "sending" ? "Sending…" : "Send to the creator"}
        </button>
        <button type="button" className="wp-link" onClick={() => setOpen(false)}>Close</button>
      </div>
    </form>
  );
}

type ThumbSuggestion = { id: string; note: string; reason: string; created_at: string; image: string };

/** The creator's suggestions from buyers, on their own Way page. Hidden when there are none or it is not theirs. */
function CreatorSuggestions({ wayId, onThumb }: {
  wayId: string;
  onThumb?: (next: { thumb_url?: string | null; thumb_source?: string | null; thumbnail?: ThumbnailState }) => void;
}) {
  const [items, setItems] = useState<{ id: string; body: string; created_at: string; new: boolean }[] | null>(null);
  const [thumbs, setThumbs] = useState<ThumbSuggestion[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  useEffect(() => {
    let live = true;
    (async () => {
      const token = await getAccessToken();
      if (!token) return;
      const auth = { Accept: "application/json", Authorization: `Bearer ${token}` };
      try {
        const [textRes, thumbRes] = await Promise.all([
          fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/suggestions`, { headers: auth }),
          fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/thumbnail/suggestions`, { headers: auth }),
        ]);
        if (!live) return;
        if (textRes.ok) {
          const body = await textRes.json();
          setItems(Array.isArray(body?.suggestions) ? body.suggestions : []);
        } else setItems([]);
        if (thumbRes.ok) {
          const body = await thumbRes.json();
          setThumbs(Array.isArray(body?.suggestions) ? body.suggestions : []);
        } else setThumbs([]);
      } catch {
        if (live) { setItems([]); setThumbs([]); }
      }
    })();
    return () => { live = false; };
  }, [wayId]);

  async function decide(id: string, accept: boolean) {
    const token = await getAccessToken();
    if (!token) return;
    setBusy(id);
    setError("");
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/thumbnail-suggestions/${encodeURIComponent(id)}`, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ accept }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(body?.error?.message || body?.error || `The server answered ${res.status}.`);
        return;
      }
      setThumbs((prev) => (prev ? prev.filter((s) => s.id !== id) : prev));
      if (accept && body?.thumbnail) onThumb?.(body);
    } catch {
      setError("Could not reach the server. Nothing was changed.");
    } finally {
      setBusy("");
    }
  }

  const hasText = !!items && items.length > 0;
  const hasThumbs = !!thumbs && thumbs.length > 0;
  if (!hasText && !hasThumbs && !error) return null;
  return (
    <section className="kwm-card" aria-labelledby="wp-sugg-h">
      <h2 id="wp-sugg-h">Suggestions from users</h2>
      {hasText && (
        <ul className="kwm-review-list">
          {items!.map((s) => (
            <li key={s.id} className="kwm-review">
              <div className="kwm-review-head">
                {s.new && <span className="kwm-badge" data-tone="good">new</span>}
                <span className="kwm-small kwm-muted">{new Date(s.created_at).toLocaleDateString()}</span>
              </div>
              <p>{s.body}</p>
            </li>
          ))}
        </ul>
      )}
      {hasThumbs && (
        <>
          <h3 className="wp-sugg-sub">Suggested pictures</h3>
          <ul className="wp-sugg-thumbs">
            {thumbs!.map((s) => (
              <li key={s.id}>
                <img src={s.image} alt="Thumbnail suggested by a user" />
                {s.note && <p>{s.note}</p>}
                {s.reason && <p className="kwm-small kwm-muted">{s.reason}</p>}
                <div className="wp-sugg-actions">
                  <button type="button" className="kwm-cta" disabled={busy === s.id}
                    onClick={() => void decide(s.id, true)}>
                    {busy === s.id ? "Working." : "Use this picture"}
                  </button>
                  <button type="button" className="wp-link" disabled={busy === s.id}
                    onClick={() => void decide(s.id, false)}>
                    Dismiss
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      {error && <p className="kwm-small kwm-reject" role="alert">{error}</p>}
    </section>
  );
}

/** Forks & related Ways placed right beside the original so buyers can compare alternatives and specializations. */
function WayRail({ items, wayId }: { items: WaySibling[]; wayId: string }) {
  if (items.length === 0) return null;
  return (
    <section className="kwm-card wp-more" aria-labelledby="kwm-similar-h">
      <div className="wp-more-head">
        <h2 id="kwm-similar-h">Forks &amp; Related Ways</h2>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <Link href={`/studio?fork=${encodeURIComponent(wayId)}`}>Fork this Way →</Link>
          <Link href="/task">Browse all</Link>
        </div>
      </div>
      <ul className="wp-more-list">
        {items.slice(0, 8).map((s) => {
          const p = priceLabel(s.price_paise, s.price_currency ?? "INR");
          return (
            <li key={s.id}>
              <a href={`/way/${encodeURIComponent(s.id)}`} className="wp-more-card">
                <WayThumb url={s.thumb_url ?? null} title={s.goal_name} className="wp-more-thumb" />
                <b>{s.goal_name}</b>
                <span className="kwm-small kwm-muted">{p ?? "Free"}</span>
              </a>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

type Review = {
  id: string;
  author_name?: string | null;
  rating: number;
  body: string;
  created_at?: string;
};

function Stars({ value }: { value: number }) {
  const n = Math.max(0, Math.min(5, Math.round(value)));
  return (
    <span className="kwm-stars" aria-label={`${n} out of 5`}>
      <span aria-hidden="true">{"★".repeat(n)}{"☆".repeat(5 - n)}</span>
    </span>
  );
}

/**
 * Reviews on a Way. Opinion, kept in its own table and its own section: a rating never moves a success
 * rate. The list is public; writing one needs a kell account, because an anonymous review is not a
 * review. Posting again edits your earlier review rather than adding a second.
 */
function Reviews({ submissionId, onSummary }: { submissionId: string; onSummary?: (s: { average: number | null; count: number }) => void }) {
  const [hover, setHover] = useState(0);
  const [data, setData] = useState<{ reviews: Review[]; count: number; average: number | null } | null>(null);
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  const [rating, setRating] = useState(0);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function load() {
    try {
      const res = await fetch(
        `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(submissionId)}/reviews`,
        { headers: { Accept: "application/json" } },
      );
      if (!res.ok) { setLoadError(`Reviews could not be loaded (${res.status}).`); return; }
      const body = await res.json();
      const next = {
        reviews: Array.isArray(body?.reviews) ? body.reviews : [],
        count: Number(body?.count || 0),
        average: typeof body?.average === "number" ? body.average : null,
      };
      setData(next);
      setLoadError(null);
      onSummary?.({ average: next.average, count: next.count });
    } catch {
      // An explicit failure, not a permanent "Loading…": the rest of the page is still usable (S09 3A.3).
      setLoadError("Reviews could not be loaded. Check your connection and reload.");
    }
  }

  useEffect(() => {
    let live = true;
    (async () => {
      const token = await getAccessToken();
      if (!live) return;
      setSignedIn(!!token);
      await load();
    })();
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [submissionId]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    if (rating < 1) { setError("choose a rating from 1 to 5"); return; }
    if (text.trim().length < 3) { setError("write a sentence or two about the output"); return; }
    const token = await getAccessToken();
    if (!token) {
      window.location.assign(`/sign-in?redirect=${encodeURIComponent(`/way/${submissionId}`)}`);
      return;
    }
    setSending(true);
    try {
      const res = await fetch(
        `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(submissionId)}/reviews`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({ rating, body: text }),
        },
      );
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        const message = body?.error?.message || body?.error || body?.detail;
        setError(String(message || `The server answered ${res.status}.`));
        return;
      }
      setRating(0);
      setText("");
      setSaved(true);
      await load();
    } catch {
      setError("Could not reach the server.");
    } finally {
      setSending(false);
    }
  }

  const average = data?.average ?? null;
  const count = data?.count ?? 0;
  const bodyId = `kwm-review-body-${submissionId}`;

  return (
    <section className="kwm-card kwm-reviews" aria-labelledby="kwm-reviews-h" id="reviews">
      <h2 id="kwm-reviews-h">Reviews</h2>
      {average !== null ? (
        <p className="kwm-review-summary">
          <Stars value={average} /> <b>{average.toFixed(1)}</b>{" "}
          <span className="kwm-muted">from {count} review{count === 1 ? "" : "s"}</span>
        </p>
      ) : (
        <p className="kwm-muted">No reviews yet. If you have run this Way, say what the output was like.</p>
      )}

      {loadError ? (
        <p className="kwm-small" role="alert">{loadError} <button type="button" className="link-btn" onClick={() => void load()}>Try again</button></p>
      ) : data === null ? (
        <p className="kwm-small kwm-muted" role="status">Loading reviews…</p>
      ) : data.reviews.length > 0 ? (
        <ul className="kwm-review-list">
          {data.reviews.map((r) => (
            <li key={r.id} className="kwm-review">
              <div className="kwm-review-head">
                <b>{r.author_name || "kell user"}</b>
                <Stars value={r.rating} />
                {r.created_at && (
                  <span className="kwm-small kwm-muted">{new Date(r.created_at).toLocaleDateString()}</span>
                )}
              </div>
              <p>{r.body}</p>
            </li>
          ))}
        </ul>
      ) : null}

      {signedIn === false ? (
        <p className="kwm-small">
          <Link href={`/sign-in?redirect=${encodeURIComponent(`/way/${submissionId}`)}`}>Sign in</Link> to review this Way.
        </p>
      ) : signedIn ? (
        <form className="kwm-review-form" onSubmit={submit}>
          <fieldset className="kwm-rating">
            <legend className="kwm-k">Your rating</legend>
            {/* Every star up to the chosen one lights, and hovering previews it (owner, 2026-12-04: clicking the 5th lit only
                the 5th). */}
            <div className="kwm-rating-row" onMouseLeave={() => setHover(0)}>
              {[1, 2, 3, 4, 5].map((n) => (
                <button
                  key={n}
                  type="button"
                  className="kwm-star"
                  aria-label={`${n} star${n === 1 ? "" : "s"}`}
                  aria-pressed={rating === n}
                  data-on={n <= (hover || rating) || undefined}
                  onMouseEnter={() => setHover(n)}
                  onFocus={() => setHover(n)}
                  onBlur={() => setHover(0)}
                  onClick={() => setRating(n)}
                >
                  ★
                </button>
              ))}
            </div>
          </fieldset>
          <label className="kwm-k" htmlFor={bodyId}>What was the output like?</label>
          <textarea
            id={bodyId}
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={4000}
            rows={4}
            placeholder="One or two sentences: what you asked for, and whether the output was usable."
          />
          {error && <p className="kwm-small kwm-reject">{error}</p>}
          {saved && !error && <p className="kwm-small kwm-muted">Saved — your review is shown above.</p>}
          <p>
            <button type="submit" className="kwm-cta" disabled={sending} aria-busy={sending || undefined}>
              {sending ? "Saving…" : "Post review"}
            </button>
          </p>
        </form>
      ) : null}
    </section>
  );
}

/**
 * The run lives in a room, not on this page (docs/blinkit/presentation_rooms.md).
 *
 * A Way's steps are a presentation a person moves through one screen at a time, with the room list beside it and
 * other Ways on the right. That is a different surface from a marketing page, so the Way page hands over: this
 * creates (or finds) the room for a paid Way and takes them there.
 *
 * It does NOT start the run. The room asks for the inputs the Way declares and waits for Start, because the first
 * press is the one that spends the output they paid for.
 */
function OpenInRoom({ wayId, label = "Run it" }: { wayId: string; label?: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = async () => {
    setBusy(true);
    setError(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        setError("Sign in to run this Way.");
        return;
      }
      const res = await fetch(`${MCP_ORIGIN}/v1/rooms/from-way`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ submission_id: wayId }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body?.error?.message || body?.error || `the server answered ${res.status}`);
      router.push(`/chat?room=${encodeURIComponent(body.room_id)}&way=${encodeURIComponent(wayId)}`);
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button type="button" className="kwm-cta wp-cta" onClick={open} disabled={busy}>
        {busy ? "Opening…" : label}
      </button>
      {error ? <p className="kwm-small kwm-muted">{error}</p> : null}
    </>
  );
}

