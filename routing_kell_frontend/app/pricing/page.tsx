import type { Metadata } from "next";
import Link from "next/link";
import AnimatedHeading from "@/components/AnimatedHeading";
import { gstMode, gstSentence } from "@/lib/billing";
import { LADDER, PACK_INFO, perDay, plusVersusPro } from "@/lib/plans";

export const metadata: Metadata = {
  title: "Pricing — keळ",
  description: "Pay per verified Way outcome or choose a 30-day pass with included usage credits.",
};

export default function PricingPage() {
  const gst = gstSentence(gstMode());
  const compare = plusVersusPro();

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>PRICING</b></div>
        <h1 className="display"><AnimatedHeading>Pay per verified outcome, or pick a 30-day pass.</AnimatedHeading></h1>
        <p className="lead">
          Individual Ways are priced automatically from real execution cost with a free retry and refund guarantee if a
          run fails twice. Need continuous usage? Choose a 30-day pass below.
        </p>
      </section>

      <section id="plans-title" className="frame grid" style={{ paddingBottom: 48 }}>
        <div style={{ gridColumn: "1 / span 12", display: "grid", gap: 16 }}>
          <div style={{ display: "grid", gap: 16, gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))" }}>
            {LADDER.map((p) => (
              <article
                key={p.id}
                className="profile-card"
                style={{
                  display: "grid",
                  gap: 10,
                  alignContent: "start",
                  boxShadow: p.recommended ? "inset 0 0 0 2px var(--yellow), var(--shadow-card)" : "var(--shadow-card)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <h2 className="h3" style={{ margin: 0 }}>{p.name}</h2>
                  {p.recommended && (
                    <span style={{ fontSize: 11, fontWeight: 600, padding: "2px 9px", borderRadius: 999, background: "var(--soft)", color: "var(--ink)" }}>
                      Recommended
                    </span>
                  )}
                </div>
                <p style={{ margin: 0 }}>
                  <b style={{ fontSize: 28, fontWeight: 500 }}>{p.price}</b>{" "}
                  <span className="small dim">{p.per}</span>
                </p>
                {perDay(p) && <p className="small dim" style={{ margin: 0 }}>{perDay(p)}</p>}
                <p className="small" style={{ margin: 0 }}>{p.forWhom}</p>
                <ul className="small" style={{ margin: "4px 0 0", paddingLeft: 18, display: "grid", gap: 4 }}>
                  {p.includes.map((item) => <li key={item}>{item}</li>)}
                </ul>
                <Link href="/account/billing" className="btn-line" style={{ marginTop: 8, width: "fit-content" }}>
                  <span>Manage in Billing</span>
                </Link>
              </article>
            ))}
          </div>
          {compare && <p className="small dim" style={{ margin: 0 }}>{compare}</p>}
          <p className="small dim" style={{ margin: 0 }}>{gst}</p>
        </div>
      </section>

      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div style={{ gridColumn: "1 / span 12", display: "grid", gap: 12 }}>
          <h2 className="h3" style={{ margin: 0 }}>Add-on credit packs</h2>
          <p className="small dim" style={{ margin: 0 }}>
            Top up your wallet anytime alongside an active pass. Credits do not expire.
          </p>
          <div style={{ display: "grid", gap: 14, gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))" }}>
            {PACK_INFO.map((p) => (
              <article key={p.id} className="profile-card" style={{ display: "grid", gap: 4 }}>
                <b style={{ fontSize: 22, fontWeight: 500 }}>₹{p.priceInr.toLocaleString("en-IN")}</b>
                <span className="small dim">{p.creditUsd} credits</span>
              </article>
            ))}
          </div>
          <p className="small dim" style={{ margin: 0 }}>
            By paying you accept the <Link href="/docs/legal/terms" style={{ textDecoration: "underline" }}>Terms</Link> and{" "}
            <Link href="/legal/refunds" style={{ textDecoration: "underline" }}>Refund policy</Link>.
          </p>
        </div>
      </section>
    </>
  );
}
