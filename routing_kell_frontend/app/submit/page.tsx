import CreatorStudio from "@/components/studio/CreatorStudio";

export const metadata = {
  title: "Creator Studio",
  description: "Turn your expertise or a working AI chat into a reusable Way, test it, and earn every time someone runs it.",
};

/** Legacy `/submit` route now opens Creator Studio directly (preserving `?id=` draft links). */
export default function SubmitPage() {
  return <CreatorStudio />;
}
