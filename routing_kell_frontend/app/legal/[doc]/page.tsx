import Link from "next/link";
import { notFound } from "next/navigation";
import AnimatedHeading from "@/components/AnimatedHeading";

const DOCS = {
  refunds: { title: "Refund and cancellation policy" },
} as const;
type Doc = keyof typeof DOCS;

export function generateStaticParams() {
  return (Object.keys(DOCS) as Doc[]).map((doc) => ({ doc }));
}

export async function generateMetadata({ params }: { params: Promise<{ doc: string }> }) {
  const { doc } = await params;
  return { title: doc in DOCS ? DOCS[doc as Doc].title : "Not found" };
}

export default async function LegalPage({ params }: { params: Promise<{ doc: string }> }) {
  const { doc } = await params;
  if (!(doc in DOCS)) notFound();
  const d = DOCS[doc as Doc];
  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>LEGAL</b></div>
        <h1 className="display"><AnimatedHeading>{d.title}</AnimatedHeading></h1>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="profile-card" style={{ gridColumn: "1 / span 12", display: "grid", gap: 14 }}>
          <div>
            <h2 className="h3" style={{ marginBottom: 6 }}>Per-Way outcome purchases</h2>
            <p className="small">
              Every paid Way purchase entitles you to one verified output. If a run fails verification on its first attempt,
              your purchase is automatically released for a free retry. If it fails a second time, the purchase is marked for a
              full refund to your original payment method. Cancelling a run before an output is produced releases your run credit;
              cancelling after an output has been delivered consumes the run.
            </p>
          </div>
          <div>
            <h2 className="h3" style={{ marginBottom: 6 }}>Prepaid plans &amp; credit packs</h2>
            <p className="small">
              Unspent prepaid wallet balances are eligible for refund back to the original Razorpay payment method; consumed
              model/tool execution usage is non-refundable. Referral rewards tied to a refunded order are reversed automatically.
            </p>
          </div>
          <div>
            <h2 className="h3" style={{ marginBottom: 6 }}>Auto-renew cancellation</h2>
            <p className="small">
              You can cancel an active auto-renew mandate at any time from{" "}
              <Link href="/account/billing" style={{ textDecoration: "underline" }}>Account → Plan and billing</Link>.
              Stopping auto-renew prevents future charges while leaving your already-paid period active until its end date.
            </p>
          </div>
          <div>
            <h2 className="h3" style={{ marginBottom: 6 }}>Support &amp; refund requests</h2>
            <p className="small">
              Refunds are processed back to the original payment source within 5–7 business days. For billing questions or
              manual refund assistance, <Link href="/contact" style={{ textDecoration: "underline" }}>contact us</Link>.
            </p>
          </div>
        </div>
      </section>
    </>
  );
}
