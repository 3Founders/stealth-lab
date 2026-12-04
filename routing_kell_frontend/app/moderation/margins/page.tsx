import MarginsBoard from "@/components/moderation/MarginsBoard";
import "../moderation.css";

export const metadata = { title: "Margins", robots: { index: false, follow: false } };

/** What kell keeps from each Way and each sale. Readable only by KELL_MODERATORS on the server. */
export default function MarginsPage() {
  return (
    <section className="frame grid mod-page">
      <MarginsBoard />
    </section>
  );
}
