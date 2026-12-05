# kell: from too many tabs to done

GOAL:    A viewer who has juggled tabs and unchecked AI drafts believes kell gets the task finished and checked,
         and that they pay only for a result that passes. They go to kell.org.in to find a Way.
OUTPUT:  HyperFrames, 1920 x 1080, 30 fps
TIME:    45.5 s x 30 = 1365 frames. No music (no source on this machine: no HeyGen, no local MusicGen); bundled
         sound effects on visible actions only.

LOOK:    kell's own brand (routing_kell_frontend/app/globals.css), not a generated default:
         ground #F8F6EF paper, flat, no gradient; ink #171717; surface #FFFFFF for product UI;
         accent #FFD21F yellow, one focus per frame (the passed check, the price, the mark);
         cobalt #193A70 only for "running"; grey #777773 for secondary text; rules rgba(23,23,23,.13).
         Display: Barlow 500 (the site's fallback for Bahnschrift), 112 px titles, -1.5% tracking, max 6 words a line.
         Body: Barlow 400, 34 px; UI text at 1.8x real size, never under 28 px.
         Medium: kell's real product UI, rebuilt piece by piece from the site's components at 1.8x, on the paper ground.
         Shadow on product panels: 0 24px 60px rgba(0,0,0,.12). No grain, no vignette.
OBJECTS: browser tabs (title + favicon dot + close x), a half-written doc with red "[TODO]" marks, an AI chat answer
         with "[citation needed]"; kell's search pill (search icon, placeholder, black Search button); a Way card
         (thumbnail, title, facts line); the buy box (price, Buy now, three promises); the run screen (step rail with
         number marks, page with title and output); a quality badge ("2 reviewers"); a file row (name, size, View,
         Download); the kell wordmark and mark (assets/img).
MOTION:  enter = power3.out 0.5 s; move = power2.inOut 0.5 s; exit = power2.in 0.3 s; camera push = expo.inOut 0.6 s.
         Springs only on the badge and the mark (back.out(1.6)). Staggers 4 frames. One hero move per shot.
SHOTS:
  S1  0.0-3.5   Tabs pile up across the top and multiply; a doc fills with red [TODO]s. Title "Started. Not finished."
                Sound: soft clicks as tabs open.
  S2  3.5-7.0   An AI answer types in, ends in "[citation needed]"; a cursor hovers, a "?" mark. Title
                "And is it even right?" Whoosh into S3.
  S3  7.0-10.5  Everything collapses (scale to a point) into kell's search pill; cursor types "market research report";
                title above "One place to get it done". Key ticks.
  S4 10.5-14.0  The search pill becomes the top of the Ways page: the Market research Way card rises; cursor clicks it.
                Click.
  S5 14.0-18.5  Push into the buy box. "₹29 per run" (marked illustrative), Buy now, the three promises. Punch-in on
                "Charged only if the result passes kell's quality check" (yellow underline). Title "Checked before you
                pay". Cursor clicks Buy now. Click.
  S6 18.5-26.5  The run screen. Steps tick done in the rail (real titles from the Market research Way). A step's badge
                says "2 reviewers: not yet. Sources missing" then "Redone" then "2 reviewers: passed" (yellow).
                Title "Every step checked. Redone if not." Pops on the badge.
  S7 26.5-31.0  Payoff: the Results page: "What this run produced", research-brief.md 5 KB, "and 8 more", Download all;
                the file rows land one after another. Title "Done. Not just started." Riser into impact once.
  S8 31.0-34.5  Claim on the paper ground: "Not right? You don't pay." with "Free retry. Refund if it fails twice."
  S9 34.5-41.5  One slot that rebuilds: "Run Ways on your computer: kell for Windows", "Work with your team and
                agents: Rooms", "Know how to get something done? Publish a Way". Whoosh per change.
  S10 41.5-45.5 End card: the kell mark lands (spring), the wordmark wipes in beside it, then "kell.org.in" and a black
                "Find a Way" button. Hold 2 s.
BANNED:  dark void; glow, particles; purple/blue gradients, glass cards; everything centred and fading up at once;
         three cards in a row (S9 is one slot, not three cards); logo docked in a corner; titles moving while read;
         typing into a prompt box as the opener (it is a story step at 7 s, after the tension); invented dashboards;
         any claim the product does not make ("always", "guaranteed result", numbers not in the source).
QA:      frame 0 (tabs, readable title soon), 5.0 s (AI answer + question), 9.0 s (search pill typed), 12.5 s (card),
         16.5 s (buy box with promise highlighted), 22 s (badge "not yet"), 25 s (badge "passed"), 29 s (results),
         33 s (claim), 37 s (product slot), 42 s (end card).
