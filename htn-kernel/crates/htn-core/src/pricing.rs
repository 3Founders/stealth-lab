//! Pricing a Way from its measured cost, never by hand — the kernel-side port of
//! `backend/app/services/way_pricing.py` (docs/blinkit/marketplace_pricing_and_quality.md A2, A3, A10).
//!
//! Pure functions, no I/O: the caller hands in cost samples (from sample runs and live runs) and
//! gets back quantiles, a price floor, a per-run spending cap, size tiers and the money breakdown
//! of one sale. All money is in paise (integers) so nothing is lost to float rounding at the
//! edges; costs come in as rupees (floats) from measurement.
//!
//! ## The floor
//!
//! With `P` the GST-inclusive price:
//!
//! ```text
//! net receipts  N = P/(1+g) - f*P
//! contribution    = (1-s)*N - C            C = mean + k*(p95 - mean) + refund allowance
//! floor       P   = C / ((1-s)*(1/(1+g) - f) - m/(1+g))
//! ```
//!
//! Price on the mean plus a loading, not on p95: over many runs kell pays the mean. The tail sets
//! the spending **cap**, not the price. With few samples the loading `k` is larger, and below
//! [`MIN_SAMPLES`] the cost-estimate ceiling is used instead.
//!
//! ## Why this lives in the kernel and not only in the product
//!
//! A procedure that runs on the kernel still has to answer two questions before a step runs: what
//! may this step spend (the hold), and what may the whole run spend (the cap). Both are derived
//! from the same distribution the product prices from. Keeping the arithmetic in one place means a
//! `workspace.html` handed to an accountant replays to the same figure the product charged — the
//! same reason [`crate::escrow`] keeps a ledger of events instead of a mutable balance.
//!
//! This module computes; it does not charge. Moving money stays with the host, exactly as
//! `escrow.rs` says of itself.

use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

/// Below this a band is priced from the estimate ceiling (open_questions.md Q2).
pub const MIN_SAMPLES: usize = 10;
/// From here the loading drops to its steady value (A10.6).
pub const STEADY_SAMPLES: usize = 30;
/// No paid run sells for less than Rs 29, cloud or desktop (owner, 2026-12-04).
pub const MIN_PRICE_PAISE: i64 = 2900;

/// The terms one sale is split by. Defaults are the owner's rulings; a document may carry others.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Terms {
    /// GST on the buyer's price (to confirm with a CA, A10).
    pub gst: f64,
    /// Razorpay 2% + 18% GST on the fee, charged on the GST-inclusive price.
    pub fee: f64,
    /// The creator's share of net receipts (owner, 2026-12-03).
    pub creator: f64,
    /// Kell's target contribution, as a share of the price excluding GST.
    pub margin: f64,
    /// Expected share of runs refunded, until a Way's own rate is known.
    pub refund_rate: f64,
    /// Hard per-run spending cap = this x p99.
    pub cap_multiple: f64,
}

impl Default for Terms {
    fn default() -> Self {
        Self {
            gst: 0.18,
            fee: 0.0236,
            creator: 0.25,
            margin: 0.40,
            refund_rate: 0.03,
            cap_multiple: 1.5,
        }
    }
}

impl Terms {
    /// The divisor the floor is computed with. Non-positive means the terms cannot cover costs.
    pub fn denominator(&self) -> f64 {
        (1.0 - self.creator) * (1.0 / (1.0 + self.gst) - self.fee) - self.margin / (1.0 + self.gst)
    }
}

/// A paid price, raised to the minimum. Free (0) stays free.
pub fn at_least_min(paise: i64) -> i64 {
    if paise <= 0 {
        0
    } else {
        MIN_PRICE_PAISE.max(paise)
    }
}

/// Linear-interpolated quantile (numpy's default), `q` in `[0, 1]`.
pub fn quantile(xs: &[f64], q: f64) -> Result<f64> {
    if xs.is_empty() {
        return Err(KernelError::Pricing("no samples".into()));
    }
    let mut s: Vec<f64> = xs.to_vec();
    s.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let pos = (s.len() - 1) as f64 * q;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    Ok(s[lo] + (s[hi] - s[lo]) * (pos - lo as f64))
}

