import { NextResponse } from "next/server";

const MCP_ORIGIN =
  process.env.NEXT_PUBLIC_KELL_MCP_URL?.replace(/\/$/, "") || "https://mcp.kell.org.in";

export async function GET(
  _req: Request,
  context: { params: Promise<{ id: string }> },
): Promise<Response> {
  const { id } = await context.params;
  const cleanId = (id || "").trim();
  if (!cleanId || cleanId.includes("/") || cleanId.includes("..")) {
    return NextResponse.json({ code: "WAY_NOT_FOUND", message: "invalid way id" }, { status: 404 });
  }

  const upstream = await fetch(`${MCP_ORIGIN}/v1/ways/${encodeURIComponent(cleanId)}/procedure.md`, {
    headers: { Accept: "text/markdown" },
    cache: "no-store",
  });

  const body = await upstream.text();
  const contentType = upstream.headers.get("content-type") || "text/plain; charset=utf-8";
  const cacheControl = upstream.headers.get("cache-control");
  const headers: Record<string, string> = { "Content-Type": contentType };
  if (cacheControl) headers["Cache-Control"] = cacheControl;

  return new NextResponse(body, { status: upstream.status, headers });
}
