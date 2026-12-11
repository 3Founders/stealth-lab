import { NextResponse, type NextRequest } from "next/server";

/**
 * HTTP content negotiation for open-web Ways:
 *   curl -H "Accept: text/markdown" https://kell.org.in/way/<id>
 * rewrites internally to `/way/<id>/procedure.md`, returning raw `procedure.md` for free public
 * Ways and 402 Payment Required for paid Ways. Normal browsers (`Accept: text/html, ...`) are
 * unaffected and receive the interactive Way page.
 */
export function middleware(req: NextRequest) {
  if (req.method !== "GET" && req.method !== "HEAD") {
    return NextResponse.next();
  }
  const accept = (req.headers.get("accept") || "").toLowerCase();
  const wantsMarkdown =
    accept.includes("text/markdown") ||
    (accept.includes("text/plain") && !accept.includes("text/html") && !accept.includes("*/*"));
  if (!wantsMarkdown) {
    return NextResponse.next();
  }

  const match = req.nextUrl.pathname.match(/^\/way\/([^/]+)\/?$/);
  if (!match) {
    return NextResponse.next();
  }
  const url = req.nextUrl.clone();
  url.pathname = `/way/${match[1]}/procedure.md`;
  return NextResponse.rewrite(url);
}

export const config = {
  matcher: ["/way/:id"],
};
