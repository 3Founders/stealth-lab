import CreatorStudio from "@/components/studio/CreatorStudio";

export const metadata = {
  title: "Creator Studio — kell",
  description: "Build, test, price, and ship executable Ways on kell.",
};

/** Legacy `/submit` route now opens Creator Studio directly (preserving `?id=` draft links). */
export default function SubmitPage() {
  return <CreatorStudio />;
}
