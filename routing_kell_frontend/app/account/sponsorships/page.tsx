"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import SponsoredPlacements from "@/components/billing/SponsoredPlacements";
import { getSession, onSessionChange, type Session } from "@/lib/session";

/**
 * Dedicated Sponsorships page (/account/sponsorships): manage reviewed, prepaid
 * sponsored placements without bringing back the old Billing/Credits clutter.
 */
export default function AccountSponsorshipsPage() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Sponsorships</AnimatedHeading></h1>
        <p className="lead">
          Create and manage reviewed, prepaid placements shown in public Way discovery and free rooms.
        </p>
      </section>

      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="profile-wrap" style={{ gridColumn: "1 / span 12", display: "grid", gap: 24 }}>
          {session === null ? (
            <div className="profile-card">
              <h2 className="h3">Sign in to manage sponsorships</h2>
              <p className="small" style={{ marginTop: 8 }}>
                You need a keळ account to create campaigns, top up your sponsorship wallet, and track delivery.
              </p>
              <div style={{ marginTop: 14 }}>
                <Link href="/sign-in?redirect=/account/sponsorships" className="btn-ink">
                  Sign in →
                </Link>
              </div>
            </div>
          ) : (
            <SponsoredPlacements />
          )}
        </div>
      </section>
    </>
  );
}
