import type { MetadataRoute } from "next";
import { MCP_ORIGIN } from "@/lib/connector";

const SITE_URL = "https://www.kell.org.in";

export const revalidate = 3600;

type FeedWay = {
  id?: string;
  goal_id?: string | null;
  created_at?: string | null;
};

type FeedResponse = {
  ways?: FeedWay[];
  has_more?: boolean;
  next_offset?: number;
};

async function fetchPublicWaysAndGoals(): Promise<{
  ways: Array<{ id: string; lastModified?: Date }>;
  goals: Array<{ id: string; lastModified?: Date }>;
}> {
  const ways: Array<{ id: string; lastModified?: Date }> = [];
  const goalMap = new Map<string, Date | undefined>();

  const seenWays = new Set<string>();
  const pageSize = 50;
  const maxPages = 20;

  for (let page = 0; page < maxPages; page++) {
    const offset = page * pageSize;
    try {
      const res = await fetch(
        `${MCP_ORIGIN}/v1/goals/submissions/public?limit=${pageSize}&offset=${offset}`,
        {
          headers: { Accept: "application/json" },
          next: { revalidate: 3600 },
          signal: AbortSignal.timeout(8000),
        },
      );
      if (!res.ok) break;
      const data = (await res.json()) as FeedResponse;
      const items = Array.isArray(data.ways) ? data.ways : [];
      if (items.length === 0) break;

      for (const w of items) {
        const id = (w.id || "").trim();
        const ts = w.created_at ? new Date(w.created_at) : undefined;
        const validTs = ts && !Number.isNaN(ts.getTime()) ? ts : undefined;

        if (id && !seenWays.has(id)) {
          seenWays.add(id);
          ways.push({ id, lastModified: validTs });
        }

        const gid = (w.goal_id || "").trim();
        if (gid) {
          const prev = goalMap.get(gid);
          if (!prev || (validTs && validTs > prev)) {
            goalMap.set(gid, validTs);
          }
        }
      }

      if (!data.has_more) break;
    } catch {
      break;
    }
  }

  const goals = Array.from(goalMap.entries()).map(([id, lastModified]) => ({
    id,
    lastModified,
  }));

  return { ways, goals };
}

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const isNonProd =
    process.env.NEXT_PUBLIC_KEL_ENV === "staging" ||
    process.env.VERCEL_ENV === "preview";

  // Never publish staging/preview URLs in a sitemap.
  if (isNonProd) return [];

  const now = new Date();
  const staticEntries: MetadataRoute.Sitemap = [
    { url: `${SITE_URL}/`, lastModified: now, changeFrequency: "hourly", priority: 1.0 },
    { url: `${SITE_URL}/goals`, lastModified: now, changeFrequency: "daily", priority: 0.9 },
    { url: `${SITE_URL}/docs`, lastModified: now, changeFrequency: "weekly", priority: 0.8 },
    { url: `${SITE_URL}/pricing`, lastModified: now, changeFrequency: "weekly", priority: 0.7 },
    { url: `${SITE_URL}/about`, lastModified: now, changeFrequency: "monthly", priority: 0.6 },
    { url: `${SITE_URL}/contact`, lastModified: now, changeFrequency: "monthly", priority: 0.5 },
  ];

  const { ways, goals } = await fetchPublicWaysAndGoals();

  // Only index public offering pages (/way/<id> and /goal/<id> — title, summary, sample),
  // NEVER raw procedure source (/way/<id>/procedure.md).
  const goalEntries: MetadataRoute.Sitemap = goals.map((g) => ({
    url: `${SITE_URL}/goal/${encodeURIComponent(g.id)}`,
    lastModified: g.lastModified ?? now,
    changeFrequency: "daily",
    priority: 0.85,
  }));

  const wayEntries: MetadataRoute.Sitemap = ways.map((w) => ({
    url: `${SITE_URL}/way/${encodeURIComponent(w.id)}`,
    lastModified: w.lastModified ?? now,
    changeFrequency: "weekly",
    priority: 0.8,
  }));

  return [...staticEntries, ...goalEntries, ...wayEntries];
}