/// How much of the `p95 - mean` gap is priced in: 1.0 while samples are few, 0.5 once steady.
pub fn loading(n: usize) -> f64 {
    if n >= STEADY_SAMPLES {
        0.5
    } else {
        1.0
    }
}

/// A measured cost distribution. `from_estimate` is true when the tail came from an estimate
/// rather than from runs, which the caller should surface to the person.
#[derive(Clone, Debug, PartialEq)]
pub struct Distribution {
    pub n: usize,
    pub mean: f64,
    pub p50: f64,
    pub p95: f64,
    pub p99: f64,
    pub from_estimate: bool,
}

impl Distribution {
    /// Build from samples, or from an estimate when there are none. With fewer than
    /// [`MIN_SAMPLES`] the estimate bounds the tail and the mean is pulled halfway towards it,
    /// because a handful of runs cannot say what the expensive end looks like.
    pub fn of(costs: &[f64], estimate_high: Option<f64>) -> Result<Self> {
        let costs: Vec<f64> = costs
            .iter()
            .copied()
            .filter(|c| c.is_finite() && *c >= 0.0)
            .collect();
        if costs.is_empty() {
            let Some(high) = estimate_high else {
                return Err(KernelError::Pricing(
                    "no samples and no estimate: this Way cannot be priced yet".into(),
                ));
            };
            return Ok(Self {
                n: 0,
                mean: high,
                p50: high,
                p95: high,
                p99: high,
                from_estimate: true,
            });
        }
        let n = costs.len();
        let mean = costs.iter().sum::<f64>() / n as f64;
        let mut d = Self {
            n,
            mean,
            p50: quantile(&costs, 0.5)?,
            p95: quantile(&costs, 0.95)?,
            p99: quantile(&costs, 0.99)?,
            from_estimate: false,
        };
        if let Some(high) = estimate_high {
            if d.n < MIN_SAMPLES && high > d.p95 {
                d.p95 = high;
                d.p99 = high;
                d.mean = (d.mean + high) / 2.0;
                d.from_estimate = true;
            }
        }
        Ok(d)
    }
}

/// `C`: the cost a price has to carry per run = mean + loading x (p95 - mean) + refund allowance.
pub fn expected_cost(d: &Distribution, price_guess: f64, terms: Terms) -> f64 {
    let tail = d.mean + loading(d.n) * (d.p95 - d.mean);
    let refunds = terms.refund_rate * (price_guess + 2.0 * tail);
    tail + refunds
}

/// The lowest GST-inclusive price that carries this Way's costs at the target margin.
///
/// The refund allowance depends on the price, so it is solved by fixed point. It converges in a
/// few steps because the refund rate is small; the bound is there so a bad term cannot spin.
pub fn floor_rupees(d: &Distribution, terms: Terms) -> Result<f64> {
    let denominator = terms.denominator();
    if denominator <= 0.0 {
        return Err(KernelError::Pricing(
            "these terms leave nothing to cover costs: lower the margin or the creator share".into(),
        ));
    }
    let mut price = (d.mean + loading(d.n) * (d.p95 - d.mean)) / denominator;
    for _ in 0..20 {
        let next = expected_cost(d, price, terms) / denominator;
        if (next - price).abs() < 0.005 {
            return Ok(next);
        }
        price = next;
    }
    Ok(price)
}

/// The floor rounded UP to the next whole rupee, in paise, and never below [`MIN_PRICE_PAISE`].
pub fn floor_paise(d: &Distribution, terms: Terms) -> Result<i64> {
    let rupees = floor_rupees(d, terms)?.ceil();
    Ok(at_least_min((rupees as i64) * 100))
}

/// The hard per-run ceiling the gateway enforces: `cap_multiple x p99`.
pub fn spending_cap_rupees(d: &Distribution, terms: Terms) -> f64 {
    terms.cap_multiple * d.p99
}

/// Read the other way: what a GST-inclusive price can carry per run at the target margin (A10.2).
pub fn allowed_cost(price_rupees: f64, terms: Terms) -> f64 {
    price_rupees * terms.denominator()
}

