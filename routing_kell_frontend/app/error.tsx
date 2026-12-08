"use client";
import { useEffect } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import { captureError } from "@/lib/monitoring";

// Route-level error boundary: keeps the header/footer, reports to Sentry only when configured.
//
// The message and digest are shown behind "Details" on purpose: without them a report is only the sentence
// "this page failed to render", which names no component. They are not secrets (a minified message and a
// Next digest), and a person can copy them to whoever is debugging.
export default function RouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => { void captureError(error, { boundary: "route", digest: error.digest ?? "" }); }, [error]);
  const detail = [error?.message, error?.digest ? `digest: ${error.digest}` : ""].filter(Boolean).join("\n");
  return (
    <section className="page-hero frame grid">
      <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ERROR</b></div>
      <h1 className="display"><AnimatedHeading>Something went wrong</AnimatedHeading></h1>
      <p className="small dim" style={{ gridColumn: "1 / -1" }}>This page failed to render. You can try again or go back to the <a href="/?home=1" style={{ textDecoration: "underline" }}>homepage</a>.</p>
      {detail ? (
        <details className="small dim" style={{ gridColumn: "1 / -1" }}>
          <summary style={{ cursor: "pointer" }}>Details</summary>
          <pre style={{ whiteSpace: "pre-wrap", marginTop: 8, fontFamily: "ui-monospace, monospace" }}>{detail}</pre>
        </details>
      ) : null}
      <button className="btn-ink" style={{ gridColumn: "1 / -1", justifySelf: "start" }}
        onClick={() => { reset(); window.location.reload(); }}>Try again</button>
    </section>
  );
}
