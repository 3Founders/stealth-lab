import ModerationQueue from "@/components/moderation/ModerationQueue";
import "./moderation.css";

export const metadata = { title: "Moderation", robots: { index: false, follow: false } };

/**
 * kell's review queue: objections people raised against a Way or its thumbnail, and uploads the image screen held
 * for a person. Readable only by the accounts named in KELL_MODERATORS on the server; everyone else is told so.
 */
export default function ModerationPage() {
  return (
    <section className="frame grid mod-page">
      <ModerationQueue />
    </section>
  );
}