/// Where one sale's money goes (A10.1): the buyer's price down to kell's contribution, line by line.
///
/// `net receipts` is a **subtotal**, not a flow: it is what is left after GST and the payment fee,
/// and the two lines after it (creator share, costs) are taken out of it. Sum the flow lines —
/// everything except `net receipts` — and the result is the contribution.
pub fn waterfall(price_rupees: f64, costs: &[(String, f64)], terms: Terms) -> Vec<(String, f64)> {
    let round2 = |v: f64| (v * 100.0).round() / 100.0;
    let gst = price_rupees - price_rupees / (1.0 + terms.gst);
    let fee = terms.fee * price_rupees;
    let net = price_rupees - gst - fee;
    let creator = terms.creator * net;
    let mut rows: Vec<(String, f64)> = vec![
        ("buyer pays".into(), price_rupees),
        ("GST".into(), -gst),
        ("payment fee".into(), -fee),
        ("net receipts".into(), net),
        ("creator share".into(), -creator),
    ];
    let mut left = net - creator;
    for (name, cost) in costs {
        rows.push((name.clone(), -*cost));
        left -= *cost;
    }
    rows.push(("contribution".into(), left));
    rows.into_iter().map(|(k, v)| (k, round2(v))).collect()
}

/// On the person's own computer kell saves the models and the sandbox: pass that through at cost,
/// not grossed up (A10.7). Never below [`MIN_PRICE_PAISE`].
pub fn desktop_price_paise(cloud_paise: i64, d_model_mean: f64, sandbox_mean: f64) -> i64 {
    let saved = ((d_model_mean + sandbox_mean) * 100.0).round() as i64;
    MIN_PRICE_PAISE.max(cloud_paise - saved)
}

// --------------------------------------------------------------------------------------------- tiers

/// One size band: an input measure's upper bound (None = no bound, the last tier), the
/// distribution inside it, and the price and cap derived from it.
#[derive(Clone, Debug, PartialEq)]
pub struct Tier {
    pub size_max: Option<f64>,
    pub dist: Distribution,
    pub floor_paise: i64,
    pub cap_rupees: f64,
    pub sizes: Vec<f64>,
}

/// Split `(input size, cost)` samples into at most `max_tiers` bands, breaking where cost jumps.
///
/// Candidate cuts are the size terciles; two neighbouring bands whose floors differ by less than
/// `merge_within` are merged, because a tier that does not change the price is not a tier. A band
/// needs `min_per_tier` samples of its own or it joins its neighbour. Customers see the bands as
/// limits in their own terms ("up to 20 pages"); the caller names the measure.
pub fn tiers(
    samples: &[(f64, f64)],
    max_tiers: usize,
    min_per_tier: usize,
    merge_within: f64,
    terms: Terms,
) -> Result<Vec<Tier>> {
    let mut pts: Vec<(f64, f64)> = samples
        .iter()
        .copied()
        .filter(|(s, c)| s.is_finite() && c.is_finite() && *c >= 0.0)
        .collect();
    pts.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    if pts.len() < min_per_tier {
        let costs: Vec<f64> = pts.iter().map(|(_, c)| *c).collect();
        let d = Distribution::of(&costs, None)?;
        return Ok(vec![Tier {
            size_max: None,
            floor_paise: floor_paise(&d, terms)?,
            cap_rupees: spending_cap_rupees(&d, terms),
            sizes: pts.iter().map(|(s, _)| *s).collect(),
            dist: d,
        }]);
    }
    let sizes: Vec<f64> = pts.iter().map(|(s, _)| *s).collect();
    let mut cuts = Vec::new();
    for i in 1..max_tiers {
        cuts.push(quantile(&sizes, i as f64 / max_tiers as f64)?);
    }
    let mut groups: Vec<Vec<(f64, f64)>> = vec![Vec::new(); cuts.len() + 1];
    for (s, c) in &pts {
        let bucket = cuts.iter().filter(|x| s > *x).count();
        groups[bucket].push((*s, *c));
    }
    // Too-small bands join the next (or previous) one.
    let mut merged: Vec<Vec<(f64, f64)>> = Vec::new();
    for g in groups {
        if let Some(last) = merged.last_mut() {
            if last.len() < min_per_tier {
                last.extend(g);
                continue;
            }
        }
        merged.push(g);
    }
    if merged.len() > 1 && merged.last().map(|g| g.len()).unwrap_or(0) < min_per_tier {
        let tail = merged.pop().expect("checked non-empty");
        if let Some(prev) = merged.last_mut() {
            prev.extend(tail);
        }
    }
    if merged.is_empty() {
        return Ok(vec![]);
    }
    // Bands whose prices barely differ are one tier.
    let mut out: Vec<Vec<(f64, f64)>> = vec![merged.remove(0)];
    for g in merged {
        let prev_costs: Vec<f64> = out.last().expect("non-empty").iter().map(|(_, c)| *c).collect();
        let g_costs: Vec<f64> = g.iter().map(|(_, c)| *c).collect();
        let a = floor_rupees(&Distribution::of(&prev_costs, None)?, terms)?;
        let b = floor_rupees(&Distribution::of(&g_costs, None)?, terms)?;
        if b <= a * (1.0 + merge_within) {
            out.last_mut().expect("non-empty").extend(g);
        } else {
            out.push(g);
        }
    }
    let mut result = Vec::with_capacity(out.len());
    let last = out.len() - 1;
    for (i, g) in out.iter().enumerate() {
        let costs: Vec<f64> = g.iter().map(|(_, c)| *c).collect();
        let d = Distribution::of(&costs, None)?;
        result.push(Tier {
            size_max: if i == last {
                None
            } else {
                g.iter().map(|(s, _)| *s).fold(f64::MIN, f64::max).into()
            },
            floor_paise: floor_paise(&d, terms)?,
            cap_rupees: spending_cap_rupees(&d, terms),
            sizes: g.iter().map(|(s, _)| *s).collect(),
            dist: d,
        });
    }
    // A later tier never costs less than an earlier one (a bigger input does not get cheaper).
    for i in 1..result.len() {
        result[i].floor_paise = result[i].floor_paise.max(result[i - 1].floor_paise);
    }
    Ok(result)
}

