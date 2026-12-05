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
  { id: "top", label: "What kell is" },
  { id: "how", label: "How it works" },
  { id: "make", label: "Publish a Way" },
  { id: "desktop", label: "Desktop app" },
  { id: "rooms", label: "Rooms" },
  { id: "coding", label: "Coding agents" },
  { id: "use", label: "Use it" },
];

// How a Way gets done, in the order a buyer meets it.
const how = [
  ["Find a Way", "Search the published Ways by what you want done. Each one says what it produces, shows a sample and its reviews."],
  ["Pay for one run", "One payment buys one run, from \u20b929. The price is set from what the Way really costs to run, not typed by anyone."],
  ["It runs", "On the website in its own sandbox, or on your computer with the desktop app. A step that needs you asks, and you can add anything mid-run."],
  ["Checked before you pay", "Two independent judges read every AI step. You are charged only if the result passes; otherwise you get a free retry, and a refund if it fails twice."],
];

// What a creator gets.
const make = [
  ["Write it once", "Describe the result and the steps that get there. kell reviews each step and tells you what to fix."],
  ["Your steps stay yours", "Buyers see your description, a sample and reviews. Only you see the steps."],
  ["Priced for you", "kell measures what your Way costs to run and prices it to cover that, your share, tax and fees."],
  ["Earn from every run", "25% of what kell receives for each run that passes the quality check, held 7 days, then paid out."],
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

      {/* WHAT KELL IS (owner, 2026-12-05: "the main focus should be on our tasks thing") */}
      <section id="top" className="hero frame grid" aria-labelledby="h-hero">
        <h1 id="h-hero" className="display">
          <span className="ln" style={{ "--d": "0ms" } as React.CSSProperties}><span>Get the task <span className="hl">done</span>,</span></span>
          <span className="ln l2" style={{ "--d": "90ms" } as React.CSSProperties}><span>not just started.</span></span>
        </h1>
        <Reveal className="hero-sub stack" delay={250}>
          <p className="lead">kell is a marketplace of Ways: tested procedures that turn what you give them into a finished result. Pay per run, and only for a result that passes kell&rsquo;s quality check.</p>
          <div className="close-links close-links-2" style={{ marginTop: 8 }}>
            <Link href="/">Browse Ways <span>→</span></Link>
            <Link href="/submit">Publish a Way <span>→</span></Link>
          </div>
        </Reveal>
        <InteractiveLogo />
      </section>

      {/* The Ways film (2026-12-05): from too many tabs to a checked, finished result. */}
      <FilmPlayer src="/films/kell-ways.mp4" poster="/films/kell-ways.jpg" label="The kell Ways film" />

      {/* 01 HOW IT WORKS */}
      <section id="how" className="section frame grid" aria-labelledby="h-how">
        <Marker n="01" label="HOW IT WORKS" />
        <Reveal className="statement">
          <h2 id="h-how" className="h1">Pick a Way, give it your task. <span className="dim">Pay only for a result that passes.</span></h2>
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

      {/* 02 PUBLISH A WAY */}
      <section id="make" className="section frame grid" aria-labelledby="h-make">
        <Marker n="02" label="PUBLISH A WAY" />
        <Reveal className="statement">
          <h2 id="h-make" className="h1">Know how to get something done? <span className="dim">Publish it as a Way and earn from every run.</span></h2>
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
          <Link href="/submit">Submit a Way <span>→</span></Link>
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
