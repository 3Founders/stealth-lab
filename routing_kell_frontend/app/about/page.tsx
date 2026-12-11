import type { Metadata } from "next";
import Link from "next/link";
import Reveal from "@/components/Reveal";
import SectionRail from "@/components/SectionRail";
import InteractiveLogo from "@/components/interactive-logo/InteractiveLogo";
import FilmPlayer from "@/components/FilmPlayer";

const rail = [
  { id: "top", label: "Services as code" },
  { id: "how", label: "How it works" },
  { id: "make", label: "Startups as code" },
  { id: "desktop", label: "Desktop app" },
];

// How a service runs, in the order a user meets it.
const how = [
  ["Pick a service", "Search published Ways by the finished deliverable you need. Each one shows real sample outputs, required inputs, and verified reviews."],
  ["Pay per verified outcome", "One payment buys one finished run, priced transparently from real execution cost — not hourly retainers or seat licenses."],
  ["Models, tools & experts together", "Runs in an isolated room on the web or desktop, combining live APIs, code, AI models, and human-in-the-loop checkpoints when judgment matters."],
  ["Verified before settlement", "Independent checks verify the deliverable before you pay. If a run fails, you get a free retry — and a refund if it fails twice."],
];

// What a builder gets — turning specialist services into composable software.
const make = [
  ["Codify your service once", "Turn your playbook, live tools, models, and review gates into runnable software in Creator Studio."],
  ["Compose toward startups as code", "Services can invoke other approved services, external APIs, and domain experts — turning whole company functions into composable software."],
  ["Your IP stays yours", "Users see your description, live sample outcomes, and reviews. Your underlying steps and prompts stay private."],
  ["Earn from every verified run", "kell prices runs automatically from real cost and pays creators 25% of net receipts on every run that passes verification."],
];

const Marker = ({ n, label }: { n: string; label: string }) => (
  <div className="marker caption"><b>{n}</b><span>/ {label}</span></div>
);

export const metadata: Metadata = { title: "About" };

export default function About() {
  return (
    <>
      <SectionRail ids={rail} />

      {/* WHAT KELL IS: Services as Code -> Startups as Code */}
      <section id="top" className="hero frame grid" aria-labelledby="h-hero">
        <h1 id="h-hero" className="display">
          <span className="ln" style={{ "--d": "0ms" } as React.CSSProperties}><span>Services as <span className="hl">code</span>,</span></span>
          <span className="ln l2" style={{ "--d": "90ms" } as React.CSSProperties}><span>outcomes on demand.</span></span>
        </h1>
        <Reveal className="hero-sub stack" delay={250}>
          <p className="lead">kell turns specialist work into verifiable, outcome-priced software &mdash; <strong>Services as Code</strong>, built toward <strong>Startups as Code</strong>. Run a finished service in one click, and pay only for a result that passes verification.</p>
          <div className="close-links close-links-2" style={{ marginTop: 8 }}>
            <Link href="/task">Browse Services <span>→</span></Link>
            <Link href="/studio">Build in Studio <span>→</span></Link>
          </div>
        </Reveal>
        <InteractiveLogo />
      </section>

      {/* The Ways film (2026-12-05): from too many tabs to a checked, finished result. */}
      <FilmPlayer src="/films/kell-ways.mp4" poster="/films/kell-ways.jpg" label="The kell Ways film" />

      {/* 01 HOW IT WORKS */}
      <section id="how" className="section frame grid" aria-labelledby="h-how">
        <Marker n="01" label="SERVICES AS SOFTWARE" />
        <Reveal className="statement">
          <h2 id="h-how" className="h1">Buy a verified outcome, <span className="dim">not hours or raw chat prompts.</span></h2>
        </Reveal>
        <div className="cells">
          {how.map(([t, d], i) => (
            <Reveal key={t} className="cell" delay={(i % 4) * 60}>
              <div className="n"><span>{String(i + 1).padStart(2, "0")}</span></div>
              <div><h3 className="h3">{t}</h3><p>{d}</p></div>
            </Reveal>
          ))}
        </div>
      </section>

      {/* 02 STARTUPS AS CODE */}
      <section id="make" className="section frame grid" aria-labelledby="h-make">
        <Marker n="02" label="STARTUPS AS CODE" />
        <Reveal className="statement">
          <h2 id="h-make" className="h1">Turn expertise into software. <span className="dim">Ship a service as code &mdash; and compose entire startups from it.</span></h2>
        </Reveal>
        <div className="cells">
          {make.map(([t, d], i) => (
            <Reveal key={t} className="cell" delay={(i % 4) * 60}>
              <div className="n"><span>{String(i + 1).padStart(2, "0")}</span></div>
              <div><h3 className="h3">{t}</h3><p>{d}</p></div>
            </Reveal>
          ))}
        </div>
        <div className="close-links close-links-2">
          <Link href="/studio">Open Creator Studio <span>→</span></Link>
          <Link href="/docs#publish">How publishing works <span>→</span></Link>
        </div>
      </section>

      {/* 03 DESKTOP APP */}
      <section id="desktop" className="section close frame grid" aria-labelledby="h-desktop">
        <Marker n="03" label="ALSO FROM KELL · DESKTOP APP" />
        <Reveal className="statement">
          <h2 id="h-desktop" className="h1">Run Ways on your own computer. <span className="dim">For less, alongside your rooms and your coding agent.</span></h2>
        </Reveal>
        <Reveal className="cache-copy stack">
          <p className="lead">kell for Windows runs a Way in its own folder on your machine, so it costs less than on the website. Every run is listed under Executions, step by step, with its files.</p>
          <p>The same app holds your rooms and your coding agent, with one sign-in, and it updates itself.</p>
        </Reveal>
      </section>
    </>
  );
}
