import type { Metadata, Viewport } from "next";
import "@fontsource/barlow/300.css";
import "@fontsource/barlow/400.css";
import "@fontsource/barlow/500.css";
import "@fontsource-variable/inter";
import "./globals.css";
import "./trial/trial.css";
import Header from "@/components/Header";
import OnboardingGate from "@/components/OnboardingGate";
import PhotoPrompt from "@/components/PhotoPrompt";
import Footer from "@/components/Footer";
import SmoothScroll from "@/components/SmoothScroll";
import Telemetry from "@/components/Telemetry";
import AttributionTracker from "@/components/AttributionTracker";
import { ThemeWatcher } from "@/components/ThemeToggle";
import StagingBadge from "@/components/StagingBadge";

const IS_NON_PROD =
  process.env.NEXT_PUBLIC_KEL_ENV === "staging" ||
  process.env.VERCEL_ENV === "preview";

export const metadata: Metadata = {
  metadataBase: new URL("https://www.kell.org.in"),
  title: {
    default: "keळ — Services as Code",
    template: "%s · keळ",
  },
  description:
    "Run repeatable, expert-built services (“Ways”) backed by verified AI models, live tools, and real outputs — or turn your expertise into a Way and earn every time it runs.",
  openGraph: {
    title: "keळ — Services as Code",
    description:
      "Run repeatable, expert-built services (“Ways”) backed by verified AI models, live tools, and real outputs — or turn your expertise into a Way and earn every time it runs.",
    url: "https://www.kell.org.in",
    siteName: "keळ",
    type: "website",
    images: [{ url: "/kel-icon.png", width: 512, height: 512, alt: "keळ" }],
  },
  twitter: {
    card: "summary",
    title: "keळ — Services as Code",
    description:
      "Run repeatable, expert-built services (“Ways”) backed by verified AI models, live tools, and real outputs.",
    images: ["/kel-icon.png"],
  },
  icons: { icon: "/kel-icon.png", apple: "/kel-icon.png" },
  ...(IS_NON_PROD ? { robots: { index: false, follow: false } } : {}),
};

// On Android the on-screen keyboard resizes the page (the Chat composer stays visible); iOS is handled by the Chat itself.
export const viewport: Viewport = { width: "device-width", initialScale: 1, interactiveWidget: "resizes-content" };

// Motion is opt-in: only pages whose visitor has not asked for reduced motion get the reveal classes.
const motionGate = `try{if(!matchMedia('(prefers-reduced-motion: reduce)').matches)document.documentElement.classList.add('motion')}catch(e){}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: motionGate }} />
        {/* a signed-in visitor on the home page goes to /chat the first time in a tab, before the landing page paints (see public/session-home.js) */}
        <script src="/session-home.js" />
        {/* a file, not inline text: the inline copy was once cut short in the production build, so no theme was ever set */}
        <script src="/theme-init.js" />
      </head>
      <body>
        {/* Zero-dependency SVG Liquid Glass optical refraction filter (gracefully enhanced on Chromium; Safari/Firefox keep pure CSS backdrop-filter blur) */}
        <svg aria-hidden="true" width="0" height="0" style={{ position: "fixed", pointerEvents: "none" }}>
          <defs>
            <filter id="kell-liquid-refract" x="-10%" y="-10%" width="120%" height="120%" colorInterpolationFilters="sRGB">
              <feTurbulence type="fractalNoise" baseFrequency="0.012 0.018" numOctaves="2" seed="7" result="noise" />
              <feGaussianBlur in="noise" stdDeviation="2.2" result="softNoise" />
              <feDisplacementMap in="SourceGraphic" in2="softNoise" scale="9" xChannelSelector="R" yChannelSelector="G" />
            </filter>
          </defs>
        </svg>
        <a className="skip" href="#main">Skip to content</a>
        <div className="gridlines" aria-hidden="true">
          <div className="frame"><i /><i /><i /><i /><i /></div>
        </div>
        <SmoothScroll />
        <ThemeWatcher />
        <Telemetry />
        <AttributionTracker />
        <OnboardingGate />
        <PhotoPrompt />
        <Header />
        <main id="main">
          {children}
        </main>
        <Footer />
        <StagingBadge />
      </body>
    </html>
  );
}