/// The tier an input of this size belongs to (preflight, A4 step 2-3).
pub fn tier_for(size: f64, ts: &[Tier]) -> Option<&Tier> {
    ts.iter().find(|t| match t.size_max {
        None => true,
        Some(max) => size <= max,
    })
}

// --------------------------------------------------------------------------------------------- tests

#[cfg(test)]
mod tests {
    use super::*;

    fn approx(a: f64, b: f64, tol: f64) {
        assert!((a - b).abs() <= tol, "{a} vs {b}");
    }

    #[test]
    fn quantile_interpolates_like_numpy() {
        let xs = [1.0, 2.0, 3.0, 4.0];
        approx(quantile(&xs, 0.0).unwrap(), 1.0, 1e-9);
        approx(quantile(&xs, 0.5).unwrap(), 2.5, 1e-9);
        approx(quantile(&xs, 1.0).unwrap(), 4.0, 1e-9);
        approx(quantile(&xs, 0.25).unwrap(), 1.75, 1e-9);
        assert!(quantile(&[], 0.5).is_err());
    }

    #[test]
    fn free_stays_free_and_paid_has_a_floor() {
        assert_eq!(at_least_min(0), 0);
        assert_eq!(at_least_min(100), MIN_PRICE_PAISE);
        assert_eq!(at_least_min(5000), 5000);
    }

    #[test]
    fn an_empty_distribution_needs_an_estimate() {
        assert!(Distribution::of(&[], None).is_err());
        let d = Distribution::of(&[], Some(12.0)).unwrap();
        assert!(d.from_estimate);
        approx(d.mean, 12.0, 1e-9);
        approx(d.p99, 12.0, 1e-9);
    }

    #[test]
    fn few_samples_borrow_the_estimate_tail() {
        let d = Distribution::of(&[1.0, 1.0, 1.0], Some(9.0)).unwrap();
        assert_eq!(d.n, 3);
        assert!(d.from_estimate);
        approx(d.p95, 9.0, 1e-9);
        approx(d.p99, 9.0, 1e-9);
        approx(d.mean, 5.0, 1e-9); // (1 + 9) / 2
    }

