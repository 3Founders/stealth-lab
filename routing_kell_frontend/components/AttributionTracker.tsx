"use client";

import { useEffect } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";

const VID_KEY = "kell:attr:vid";
const FIRST_KEY = "kell:attr:first";
const LAST_KEY = "kell:attr:last";
const CLAIMED_KEY = "kell:attr:claimed";
const VISIT_SENT_KEY = "kell:attr:visit-sent";

export interface AttributionTouch {
  utm_source?: string;
  utm_medium?: string;
  utm_campaign?: string;
  utm_content?: string;
  utm_term?: string;
  ref?: string;
  referrer_host?: string;
  landing_path: string;
  touched_at: string;
}

function getVisitorId(): string {
  try {
    const existing = window.localStorage.getItem(VID_KEY);
    if (existing) return existing;
    const id =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `v-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    window.localStorage.setItem(VID_KEY, id);
    return id;
  } catch {
    return `v-${Date.now().toString(36)}`;
  }
}

function readJson<T>(key: string): T | null {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function externalReferrerHost(): string | undefined {
  try {
    if (!document.referrer) return undefined;
    const refUrl = new URL(document.referrer);
    const host = refUrl.hostname.toLowerCase().replace(/^www\./, "");
    const selfHost = window.location.hostname.toLowerCase().replace(/^www\./, "");
    if (!host || host === selfHost || host.endsWith(".kell.org.in") || host === "kell.org.in") {
      return undefined;
    }
    return host;
  } catch {
    return undefined;
  }
}

function readCurrentTouch(): AttributionTouch | null {
  const params = new URLSearchParams(window.location.search);
  const pick = (k: string) => {
    const v = params.get(k)?.trim();
    return v ? v.slice(0, 160) : undefined;
  };
  const utm_source = pick("utm_source");
  const utm_medium = pick("utm_medium");
  const utm_campaign = pick("utm_campaign");
  const utm_content = pick("utm_content");
  const utm_term = pick("utm_term");
  const ref = pick("ref");
  const referrer_host = externalReferrerHost();

  if (!utm_source && !utm_medium && !utm_campaign && !utm_content && !utm_term && !ref && !referrer_host) {
    return null;
  }
  return {
    ...(utm_source ? { utm_source } : {}),
    ...(utm_medium ? { utm_medium } : {}),
    ...(utm_campaign ? { utm_campaign } : {}),
    ...(utm_content ? { utm_content } : {}),
    ...(utm_term ? { utm_term } : {}),
    ...(ref ? { ref } : {}),
    ...(referrer_host ? { referrer_host } : {}),
    landing_path: window.location.pathname.slice(0, 300) || "/",
    touched_at: new Date().toISOString(),
  };
}

async function claimIfSignedIn(session: Session | null) {
  if (!session?.subject) return;
  const first_touch = readJson<AttributionTouch>(FIRST_KEY);
  const last_touch = readJson<AttributionTouch>(LAST_KEY);
  if (!first_touch && !last_touch) return;
  const sig = `${session.subject}:${last_touch?.touched_at || first_touch?.touched_at || ""}`;
  try {
    if (window.localStorage.getItem(CLAIMED_KEY) === sig) return;
  } catch { /* ignore */ }
  const token = await getAccessToken().catch(() => null);
  if (!token) return;
  try {
    const res = await fetch(`${MCP_ORIGIN}/v1/attribution/claim`, {
      method: "POST",
      keepalive: true,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({
        visitor_id: getVisitorId(),
        first_touch,
        last_touch,
      }),
    });
    if (res.ok) {
      try { window.localStorage.setItem(CLAIMED_KEY, sig); } catch { /* ignore */ }
    }
  } catch { /* non-blocking */ }
}

/**
 * First-party UTM & referral attribution tracker:
 * captures `utm_*`, `?ref=`, and external `document.referrer` into immutable first-touch + mutable
 * last-touch storage, logs the landing visit, and ties it to the user's account once they sign in.
 */
export default function AttributionTracker() {
  useEffect(() => {
    const touch = readCurrentTouch();
    if (touch) {
      const visitorId = getVisitorId();
      try {
        if (!window.localStorage.getItem(FIRST_KEY)) {
          window.localStorage.setItem(FIRST_KEY, JSON.stringify(touch));
        }
        window.localStorage.setItem(LAST_KEY, JSON.stringify(touch));
      } catch { /* storage blocked */ }

      const visitSig = JSON.stringify([
        touch.utm_source,
        touch.utm_medium,
        touch.utm_campaign,
        touch.utm_content,
        touch.ref,
        touch.referrer_host,
        touch.landing_path,
      ]);
      let alreadySent = false;
      try {
        alreadySent = window.sessionStorage.getItem(VISIT_SENT_KEY) === visitSig;
        if (!alreadySent) window.sessionStorage.setItem(VISIT_SENT_KEY, visitSig);
      } catch { /* ignore */ }

      if (!alreadySent) {
        void fetch(`${MCP_ORIGIN}/v1/attribution/visit`, {
          method: "POST",
          keepalive: true,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ visitor_id: visitorId, ...touch }),
        }).catch(() => { /* non-blocking */ });
      }
    }

    void getSession().then((s) => void claimIfSignedIn(s));
    return onSessionChange((s) => void claimIfSignedIn(s));
  }, []);

  return null;
}
