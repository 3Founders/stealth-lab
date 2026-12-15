"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { getMyProfile } from "@/lib/kel-api";
import { adminSignInUrl } from "@/lib/admin-link";
import { PROJECT_SYNC_ENABLED } from "@/lib/features";
import { getSession, onSessionChange } from "@/lib/session";
import { track } from "@/lib/analytics";
import { fetchNotifications, subscribeLiveNotifications, type SocialNotification } from "@/lib/feed-enrichment";
import AccountMenu from "./AccountMenu";
import ThemeToggle from "./ThemeToggle";
import Wordmark from "./Wordmark";
import { useSlideHighlight } from "./chat/useSlideHighlight";

type NavLink = { href: string; label: string; icon: "feed" | "goals" | "creator" | "docs" | "about" | "rooms" | "notifications" };

const links: NavLink[] = [
  { href: "/", label: "Feed", icon: "feed" },
  { href: "/goals", label: "Goals", icon: "goals" },
  { href: "/studio", label: "Creator", icon: "creator" },
  { href: "/docs", label: "Docs", icon: "docs" },
  { href: "/about", label: "About", icon: "about" },
];

function NavIcon({ kind }: { kind: NavLink["icon"] }) {
  switch (kind) {
    case "feed":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 10.5L12 3l9 7.5" />
          <path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5" />
        </svg>
      );
    case "goals":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="12" cy="12" r="9" />
          <circle cx="12" cy="12" r="4.5" />
          <circle cx="12" cy="12" r="1.2" fill="currentColor" />
        </svg>
      );
    case "creator":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <polygon points="12 2 2 7 12 12 22 7 12 2" />
          <polyline points="2 17 12 22 22 17" />
          <polyline points="2 12 12 17 22 12" />
        </svg>
      );
    case "rooms":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
        </svg>
      );
    case "notifications":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" />
          <path d="M13.73 21a2 2 0 0 1-3.46 0" />
        </svg>
      );
    case "docs":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
          <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
        </svg>
      );
    case "about":
      return (
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="12" cy="12" r="9" />
          <line x1="12" y1="16" x2="12" y2="12" />
          <line x1="12" y1="8" x2="12.01" y2="8" />
        </svg>
      );
  }
}

const Arrow = () => (
  <span className="sq" aria-hidden="true">
    <svg width="11" height="11" viewBox="0 0 11 11" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="M2 9 9 2M3.5 2H9v5.5" /></svg>
  </span>
);

