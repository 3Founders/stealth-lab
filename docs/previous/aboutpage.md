# Archived About Page Sections & Pricing Page

This folder preserves the previously shipped **About page sections (`04`–`06`)** and the **`/pricing` page** so they can be restored cleanly at any time without losing copy, components, or benchmarks.

---

## 1. Archived `/pricing` Page

- **Archived files:**
  - [`docs/previous/pricing/page.tsx`](./pricing/page.tsx) (moved from `routing_kell_frontend/app/pricing/page.tsx`)
  - [`docs/previous/pricing/pricing-page.test.tsx`](./pricing/pricing-page.test.tsx) (moved from `routing_kell_frontend/tests/pricing-page.test.tsx`)
- **Nav links removed:**
  - `routing_kell_frontend/components/Header.tsx`: `{ href: "/pricing", label: "Pricing" },`
  - `routing_kell_frontend/components/Footer.tsx`: `["Pricing", "/pricing"]` inside the `Product` column.

### How to restore `/pricing`
1. Move the archived route and its test back into Next.js:
   ```bash
   mkdir -p routing_kell_frontend/app/pricing
   git mv docs/previous/pricing/page.tsx routing_kell_frontend/app/pricing/page.tsx
   git mv docs/previous/pricing/pricing-page.test.tsx routing_kell_frontend/tests/pricing-page.test.tsx
   ```
2. Re-add the nav links:
   - In `routing_kell_frontend/components/Header.tsx`, add `{ href: "/pricing", label: "Pricing" },` to the nav items array.
   - In `routing_kell_frontend/components/Footer.tsx`, add `["Pricing", "/pricing"]` to the `Product` items array.
3. Run `npx tsc --noEmit` in `routing_kell_frontend/` and push to `origin/main`.

---

## 2. Archived About Page Sections (`04` Rooms, `05` Coding Agents, `06` Use It)

Removed from `routing_kell_frontend/app/about/page.tsx` in commit `985ed2ea` (full prior version also lives in git history at `dc6a3ab4:routing_kell_frontend/app/about/page.tsx`).

### How to restore the About page sections
1. **Option A (fastest — from git):**
   ```bash
   git checkout dc6a3ab4 -- routing_kell_frontend/app/about/page.tsx
   ```
2. **Option B (selective — paste back into `routing_kell_frontend/app/about/page.tsx`):**
   - Restore the imports:
     ```tsx
     import ActionWalkthrough from "@/components/ActionWalkthrough";
     import MonthInRepo from "@/components/MonthInRepo";
     import DesktopInstall from "@/components/DesktopInstall";
     ```
   - Append to `rail`:
     ```tsx
     { id: "rooms", label: "Rooms" },
     { id: "coding", label: "Coding agents" },
     { id: "use", label: "Use it" },
     ```
   - Restore the comparison rows + `Compare` helper:
     ```tsx
     type Row = { who: string; kel: boolean; bars: [string, number, string][] };

     const cacheRows: Row[] = [
       { who: "A router that switches models mid-session", kel: false, bars: [["prompt cache", 4, "lost: everything reread at full price"], ["your bill", 100, "savings eaten by the rereads"]] },
       { who: "keळ", kel: true, bars: [["prompt cache", 100, "kept"], ["your bill", 50, "about half, over time"]] },
     ];

     const toolRows: Row[] = [
       { who: "An agent with the tools you installed", kel: false, bars: [["tools", 5, "only the few you set up, fit or not"], ["setup", 100, "by hand, for each tool"]] },
       { who: "keळ", kel: true, bars: [["tools", 100, "thousands, searched for every request"], ["setup", 3, "none; sign in once if a tool needs it"]] },
     ];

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
     ```
   - Paste sections `04`, `05`, the coding-agent film + `ActionWalkthrough`/`MonthInRepo`, and section `06` right after section `03` (`#desktop`):
     ```tsx
      {/* 04 ROOMS */}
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

      {/* 05 CODING AGENTS */}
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
     ```
   - Remove the `close` class from section `03` (`#desktop`) when restoring section `06`.
