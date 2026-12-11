import type { Metadata } from "next";
import Link from "next/link";
import Reveal from "@/components/Reveal";
import SectionRail from "@/components/SectionRail";
import ActionWalkthrough from "@/components/ActionWalkthrough";
import MonthInRepo from "@/components/MonthInRepo";
import InteractiveLogo from "@/components/interactive-logo/InteractiveLogo";
import FilmPlayer from "@/components/FilmPlayer";
import DesktopInstall from "@/components/DesktopInstall";

const rail = [
  { id: "top", label: "Services as code" },
  { id: "how", label: "How it works" },
  { id: "make", label: "Startups as code" },
  { id: "desktop", label: "Desktop app" },
  { id: "rooms", label: "Rooms" },
  { id: "coding", label: "Coding agents" },
  { id: "use", label: "Use it" },
];

// How a service runs, in the order a buyer meets it.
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
  ["Your IP stays yours", "Buyers see your description, live sample outcomes, and reviews. Your underlying steps and prompts stay private."],
  ["Earn from every verified run", "kell prices runs automatically from real cost and pays creators 25% of net receipts on every run that passes verification."],
];

const Marker = ({ n, label }: { n: string; label: string }) => (
  <div className="marker caption"><b>{n}</b><span>/ {label}</span></div>
);


// Each section's comparison: the usual way, then keळ. Every bar is [label, width %, what it means].
type Row = { who: string; kel: boolean; bars: [string, number, string][] };

// What happens to the prompt cache, and to the bill, with a router that switches models and with keळ.
const cacheRows: Row[] = [
  { who: "A router that switches models mid-session", kel: false, bars: [["prompt cache", 4, "lost: everything reread at full price"], ["your bill", 100, "savings eaten by the rereads"]] },
  { who: "keळ", kel: true, bars: [["prompt cache", 100, "kept"], ["your bill", 50, "about half, over time"]] },
];

// Which tools an agent can reach, and what it takes to set them up.
const toolRows: Row[] = [
  { who: "An agent with the tools you installed", kel: false, bars: [["tools", 5, "only the few you set up, fit or not"], ["setup", 100, "by hand, for each tool"]] },
  { who: "keळ", kel: true, bars: [["tools", 100, "thousands, searched for every request"], ["setup", 3, "none; sign in once if a tool needs it"]] },
];

// Who can work on a request, and how many places the work is spread over.
const roomRows: Row[] = [
  { who: "An agent in its own window", kel: false, bars: [["agents", 10, "only your own"], ["places", 100, "chat, agent, doc: paste between them"]] },
  { who: "A keळ room", kel: true, bars: [["agents", 100, "yours and your pal's, with approval"], ["places", 8, "one room and one canvas"]] },
];

const Compare = ({ rows }: { rows: Row[] }) => (
  <Reveal className="cache-bars" delay={120}>
    {rows.map((row) => (
      <div key={row.who} className="cache-row" data-kel={row.kel}>
        <small className="caption">{row.who}</small>
        {row.bars.map(([label, w, text]) => (
          <div key={label} className="cache-bar"><span>{label}</span><i><b style={{ width: `${w}%` }} /></i><em>{text}</em></div>
        ))}
      </div>
    ))}
  </Reveal>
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
      <section id="desktop" className="section frame grid" aria-labelledby="h-desktop">
        <Marker n="03" label="ALSO FROM KELL · DESKTOP APP" />
        <Reveal className="statement">
          <h2 id="h-desktop" className="h1">Run Ways on your own computer. <span className="dim">For less, alongside your rooms and your coding agent.</span></h2>
        </Reveal>
        <Reveal className="cache-copy stack">
          <p className="lead">kell for Windows runs a Way in its own folder on your machine, so it costs less than on the website. Every run is listed under Executions, step by step, with its files.</p>
          <p>The same app holds your rooms and your coding agent, with one sign-in, and it updates itself.</p>
        </Reveal>
      </section>

      {/* 04 ROOMS (the old "one room" section) */}
      <section id="rooms" className="section frame grid" aria-labelledby="h-room">
        <Marker n="04" label="ALSO FROM KELL · ROOMS" />
        <Reveal className="statement">
          <h2 id="h-room" className="h1">Ten tabs and copy-paste. <span className="dim">Or one room for your team and its agents.</span></h2>
        </Reveal>
        <Reveal className="cache-copy stack">
          <p className="lead">Every Way runs in a room. The same rooms hold your team, the agent of your choice and your pal&rsquo;s agents in one chat.</p>
          <p>Call any agent with its owner&rsquo;s approval, and its answer lands where everyone sees it. The work lands in one canvas everyone edits at once, with every version kept.</p>
        </Reveal>
        <Compare rows={roomRows} />
      </section>

      {/* 05 CODING AGENTS: the old homepage, kept as a related product with its film */}
      <section id="coding" className="section frame grid" aria-labelledby="h-cache">
        <Marker n="05" label="ALSO FROM KELL · CODING AGENTS" />
        <Reveal className="statement">
          <h2 id="h-cache" className="h1">Cut LLM API bills by half. <span className="dim">With cache retention and tool search.</span></h2>
        </Reveal>
        <Reveal className="cache-copy stack">
          <p className="lead">Most routers switch your agent&rsquo;s model mid-session, and every switch throws away the prompt cache you&rsquo;ve already paid for. keळ never switches your agent&rsquo;s model: your cache keeps working, and the bill still comes down.</p>
          <p>It also searches thousands of tool servers for the one that fits each request, and runs it for you. In our tests the right tool was in the top five 98% of the time.</p>
        </Reveal>
        <Compare rows={cacheRows} />
        <Compare rows={toolRows} />
      </section>

      <FilmPlayer label="The kell coding-agent film" />

      <section className="section frame grid" aria-labelledby="h-action">
        <Reveal className="statement">
          <h2 id="h-action" className="h1">Models, tools and agents at work. <span className="dim">Watch it happen.</span></h2>
        </Reveal>
        <ActionWalkthrough />
        <MonthInRepo />
        <div className="month results">
          <div className="month-head">
            <div>
              <small className="caption dim">From our tests</small>
              <p className="lead" style={{ marginTop: 4 }}>Over many tasks, about half the cost.</p>
            </div>
          </div>
          <div className="month-stats">
            <div><b>~50%</b><span>less, on average, per task</span></div>
            <div><b>77%</b><span>of tasks done by cheaper models</span></div>
            <div><b>93% &rarr; 91%</b><span>of tasks solved: your model alone, then with keळ</span></div>
          </div>
          <p className="action-note">Measured on public coding benchmarks (DS-1000, BIRD, IFEval, BoolQ, OpenAPI, MultiPL-E), October 2026. Some tasks cost more than your model alone; the total cost less.</p>
        </div>
      </section>

      {/* 06 USE IT */}
      <section id="use" className="section close frame grid" aria-labelledby="h-use">
        <Marker n="06" label="USE IT" />
        <Reveal className="statement">
          <h2 id="h-use" className="h1">Start with a Way. <span className="dim">Or install kell for Windows.</span></h2>
        </Reveal>
        <Reveal className="desktop-install" delay={120}>
          <DesktopInstall />
        </Reveal>
        <div className="close-links close-links-2">
          <Link href="/">Browse Ways <span>→</span></Link>
          <Link href="/docs">Read the docs <span>→</span></Link>
        </div>
      </section>
    </>
  );
}
