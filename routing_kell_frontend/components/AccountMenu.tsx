"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { useRouter } from "next/navigation";
import Avatar from "@/components/Avatar";
import DevicePhoto, { useDevicePhoto } from "@/components/DevicePhoto";
import { getSession, signOut } from "@/lib/session";
import { PROJECT_SYNC_ENABLED } from "@/lib/features";
import { orgAdminEnabled } from "@/lib/org-admin";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";

/**
 * Header account menu (V1 identity spec §20). The avatar never navigates
 * by itself — it only opens this menu; "View profile" is one of the menu
 * items, not the trigger's own click target.
 */
export default function AccountMenu({ username }: { username: string }) {
  const [open, setOpen] = useState(false);
  const [closing, setClosing] = useState(false);
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** Close with the exit animation (toggle, Escape, click outside). Choosing an item still closes at once: the page is about to change. */
  function closeSoft() {
    if (closeTimer.current) return;
    setClosing(true);
    closeTimer.current = setTimeout(() => { closeTimer.current = null; setClosing(false); setOpen(false); }, 160);
  }
  useEffect(() => () => { if (closeTimer.current) clearTimeout(closeTimer.current); }, []);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const firstItemRef = useRef<HTMLAnchorElement>(null);
  const slide = useSlideHighlight();
  const slideMenuRef = slide('a[role="menuitem"], button[role="menuitem"]');
  const router = useRouter();
  const [subject, setSubject] = useState<string | null>(null);
  const [pos, setPos] = useState<{
    placement: "top" | "bottom";
    top?: number;
    bottom?: number;
    left?: number;
    right?: number;
  } | null>(null);
  useEffect(() => { let live = true; getSession().then((x) => { if (live) setSubject(x?.subject ?? null); }); return () => { live = false; }; }, []);
  const devicePhoto = useDevicePhoto(subject);

  // Portal outside .nav so .nav's backdrop-filter (Backdrop Root) never blocks .account-menu's own backdrop-filter blur.
  // Automatically flip upward when anchored near the bottom of the viewport (e.g. left sidebar footer).
  useLayoutEffect(() => {
    if (!open) { setPos(null); return; }
    const place = () => {
      const r = triggerRef.current?.getBoundingClientRect();
      if (!r) return;
      const spaceBelow = window.innerHeight - r.bottom;
      const openUp = spaceBelow < 320 && r.top > spaceBelow;
      if (openUp) {
        setPos({
          placement: "top",
          bottom: Math.max(8, window.innerHeight - r.top + 10),
          left: Math.max(10, Math.min(r.left, window.innerWidth - 228)),
        });
      } else {
        setPos({
          placement: "bottom",
          top: r.bottom + 8,
          right: Math.max(8, window.innerWidth - r.right),
        });
      }
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    firstItemRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        closeSoft();
        triggerRef.current?.focus();
      }
    };
    const onClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menuRef.current?.contains(target) && !triggerRef.current?.contains(target)) closeSoft();
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClick);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onClick);
    };
  }, [open]);

  async function handleSignOut() {
    setOpen(false);
    await signOut();
    router.push("/");
    router.refresh();
  }

  return (
    <div className="account-wrap">
      <button
        ref={triggerRef}
        type="button"
        className="account-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => { if (open) closeSoft(); else setOpen(true); }}
      >
        {devicePhoto ? <DevicePhoto url={devicePhoto} size={26} /> : <Avatar username={username} size={26} authenticated />}
        <span className="account-name">{username}</span>
        <span className="caret" data-open={open && !closing ? "true" : undefined} aria-hidden="true">▾</span>
      </button>
      {open && pos && typeof document !== "undefined" && createPortal(
        <div
          className="account-menu kell-slide"
          data-placement={pos.placement}
          data-closing={closing ? "true" : undefined}
          role="menu"
          aria-label="Account"
          style={{
            position: "fixed",
            top: pos.top,
            bottom: pos.bottom,
            left: pos.left,
            right: pos.right,
            zIndex: 90,
          }}
          ref={(el) => { menuRef.current = el; slideMenuRef(el); }}
        >
          {PROJECT_SYNC_ENABLED && <Link href="/account" role="menuitem" onClick={() => setOpen(false)}>Projects</Link>}
          <Link ref={firstItemRef} href="/account/profile" role="menuitem" onClick={() => setOpen(false)}>Profile</Link>
          <Link href="/account/connections" role="menuitem" onClick={() => setOpen(false)}>Connected apps</Link>
          <Link href="/chat" role="menuitem" onClick={() => setOpen(false)}>Rooms</Link>
          <Link href="/studio" role="menuitem" onClick={() => setOpen(false)}>Creator Studio</Link>
          <Link href="/account/sponsorships" role="menuitem" onClick={() => setOpen(false)}>Sponsorships</Link>
          {orgAdminEnabled() && <Link href="/org" role="menuitem" onClick={() => setOpen(false)}>Organization</Link>}
          <hr />
          <button type="button" role="menuitem" onClick={handleSignOut}>Sign out</button>
        </div>,
        document.body,
      )}
    </div>
  );
}
