"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useDevicePhoto } from "@/components/DevicePhoto";
import { ChevronIcon, SettingsIcon } from "@/components/chat/icons";
import Popover from "@/components/chat/Popover";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { loadDeviceProfile, syncDevicePhoto } from "@/lib/device-profile";
import { usePlan } from "@/components/billing/PlanBadge";
import { planText } from "@/lib/chat/plan";
import type { SectionId } from "@/components/chat/SettingsDialog";

/**
 * Claude-style profile card at the foot of the sidebar: clicking it opens an upward glass popover
 * (docs/design.md + docs/ios_animation.md) with Settings, Profile, Models, Help, and Sign out.
 */
export default function ProfileWidget({
  subject,
  status,
  agents,
  onSettings,
  onSignOut,
}: {
  subject: string;
  status: string;
  agents: number;
  onSettings?: (s: SectionId) => void;
  onSignOut?: () => void;
}) {
  const photo = useDevicePhoto(subject);
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const plan = usePlan();
  const wrapRef = useRef<HTMLDivElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const slide = useSlideHighlight();

  useEffect(() => {
    let live = true;
    void syncDevicePhoto(subject);
    void loadDeviceProfile().then((p) => { if (live && p) setName(p.name || (p.email ?? "").split("@")[0]); });
    return () => { live = false; };
  }, [subject]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (wrapRef.current && !wrapRef.current.contains(t) && !popRef.current?.contains(t)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btnRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const initial = (name || "?").trim().charAt(0).toUpperCase();
  const run = (fn?: () => void) => () => {
    setOpen(false);
    fn?.();
  };

  return (
    <div className="dg-me-wrap" ref={wrapRef}>
      <button
        ref={btnRef}
        type="button"
        className="dg-me dg-me-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Profile and settings"
        onClick={() => setOpen((v) => !v)}
      >
        <span className="dg-me-pic" aria-hidden="true">
          {/* eslint-disable-next-line @next/next/no-img-element -- a local data: URL */}
          {photo ? <img src={photo} alt="" /> : initial}
        </span>
        <span className="dg-me-text">
          <b>{name || "You"}</b>
          <span className="dg-me-plan">{planText(plan)}</span>
          <span>{status} · {agents} agent{agents === 1 ? "" : "s"}</span>
        </span>
        <span className="dg-me-chev" aria-hidden="true">
          <ChevronIcon dir={open ? "down" : "up"} size={14} />
        </span>
      </button>

      <Popover anchor={btnRef} open={open} popRef={popRef}>
        <div
          className="dg-menu-pop dg-me-menu"
          role="menu"
          aria-label="Account and settings"
          ref={slide('[role="menuitem"]', '[role="menuitem"]:focus')}
        >
          {onSettings && (
            <button type="button" role="menuitem" onClick={run(() => onSettings("preferences"))}>
              <span className="dg-me-menu-row"><SettingsIcon size={15} /> Settings</span>
            </button>
          )}
          <Link role="menuitem" href="/account/profile" onClick={() => setOpen(false)}>Profile &amp; Account</Link>
          <Link role="menuitem" href="/account/models" onClick={() => setOpen(false)}>Models &amp; API Keys</Link>
          <Link role="menuitem" href="/docs" onClick={() => setOpen(false)}>Help &amp; Docs</Link>
          {onSignOut && (
            <>
              <hr />
              <button type="button" role="menuitem" onClick={run(onSignOut)}>Sign out</button>
            </>
          )}
        </div>
      </Popover>
    </div>
  );
}