export default function Header() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const slide = useSlideHighlight();
  const sideSlide = useSlideHighlight();
  const [username, setUsername] = useState<string | null | undefined>(undefined);
  const [signedIn, setSignedIn] = useState<boolean | undefined>(undefined);
  const [unreadNotifs, setUnreadNotifs] = useState<number>(0);
  const [liveToast, setLiveToast] = useState<SocialNotification | null>(null);

  const isChatRoute = Boolean(pathname?.startsWith("/chat"));

  useEffect(() => {
    if (!signedIn) {
      setUnreadNotifs(0);
      setLiveToast(null);
      return;
    }
    let live = true;
    let toastTimer: ReturnType<typeof setTimeout> | null = null;
    void fetchNotifications(1).then((res) => {
      if (live) setUnreadNotifs(res.unread_count);
    });
    const stopStream = subscribeLiveNotifications({
      onUnread: (count) => {
        if (live) setUnreadNotifs(Math.max(0, count));
      },
      onNotification: (notif) => {
        if (!live) return;
        setUnreadNotifs((c) => c + 1);
        setLiveToast(notif);
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
          if (live) setLiveToast(null);
        }, 5500);
      },
    });
    const onRead = (e: Event) => {
      const next = Number((e as CustomEvent<number>).detail ?? 0);
      setUnreadNotifs(Number.isFinite(next) ? Math.max(0, next) : 0);
    };
    window.addEventListener("kell:notifications-read", onRead);
    return () => {
      live = false;
      stopStream();
      if (toastTimer) clearTimeout(toastTimer);
      window.removeEventListener("kell:notifications-read", onRead);
    };
  }, [signedIn]);

  useEffect(() => {
    document.body.classList.toggle("kell-has-sidebar", !isChatRoute);
    return () => {
      document.body.classList.remove("kell-has-sidebar");
    };
  }, [isChatRoute]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const session = await getSession();
      if (!session) {
        if (!cancelled) { setSignedIn(false); setUsername(null); }
        return;
      }
      if (!cancelled) setSignedIn(true);
      const profile = await getMyProfile();
      if (cancelled) return;
      setUsername(profile.kind === "ok" ? profile.data.profile.username : null);
    })();
    return () => { cancelled = true; };
  }, [pathname]);

  useEffect(() => onSessionChange((s) => {
    if (!s) { setSignedIn(false); setUsername(null); }
    else { setSignedIn(true); getMyProfile().then((p) => setUsername(p.kind === "ok" ? p.data.profile.username : null)); }
  }), []);

  // Chat has its own full-screen room shell & sidebar
  if (isChatRoute) return null;

  const navLinks: NavLink[] = signedIn
    ? [
        links[0],
        links[1],
        { href: "/notifications", label: "Notifications", icon: "notifications" },
        { href: "/chat", label: "Rooms", icon: "rooms" },
        links[2],
        links[3],
        links[4],
      ]
    : links;

  const isActive = (href: string) => {
    if (href === "/") return pathname === "/" || pathname === "/task";
    return pathname === href || Boolean(pathname?.startsWith(`${href}/`));
  };

  return (
    <div className="nav-wrap kell-side-wrap">
      <header className="nav kell-sidebar">
        <Link href="/" className="logo kell-side-logo" aria-label="keळ, home" onClick={() => setOpen(false)}>
          <Wordmark priority style={{ height: 42, width: "auto" }} />
        </Link>

        <nav
          aria-label="Primary"
          className="nav-links kell-side-links kell-slide"
          ref={sideSlide("a", '[aria-current="page"]')}
        >
          {navLinks.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              className="kell-side-link"
              aria-current={isActive(l.href) ? "page" : undefined}
              onClick={() => setOpen(false)}
            >
              <NavIcon kind={l.icon} />
              <span>{l.label}</span>
              {l.icon === "notifications" && unreadNotifs > 0 && (
                <span className="kell-side-badge mono" aria-label={`${unreadNotifs} unread`}>
                  {unreadNotifs > 99 ? "99+" : unreadNotifs}
                </span>
              )}
            </Link>
          ))}
        </nav>

        <Link href="/submit" className="btn-ink desk kell-side-post" onClick={() => setOpen(false)}>
          <span>Submit</span>
        </Link>

        <div className="nav-right kell-side-foot">
          <ThemeToggle className="nav-theme" />
          {signedIn === undefined || (signedIn && username === undefined) ? (
            <span className="btn-ink desk" aria-hidden="true" style={{ visibility: "hidden" }}>Sign in <Arrow /></span>
          ) : signedIn ? (
            <AccountMenu username={username ?? "Account"} />
          ) : (
            <div className="nav-auth">
              {adminSignInUrl() && <a href={adminSignInUrl()!} rel="noopener" className="admin-link">Admin</a>}
              <Link href="/sign-in" className="btn-ink desk" onClick={() => track("sign_in_click", { where: "header" })}>Sign in <Arrow /></Link>
            </div>
          )}
        </div>

        <button className="btn-ink menu-btn" aria-expanded={open} aria-controls="nav-panel" onClick={() => setOpen(!open)}>
          {open ? "Close" : "Menu"}
        </button>

        {open && (
          <nav id="nav-panel" aria-label="Mobile" className="nav-panel kell-slide" ref={slide("a", '[aria-current="page"]')}>
            {navLinks.map((l) => (
              <Link
                key={l.href}
                href={l.href}
                aria-current={isActive(l.href) ? "page" : undefined}
                onClick={() => setOpen(false)}
              >
                {l.label}
              </Link>
            ))}
            <Link href="/submit" onClick={() => setOpen(false)}>Submit</Link>
            {signedIn ? (
              <>
                {PROJECT_SYNC_ENABLED && <Link href="/account" onClick={() => setOpen(false)}>Projects</Link>}
                <Link href="/account/profile" onClick={() => setOpen(false)}>Profile</Link>
                <Link href="/account/connections" onClick={() => setOpen(false)}>Connected apps</Link>
              </>
            ) : (
              <>
                <Link href="/sign-in" onClick={() => { setOpen(false); track("sign_in_click", { where: "menu" }); }}>Sign in</Link>
                {adminSignInUrl() && <a href={adminSignInUrl()!} rel="noopener" onClick={() => setOpen(false)}>Administrator sign in</a>}
              </>
            )}
          </nav>
        )}
      </header>
      {liveToast && (
        <div className="kell-live-toast" role="status" aria-live="polite">
          <Link
            href={`/solution/${encodeURIComponent(liveToast.submission_id)}`}
            className="kell-live-toast-link"
            onClick={() => setLiveToast(null)}
          >
            <span className="kell-live-toast-dot" aria-hidden="true" />
            <div className="kell-live-toast-copy">
              <strong>{liveToast.actor_name}</strong>{" "}
              <span>
                {liveToast.kind === "like"
                  ? "liked your procedure"
                  : liveToast.kind === "repost"
                    ? "reposted your procedure"
                    : liveToast.kind === "comment_upvote"
                      ? "upvoted your comment"
                      : "commented on your procedure"}
              </span>
              {liveToast.goal_name && <div className="kell-live-toast-sub">{liveToast.goal_name}</div>}
            </div>
          </Link>
          <button
            type="button"
            className="kell-live-toast-x"
            aria-label="Dismiss notification"
            onClick={() => setLiveToast(null)}
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}
