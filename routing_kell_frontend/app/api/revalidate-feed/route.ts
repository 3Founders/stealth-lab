import { NextRequest, NextResponse } from "next/server";
import { revalidateTag } from "next/cache";

/**
 * Slice 30 — On-demand granular cache invalidation (`revalidateTag("public-feed")`).
 * Triggered by backend publish/approve/edit/hide hooks instead of broad `revalidatePath("/")`.
 */
export async function POST(request: NextRequest) {
  const expected = (process.env.REVALIDATE_SECRET || "").trim();
  if (!expected) {
    return NextResponse.json({ error: "REVALIDATE_SECRET not configured" }, { status: 503 });
  }
  const provided =
    request.headers.get("x-revalidate-secret")?.trim() ||
    (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "").trim();
  if (!provided || provided !== expected) {
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  }

  let tag = "public-feed";
  try {
    const body = (await request.json().catch(() => null)) as { tag?: string } | null;
    if (body?.tag && /^[a-z0-9:_-]{1,64}$/i.test(body.tag)) {
      tag = body.tag;
    }
  } catch {
    /* default tag */
  }

  revalidateTag(tag);
  return NextResponse.json({ ok: true, revalidated: tag });
}
