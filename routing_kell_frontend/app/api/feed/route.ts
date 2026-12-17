import { NextRequest, NextResponse } from "next/server";
import { MCP_ORIGIN } from "@/lib/connector";

/**
 * Slice 30 — Edge-cached public feed proxy (`GET /api/feed`).
 *
 * Sets `Vercel-CDN-Cache-Control` with `stale-if-error=86400` separately from browser
 * `Cache-Control` so Vercel's Edge CDN serves cached feed JSON in <50ms AND keeps
 * `kell.org.in/` online for up to 24 hours if Railway `kell-mcp` restarts or 502s.
 */
export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const forward = new URLSearchParams();
  const q = (searchParams.get("q") || "").trim().slice(0, 200);
  const goalId = (searchParams.get("goal_id") || "").trim().slice(0, 64);
  const cursor = (searchParams.get("cursor") || "").trim().slice(0, 256);
  const limit = Math.max(1, Math.min(Number(searchParams.get("limit") || 12) || 12, 50));
  const offset = Math.max(0, Math.min(Number(searchParams.get("offset") || 0) || 0, 10000));

  if (q) forward.set("q", q);
  if (goalId) forward.set("goal_id", goalId);
  if (cursor) forward.set("cursor", cursor);
  forward.set("limit", String(limit));
  forward.set("offset", String(offset));

  try {
    const upstream = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/public?${forward.toString()}`, {
      headers: { Accept: "application/json" },
      next: { revalidate: 30, tags: ["public-feed"] },
    });
    if (!upstream.ok) {
      return NextResponse.json(
        { error: `upstream answered ${upstream.status}` },
        { status: upstream.status >= 500 ? 502 : upstream.status },
      );
    }
    const payload = await upstream.json();
    return NextResponse.json(payload, {
      status: 200,
      headers: {
        "Cache-Control": "public, max-age=10, stale-while-revalidate=60",
        "Vercel-CDN-Cache-Control": "s-maxage=30, stale-while-revalidate=300, stale-if-error=86400",
      },
    });
  } catch {
    return NextResponse.json({ error: "feed origin unreachable" }, { status: 502 });
  }
}