    #[test]
    fn steady_samples_ignore_the_estimate() {
        let costs: Vec<f64> = (0..40).map(|i| 1.0 + i as f64 * 0.1).collect();
        let d = Distribution::of(&costs, Some(100.0)).unwrap();
        assert!(!d.from_estimate);
        assert!(d.p95 < 100.0);
        approx(loading(40), 0.5, 1e-9);
        approx(loading(3), 1.0, 1e-9);
    }

    #[test]
    fn the_floor_clears_cost_at_the_target_margin() {
        let d = Distribution::of(&[2.0; 40], None).unwrap();
        let terms = Terms::default();
        let p = floor_rupees(&d, terms).unwrap();
        // At the floor, what the price can carry equals what the run is expected to cost.
        approx(allowed_cost(p, terms), expected_cost(&d, p, terms), 0.01);
    }

    #[test]
    fn the_floor_is_at_least_the_minimum_price() {
        let d = Distribution::of(&[0.01; 40], None).unwrap();
        assert_eq!(floor_paise(&d, Terms::default()).unwrap(), MIN_PRICE_PAISE);
    }

    #[test]
    fn impossible_terms_are_refused() {
        let d = Distribution::of(&[1.0; 40], None).unwrap();
        let terms = Terms { margin: 0.95, creator: 0.9, ..Terms::default() };
        assert!(floor_rupees(&d, terms).is_err());
    }

    #[test]
    fn the_cap_is_a_multiple_of_p99() {
        let d = Distribution::of(&[1.0, 2.0, 3.0, 10.0], None).unwrap();
        approx(spending_cap_rupees(&d, Terms::default()), 1.5 * d.p99, 1e-9);
    }

    #[test]
    fn the_waterfall_ends_at_its_own_sum() {
        let costs = vec![("models".to_string(), 4.0), ("tool".to_string(), 2.0)];
        let rows = waterfall(100.0, &costs, Terms::default());
        let contribution = rows.last().unwrap().1;
        // `net receipts` is a subtotal; the flow lines are everything else.
        let sum: f64 = rows[..rows.len() - 1]
            .iter()
            .filter(|(name, _)| name != "net receipts")
            .map(|(_, v)| *v)
            .sum();
        approx(sum, contribution, 0.02);
        assert_eq!(rows.first().unwrap().0, "buyer pays");
        assert_eq!(rows.last().unwrap().0, "contribution");
    }

    #[test]
    fn desktop_passes_savings_through_but_keeps_the_floor() {
        assert_eq!(desktop_price_paise(10000, 10.0, 5.0), 8500);
        assert_eq!(desktop_price_paise(3000, 10.0, 5.0), MIN_PRICE_PAISE);
    }

    #[test]
    fn tiers_never_get_cheaper_as_input_grows() {
        let mut samples = Vec::new();
        for i in 0..60 {
            let size = i as f64 + 1.0;
            let cost = 1.0 + (i as f64) * 0.2;
            samples.push((size, cost));
        }
        let ts = tiers(&samples, 3, MIN_SAMPLES, 0.25, Terms::default()).unwrap();
        assert!(!ts.is_empty());
        for pair in ts.windows(2) {
            assert!(pair[1].floor_paise >= pair[0].floor_paise);
        }
        assert!(ts.last().unwrap().size_max.is_none());
    }

    #[test]
    fn too_few_samples_is_one_tier() {
        let samples = [(1.0, 1.0), (2.0, 2.0)];
        let ts = tiers(&samples, 3, MIN_SAMPLES, 0.25, Terms::default()).unwrap();
        assert_eq!(ts.len(), 1);
        assert!(ts[0].size_max.is_none());
    }

    #[test]
    fn tier_for_picks_the_band_that_covers_the_size() {
        let samples: Vec<(f64, f64)> = (0..90)
            .map(|i| (i as f64 + 1.0, 1.0 + (i as f64) * 0.3))
            .collect();
        let ts = tiers(&samples, 3, MIN_SAMPLES, 0.25, Terms::default()).unwrap();
        assert!(tier_for(1.0, &ts).is_some());
        assert!(tier_for(1e9, &ts).is_some(), "the last tier has no bound");
        assert!(tier_for(0.0, &ts).is_some());
    }
}
