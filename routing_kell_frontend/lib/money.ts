/**
 * Canonical currency & paise formatting helpers for routing_kell_frontend.
 *
 * Replaces 8 ad-hoc INR/paise formatters across the codebase so every surface uses:
 * - `₹` (never `"Rs "`)
 * - Indian digit grouping (`en-IN`, e.g. `₹1,25,000` or `₹1,250.50`)
 * - Exact paise without silent rounding when a paise remainder exists
 */

const INR_WHOLE = new Intl.NumberFormat("en-IN", {
  maximumFractionDigits: 0,
});

const INR_EXACT = new Intl.NumberFormat("en-IN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const USD_EXACT = new Intl.NumberFormat("en-US", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/**
 * Format integer paise as Indian Rupees (`₹`).
 *
 * - `alwaysDecimals = false` (default): whole rupees print without `.00` (`₹1,250`);
 *   fractional rupees print exact 2 decimals WITH `en-IN` grouping (`₹1,250.50`).
 * - `alwaysDecimals = true`: always prints 2 decimals (`₹1,250.00`), for ledgers/statements.
 * - `zeroLabel`: returned when `paise` is null/undefined/<= 0 (e.g. `"Free"`, `"₹0.00"`, or `null`).
 */
export function formatInrPaise(
  amountPaise: number | null | undefined,
  opts?: { alwaysDecimals?: boolean; zeroLabel?: string | null },
): string | null {
  const zeroLabel = opts?.zeroLabel !== undefined ? opts.zeroLabel : null;
  if (amountPaise == null || !Number.isFinite(amountPaise) || amountPaise < 0) {
    return zeroLabel;
  }
  if (amountPaise === 0) {
    return zeroLabel;
  }
  const rupees = amountPaise / 100;
  if (opts?.alwaysDecimals || !Number.isInteger(rupees)) {
    return `₹${INR_EXACT.format(rupees)}`;
  }
  return `₹${INR_WHOLE.format(rupees)}`;
}

/**
 * Format integer minor units (paise for INR, cents for USD) in the given ISO currency.
 */
export function formatMinorUnits(
  amountMinor: number | null | undefined,
  currency = "INR",
  opts?: { alwaysDecimals?: boolean; zeroLabel?: string | null },
): string | null {
  const zeroLabel = opts?.zeroLabel !== undefined ? opts.zeroLabel : null;
  if (amountMinor == null || !Number.isFinite(amountMinor) || amountMinor <= 0) {
    return zeroLabel;
  }
  const code = (currency || "INR").toUpperCase();
  if (code === "INR") {
    return formatInrPaise(amountMinor, opts);
  }
  if (code === "USD") {
    return `$${USD_EXACT.format(amountMinor / 100)}`;
  }
  return `${(amountMinor / 100).toFixed(2)} ${code}`;
}

/** Format a USD per-million-token pair (`$0.50 / $1.50 per MTok`). */
export function formatModelMtokUsd(
  inputPerMtok: number | null | undefined,
  outputPerMtok: number | null | undefined,
  emptyLabel = "Managed",
): string {
  const inp = Number(inputPerMtok ?? 0);
  const out = Number(outputPerMtok ?? 0);
  if ((!Number.isFinite(inp) || inp <= 0) && (!Number.isFinite(out) || out <= 0)) {
    return emptyLabel;
  }
  return `$${inp.toFixed(2)} / $${out.toFixed(2)} per MTok`;
}
