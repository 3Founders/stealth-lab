"use client";

/**
 * "This input is larger than the output you bought" (S05 §3.8), as a banner rather than a dead end.
 *
 * The server fails closed: `422 InputExceedsTier` with `{measured, size_limit, unit, upgrade_tier}` and never starts
 * an uncapped run. A person needs to see the two numbers side by side — what they supplied, what their tier covers —
 * because "too large" alone does not tell them whether they are 10% over or 10x over. The upgrade button appears only
 * when the server names a tier to move to (`upgrade_tier`), so the page never invents an offer.
 */
export type TierLimit = {
  code: "InputExceedsTier";
  message?: string;
  measured?: number | null;
  size_limit?: number | null;
  unit?: string | null;
  upgrade_tier?: number | string | null;
};

function pick(source: Record<string, unknown> | null | undefined): TierLimit | null {
  if (!source || typeof source !== "object") return null;
  if (source.code !== "InputExceedsTier") return null;
  return {
    code: "InputExceedsTier",
    message: typeof source.message === "string" ? source.message : undefined,
    measured: typeof source.measured === "number" ? source.measured : null,
    size_limit: typeof source.size_limit === "number" ? source.size_limit : null,
    unit: typeof source.unit === "string" ? source.unit : null,
    upgrade_tier: (source.upgrade_tier as number | string | null | undefined) ?? null,
  };
}

/** The typed refusal inside a response body, whether the server wrapped it in `detail` or sent it directly. */
export function tierLimitFrom(body: unknown): TierLimit | null {
  if (!body || typeof body !== "object") return null;
  const outer = body as Record<string, unknown>;
  return pick(outer) ?? pick(outer.detail as Record<string, unknown> | undefined);
}

function amount(value?: number | null): string {
  if (value == null) return "—";
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

export default function TierLimitBanner({ limit, onUpgrade, className = "wp-tier-limit" }: {
  limit: TierLimit;
  /** Called with the tier the server named. Omitted when the caller cannot change tiers. */
  onUpgrade?: (tier: number | string) => void;
  className?: string;
}) {
  const unit = limit.unit || "units";
  const hasNumbers = limit.measured != null || limit.size_limit != null;
  return (
    <div className={className} role="alert">
      <p className="wp-tier-limit-head">This is more than this output covers</p>
      {hasNumbers && (
        <p className="wp-tier-limit-numbers">
          <span><b>{amount(limit.measured)}</b> {unit} supplied</span>
          <span aria-hidden="true">·</span>
          <span><b>{amount(limit.size_limit)}</b> {unit} covered</span>
        </p>
      )}
      <p className="wp-tier-limit-why">
        {limit.message || "Give it less, or buy the larger size. Nothing has been charged or started."}
      </p>
      {limit.upgrade_tier != null && onUpgrade && (
        <button type="button" className="wp-tier-limit-upgrade" onClick={() => onUpgrade(limit.upgrade_tier as number | string)}>
          Upgrade to the larger size
        </button>
      )}
    </div>
  );
}
