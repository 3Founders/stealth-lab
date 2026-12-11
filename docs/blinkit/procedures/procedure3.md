# Live Web Research Brief via Exa MCP (BYO Key / OAuth)

Searches the live web through the registered Exa MCP server (`web_search_exa`) using your own Exa OAuth sign-in or API key, then synthesizes a clean, cited HTML research brief that opens directly in Kell's Canvas.

Specializes: Live Technical Research
Visibility: public
Pricing: free
Data-Class: standard
Needs: Research question or topic, Target audience (optional)

## Steps

1. [Define your research topic][human][human:self]
   - assignee: buyer
   - do: Enter the topic or question you want researched on the live web, and optionally specify who will read the brief (e.g., engineering team, investor, founder).
   - needs: Research question or topic, Target audience (optional)
   - outputs: research_request

2. [Run live semantic web search via Exa MCP][tool][tool:01a26346-a0da-7559-97b6-be2c7352359b/web_search_exa]
   - prompt: Search the live web for authoritative, recent primary sources, benchmarks, and engineering write-ups answering the user's research question. Return cited highlights with titles, dates, and URLs.
   - outputs: exa_results

3. [Synthesize cited HTML research brief][model][auto]
   - prompt: Using the user's research topic, optional audience, and the live Exa search results from Step 2, write a crisp, standalone, single-file HTML research brief (`brief.html`). Include an executive summary, 3–5 key findings with inline clickable citations (exact URLs returned by Exa — never invent a URL), a comparison table of approaches/tools found, and open questions. Style with clean editorial typography, generous whitespace, and `@media print` support. Return ONLY the complete `<!DOCTYPE html>...</html>` document.
   - outputs: brief_html
   - produces: brief.html
   - check: $.brief_html != ''
