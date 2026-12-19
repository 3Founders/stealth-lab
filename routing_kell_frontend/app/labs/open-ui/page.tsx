import type { Metadata } from "next";
import OpenUiLab from "@/components/labs/OpenUiLab";

export const metadata: Metadata = {
  title: "Open Intelligent UI Lab — keळ",
  description:
    "Side-by-side interactive comparison of CopilotKit OpenIntelligentUI, Thesys OpenUI Lang, and DESIGN.md-driven generative UI.",
};

export default function OpenUiLabPage() {
  return <OpenUiLab />;
}
