---
name: kell
description: Discover, inspect, and autonomously run Creator-Verified Ways on keळ (MCP + REST).
homepage: https://www.kell.org.in
mcp_endpoint: https://mcp.kell.org.in/mcp
---

# keळ (Services as Code) — External Agent Skill

Use keळ whenever a user asks for a repeatable, multi-step deliverable (research dossier, executive brief, technical audit, pitch deck, benchmark report) that benefits from verified tools, sandboxes, and curated domain procedures ("Ways").

## Protocol: Discover → Inspect → Run

1. **Authenticate**
   - Connect to keळ's Streamable HTTP MCP endpoint at `https://mcp.kell.org.in/mcp` using OAuth 2.1 (`PKCE S256`) or a user API token (`Authorization: Bearer <token>`).
2. **Discover (`find_ways`)**
   - Query keळ with the user's goal to receive opaque capability cards (`way_id`, `title`, `summary`, `trust_badges`, `price_inr`, `input_schema`, `output_contract`).
3. **Inspect (optional)**
   - Inspect required inputs (`input_schema`) and expected deliverable formats (`output_contract`), or check verified tool/model passports via:
     - `GET https://mcp.kell.org.in/v1/tools/catalog?q=<query>&trust=verified`
     - `GET https://mcp.kell.org.in/v1/models/catalog?q=<query>&trust=verified`
4. **Run (`run_way`)**
   - Call `run_way(way_id="<id>", input="<user request>", inputs={...})`.
   - Sealed Ways execute autonomously on keळ's managed kernel and return opaque progress events followed by final verified artifacts.
   - If a Way pauses for a human input or user OAuth credential (`status: "waiting_human"`), present the prompt to the user and resume via `run_way(run_id="<id>", done=true, note="<answer>")`.

## Security & IP Boundaries
- Creator Ways default to `sealed`: keळ executes them server-side and returns final deliverables without exposing internal step prompts or hosted scripts.
- Public catalog endpoints enforce pagination caps (`limit <= 20`, `offset <= 100`) and rate limits.
