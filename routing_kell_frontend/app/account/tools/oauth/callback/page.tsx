"use client";
/**
 * The OAuth return leg (S04 §3.4, exit test 11).
 *
 * The authorization server sends the browser here with `?code&state`. This page hands the pair to the backend,
 * which exchanges it and seals the token — the token never exists in the browser. The backend also wakes the runs
 * parked on that tool, so the room resumes on its own; all this page has to say is whether it worked.
 *
 * The query is read from `window.location` in an effect rather than `useSearchParams`, because that hook needs a
 * Suspense boundary and this page has nothing to stream.
 */
import { useEffect, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import { toolsApi, ToolsApiError } from "@/lib/tools-api";

const muted = { fontSize: 13, opacity: 0.7, lineHeight: 1.6, margin: 0 } as const;

export default function OAuthCallbackView() {
  const [state, setState] = useState<"working" | "done" | "failed">("working");
  const [message, setMessage] = useState<string | null>(null);
  const [resumed, setResumed] = useState(0);

  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const code = query.get("code") || "";
    const returned = query.get("state") || "";
    if (!code || !returned) {
      setState("failed");
      setMessage(query.get("error_description") || "The tool did not return a consent code.");
      return;
    }
    let live = true;
    toolsApi.oauthFinish(returned, code)
      .then((saved) => {
        if (!live) return;
        setResumed(saved.resumed_runs || 0);
        setState("done");
      })
      .catch((e) => {
        if (!live) return;
        setState("failed");
        setMessage((e as ToolsApiError).status === 401
          ? "Your session ended while you were signing in. Sign in again and reconnect the tool."
          : String((e as Error)?.message || e));
      });
    return () => { live = false; };
  }, []);

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Connecting your tool</AnimatedHeading></h1>
        <p className="lead">
          {state === "working" && "Exchanging the consent for a sealed token."}
          {state === "done" && "The tool is connected."}
          {state === "failed" && "The connection did not complete."}
        </p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div style={{ gridColumn: "1 / span 12", display: "grid", gap: 16 }}>
          {state === "failed" && <p role="alert" style={{ ...muted, color: "var(--bad, #b3261e)" }}>{message}</p>}
          {state === "done" && (
            <p style={muted} role="status">
              {resumed > 0
                ? `${resumed} run${resumed === 1 ? "" : "s"} waiting on this tool resumed.`
                : "Any run waiting on this tool can resume now."}
            </p>
          )}
          <p style={muted}>
            <a href="/account/tools">Back to your tools</a>
          </p>
        </div>
      </section>
    </>
  );
}
