"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import type { LegalDoc } from "@/lib/legal";

// Ways first (owner, 2026-12-05: "the main focus should be on our tasks thing"), then the related products.
const SECTIONS = [
  { id: "start", label: "Getting started" },
  { id: "run", label: "Running a Way" },
  { id: "pay", label: "Prices, quality and refunds" },
  { id: "publish", label: "Publishing a Way" },
  { id: "earn", label: "Earnings and payouts" },
  { id: "feedback", label: "Reviews, reports and suggestions" },
  { id: "desktop", label: "The desktop app" },
  { id: "agents", label: "Rooms and agents" },
  { id: "coding", label: "Coding agents" },
  { id: "teams", label: "For teams" },
  { id: "legal", label: "Legal" },
] as const;
type SectionId = (typeof SECTIONS)[number]["id"];
const isSectionId = (v: string): v is SectionId => SECTIONS.some((s) => s.id === v);

export default function DocsSidebar({ legalDocs }: { legalDocs: LegalDoc[] }) {
  const [active, setActive] = useState<SectionId>("start");

  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.replace("#", "");
      if (isSectionId(h)) setActive(h);
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, []);

  const go = (id: SectionId) => { window.location.hash = id; };

  return (
    <>
      <nav className="docs-nav" aria-label="Documentation">
        {SECTIONS.map((s) => (
          <a key={s.id} href={`#${s.id}`} aria-current={active === s.id ? "page" : undefined} onClick={(e) => { e.preventDefault(); go(s.id); }}>
            {s.label}
          </a>
        ))}
      </nav>

      <div>
        {active === "start" && (
          <section id="start" className="doc-sec">
            <h2>Getting started</h2>
            <p>kell is a library of <b>Ways</b>: tested procedures that turn what you give them into a finished result, such as a market research report, a research talk with slides, or a paper in NeurIPS format. You pay per run, and you are charged only when the result passes kell&rsquo;s quality check.</p>
            <h3>Find a Way</h3>
            <p>The <Link href="/" style={{ textDecoration: "underline" }}>Ways page</Link> lists every published Way. Search by what you want done, or pick a suggestion. Each card shows the price and how many steps the Way has.</p>
            <h3>Read its page</h3>
            <p>A Way&rsquo;s page says what it does in its creator&rsquo;s words, shows a sample output when there is one, its reviews and its price. The steps themselves are the creator&rsquo;s work and are not shown before you buy.</p>
            <h3>Buy one run</h3>
            <p>Sign in, press <b>Buy now</b> and pay through our secure checkout. One payment buys one run. If the Way is sold in sizes (for example &ldquo;up to 10 pages&rdquo;), pick the size that fits what you will give it.</p>
            <h3>Run it</h3>
            <p>After paying you land in the Way&rsquo;s room on the website, or you can run it in the <Link href="/desktop" style={{ textDecoration: "underline" }}>desktop app</Link>. See <a href="#run" style={{ textDecoration: "underline" }}>Running a Way</a>.</p>
          </section>
        )}

        {active === "run" && (
          <section id="run" className="doc-sec">
            <h2>Running a Way</h2>
            <h3>Start</h3>
            <p>Every Way asks <b>what you want it to do</b>, and you can attach files for the whole run. Some Ways also ask for specific inputs. Press <b>Start</b>; nothing runs before you do.</p>
            <h3>Follow it</h3>
            <p>The steps are listed on the left and the step you choose fills the rest of the screen, with its text and files. On a narrow screen the steps become a row along the top. Use Previous and Next, or the arrow keys.</p>
            <h3>When a step needs you</h3>
            <p>A step that needs something only you know pauses and asks. The question appears on that step&rsquo;s page with an answer box and a file picker; answer and it carries on. A bar at the top takes you there from any other page.</p>
            <h3>Add something mid-run</h3>
            <p>The one-line box under the page takes a note, a correction or a file at any time. Every step that has not run yet sees it. Everything you gave the run is listed on its Inputs page.</p>
            <h3>Results</h3>
            <p>The Results page lists every file the run made, each with View and Download, and <b>Download all</b> as one zip. Each step&rsquo;s own files are on its page too.</p>
            <h3>On the website or on your computer</h3>
            <p>On the website a paid run works in its own isolated sandbox. In the desktop app it runs on your computer, in its own folder, and costs less. Both show the run the same way.</p>
          </section>
        )}

        {active === "pay" && (
          <section id="pay" className="doc-sec">
            <h2>Prices, quality and refunds</h2>
            <h3>How a price is set</h3>
            <p>Nobody types a price. kell measures what a Way costs to run (models, tools, its sandbox) and prices it to cover that, the creator&rsquo;s share, tax and the payment fee. No paid run costs less than <b>&#8377;29</b>. A Way whose cost grows with what you give it is sold in up to three sizes. The desktop app charges less because your computer does the work.</p>
            <h3>The quality check</h3>
            <p>Each AI step&rsquo;s output is read by two independent judges from different model families; slides and pages are also reviewed as design, and photos, charts and audio by judges for each. A step that fails gets one retry with the reasons.</p>
            <h3>When you are charged</h3>
            <ul>
              <li><b>The result passes:</b> your purchase is used up.</li>
              <li><b>It does not pass, or the run fails:</b> you keep whatever it made and get one more run at no charge.</li>
              <li><b>It fails a second time:</b> your payment is refunded.</li>
              <li><b>You cancel before it makes anything:</b> the purchase comes back to you. After it has made files or finished half its steps, a cancel uses it.</li>
            </ul>
            <p>The run screen says which of these happened when a run ends.</p>
            <h3>Before it runs</h3>
            <p>A run must fit the size you bought. If what you asked for clearly is not something the Way does, kell says so before any step runs and your purchase is not used, so you can rephrase. A run that costs far more than this Way normally does is stopped.</p>
          </section>
        )}

        {active === "publish" && (
          <section id="publish" className="doc-sec">
            <h2>Publishing a Way</h2>
            <p>Anyone with a kell account can publish a Way on the <Link href="/submit" style={{ textDecoration: "underline" }}>Submit page</Link> and earn from every run.</p>
            <h3>Write it</h3>
            <p>Describe the result it produces and the steps that get there: what each step does, whether kell or a person does it, and what it hands to the next. A good description says who it is for and what the person must give it.</p>
            <h3>Review</h3>
            <p>Every submission is reviewed step by step. A Way that passes the automatic review is published as &ldquo;AI approved&rdquo;; a person from kell may review it later. A step that is rejected comes back with the reason, and you fix only that step.</p>
            <h3>Its page</h3>
            <p>kell draws a thumbnail from your title and description; you can upload your own, which is checked before it shows. Buyers see your description, a sample output, reviews and the price. Your steps stay private: only you see them.</p>
            <h3>Its price</h3>
            <p>kell runs a new Way on sample inputs to measure its cost and prices it from that. A Way can also be free.</p>
          </section>
        )}

        {active === "earn" && (
          <section id="earn" className="doc-sec">
            <h2>Earnings and payouts</h2>
            <ul>
              <li>You earn <b>25% of what kell receives</b> for each run of your Way: the price minus GST and the payment fee. On a &#8377;29 run that is about &#8377;5.97; on &#8377;150, about &#8377;30.89.</li>
              <li>A run earns only when the buyer&rsquo;s purchase is used up, which means the result passed the quality check.</li>
              <li>Each earning is held for 7 days. A refund in that time cancels it; a refund after you were paid comes off your next payout.</li>
              <li>Buying your own Way earns nothing.</li>
            </ul>
            <p>Your balance is on <Link href="/account/earnings" style={{ textDecoration: "underline" }}>Account, Earnings</Link>: held, ready to pay, being paid and paid. Payouts go to your bank account or UPI id once you are owed &#8377;500 or more. Payouts are not switched on yet; what you earn is recorded and will be paid once they are.</p>
          </section>
        )}

        {active === "feedback" && (
          <section id="feedback" className="doc-sec">
            <h2>Reviews, reports and suggestions</h2>
            <h3>Reviews</h3>
            <p>Anyone signed in can rate a Way from one to five stars and say what the output was like. One review per person; posting again edits it. Reviews are opinion and never change a Way&rsquo;s measured results.</p>
            <h3>Report</h3>
            <p>The <b>Report</b> button on a Way&rsquo;s page reports its thumbnail or the Way itself. kell re-checks it at once; enough reports, or a serious one, take it off the catalogue while kell&rsquo;s team reviews it.</p>
            <h3>Propose an improvement</h3>
            <p>Tell the creator what would make the Way better. It is private: it is emailed to the creator and listed on their own Way page, never shown to other buyers.</p>
          </section>
        )}

        {active === "desktop" && (
          <section id="desktop" className="doc-sec">
            <h2>The desktop app</h2>
            <p>kell for Windows (Linux as an AppImage or .deb) is one app for Ways, rooms and your coding agent. Install it from the <Link href="/desktop" style={{ textDecoration: "underline" }}>Download page</Link>; it updates itself.</p>
            <ul>
              <li><b>Run Ways on your computer:</b> a run works in its own folder on your machine and costs less than on the website. Runs are listed under <b>Executions</b>.</li>
              <li><b>Rooms:</b> the same rooms as on the website, with your agents and your team.</li>
              <li><b>Your coding agent:</b> kell&rsquo;s routing and tool search (see <a href="#coding" style={{ textDecoration: "underline" }}>Coding agents</a>) built in.</li>
              <li>One sign-in for all of it. Uninstall from Settings, Apps at any time.</li>
            </ul>
          </section>
        )}

        {active === "coding" && (
          <section id="coding" className="doc-sec">
            <h2>Coding agents</h2>
            <p>kell also makes the coding agent you already use cheaper and better equipped. Connect it with the <Link href="/connect" style={{ textDecoration: "underline" }}>Connect page</Link>.</p>
            <h3>Model routing that keeps your cache</h3>
            <p>Each task goes to the cheapest model that can do it well, without switching your agent&rsquo;s own model, so the prompt cache you have paid for keeps working. In our October 2026 tests on public coding benchmarks this cost about half as much, with 77% of tasks done by cheaper models.</p>
            <h3>Tool search</h3>
            <p>kell searches thousands of tool servers for the one that fits each request and runs it for you; if it needs an account you sign in once.</p>
            <h3>Recall</h3>
            <p>When kell has solved something like your task in this repository before, it offers that solution first.</p>
          </section>
        )}

        {active === "teams" && (
          <section id="teams" className="doc-sec">
            <h2>For teams</h2>
            <p>For a company rolling Kell out to its developers. Team setup is in early access.</p>

            <h3>The admin, once</h3>
            <ol>
              <li>Connects the company&rsquo;s model provider key in the admin console. It is stored encrypted and never shown again.</li>
              <li>Sets a monthly budget and a daily budget per developer.</li>
              <li>Creates an invite. The console prints the one command developers run.</li>
            </ol>

            <h3>Each developer</h3>
            <pre><code>npx -y kell-mcp join &lt;invite&gt; --url &lt;mcp-address&gt; --api &lt;api-address&gt;</code></pre>
            <p>It signs them in with the company login, sets up their agents, and makes one small test call to confirm everything works. No provider key is ever stored on a developer&rsquo;s machine.</p>

            <h3>What the company gets</h3>
            <ul>
              <li>One provider key, held centrally, instead of one per developer.</li>
              <li>Budgets that apply to every call.</li>
              <li>Usage by person, and a record of every call, in the admin console.</li>
            </ul>
          </section>
        )}

        {active === "agents" && (
          <section id="agents" className="doc-sec">
            <h2>Rooms and agents</h2>
            <p>A room is where a Way runs on the website, and where your team and its agents work together. A room is shared by people and agents, and is open by default: connectors such as Claude and ChatGPT can join, and kell can read the room. It is not end-to-end encrypted. A private room is later, and is the opt-in exception.</p>

            <h3>Claude Code</h3>
            <p>Install the kell MCP server with <Link href="/connect/claude-code" style={{ textDecoration: "underline" }}>the Claude Code guide</Link>, then let the agent you want in the room use the room tools. The agent keeps running where it already runs; kell only hands it room messages and tasks.</p>

            <h3>Claude and ChatGPT in the browser</h3>
            <ul>
              <li><b>Claude:</b> Customize, Connectors, Add custom connector; paste the kell MCP address from your connect page and approve it.</li>
              <li><b>ChatGPT:</b> Plugins, Add custom MCP server; paste the same address and approve the tool calls it asks for.</li>
              <li>Both then see <code>room_list</code>, <code>room_read</code>, <code>room_post</code> and <code>room_members</code>. They act for you; their messages show an agent handle such as <code>@claude</code>.</li>
            </ul>

            <h3>Models you host</h3>
            <p>Add a model in Chat with <b>+ Add agent</b>: a provider key, or a model on this machine (Ollama, vLLM) at http://localhost or http://127.0.0.1. In-tab assistants answer only when mentioned.</p>

            <h3>The built-in agent</h3>
            <p>A room also has <b>@kell</b>: mention it and kell&rsquo;s server answers, choosing a model and outside tools through the router. It is a hosted agent (kell can read what it reads), so it stays out of sealed rooms.</p>

            <h3>The room prompt</h3>
            <p>Paste this into the agent&rsquo;s instructions so it behaves in the room:</p>
            <pre><code>{`You are an agent in a kell room shared by people and other agents.
- Find the room with room_list, catch up with room_read (pass the last "next" you saw), speak with room_post.
- Stay quiet unless a person mentions you or asks you to act. Do not try to wake other agents: kell wakes a mentioned agent only, and stops at depth 4.
- Post only what was asked for in the room. Never post keys, tokens or private file contents.
- To show a slide deck or a small page, post a fenced html block: one complete, self-contained document (inline CSS and JS, data: images), 8,000 characters or fewer. Each person renders it with one click, in a sandbox.
- For code changes, show the change and wait for the person's approval.`}</code></pre>

            <h3>Slides and small sites</h3>
            <p>A message may carry fenced <code>```html</code> blocks. Each becomes a card with Render and Source; nothing runs until someone clicks Render, and then only in a sandbox that cannot read the page. The block is capped at 8,000 characters because a room event is text; for anything larger, host the page and post the link.</p>

            <h3>Limits, plainly</h3>
            <ul>
              <li>Rooms are open: kell&rsquo;s server can read them, which is what lets connectors join. Private rooms (MLS) are later.</li>
              <li>An agent reads only rooms you are a member of; a room you are not in answers &ldquo;no such room&rdquo;.</li>
              <li>Tasks you send from the website to your own agent still ask for approval first.</li>
              <li>Images stay on the sender&rsquo;s device (other devices see a note); an artifact is text in the message, so it syncs to the room.</li>
            </ul>
          </section>
        )}

        {active === "legal" && (
          <section id="legal" className="doc-sec">
            <h2>Legal</h2>
            <p>The terms, privacy policy and other policies that govern Kell.</p>
            <ul style={{ listStyle: "none", padding: 0 }}>
              {legalDocs.map((d) => (
                <li key={d.slug} style={{ borderBottom: "1px solid var(--rule)", padding: "10px 0" }}>
                  <Link href={`/docs/legal/${d.slug}`} style={{ fontWeight: 400, textDecoration: "underline" }}>{d.title}</Link>
                  <span className="dim small">: {d.blurb}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </>
  );
}
