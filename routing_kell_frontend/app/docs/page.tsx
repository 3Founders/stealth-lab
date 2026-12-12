import type { Metadata } from "next";
import AnimatedHeading from "@/components/AnimatedHeading";
import DocsSidebar from "@/components/DocsSidebar";
import { LEGAL_DOCS } from "@/lib/legal";

export const metadata: Metadata = {
  title: "Docs",
  description:
    "Plain-English guides to running services, turning your expertise into a reusable service, connecting tools and models, and getting paid on keळ.",
};

export default function Docs() {
  return (
    <>
      <section className="page-hero frame grid dk-docs-hero">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>DOCS</b></div>
        <h1 className="display"><AnimatedHeading>Docs</AnimatedHeading></h1>
        <p className="lead">Plain-English guides to running services, creating your own, connecting tools and models, and getting paid.</p>
      </section>

      <div className="frame">
        <DocsSidebar legalDocs={LEGAL_DOCS} />
      </div>
    </>
  );
}
