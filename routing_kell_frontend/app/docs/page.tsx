import type { Metadata } from "next";
import AnimatedHeading from "@/components/AnimatedHeading";
import DocsSidebar from "@/components/DocsSidebar";
import { LEGAL_DOCS } from "@/lib/legal";

export const metadata: Metadata = { title: "Docs" };

export default function Docs() {
  return (
    <>
      <section className="page-hero frame grid dk-docs-hero">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>DOCS</b></div>
        <h1 className="display"><AnimatedHeading>Docs</AnimatedHeading></h1>
        <p className="lead">Running Ways, authoring procedure.md / goal.md / SKILL.md workflows, connecting MCP tools &amp; models, and creator settlements.</p>
      </section>

      <div className="frame">
        <DocsSidebar legalDocs={LEGAL_DOCS} />
      </div>
    </>
  );
}
