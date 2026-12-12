import type { Metadata } from "next";
import TaskPage from "./task/page";

export const metadata: Metadata = {
  title: "keळ — Services as Code",
  description:
    "Browse and run expert-built Ways to get real work done — research reports, slide decks, audits, and deliverables verified end-to-end.",
};

/** The front door is the Ways catalogue (owner, 2026-12-05: "users must come to tasks page when they open the website").
 *  What kell is, and its other products, moved to /about. */
export default function Home() {
  return <TaskPage />;
}
