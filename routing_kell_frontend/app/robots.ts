import type { MetadataRoute } from "next";

export default function robots(): MetadataRoute.Robots {
  const isNonProd =
    process.env.NEXT_PUBLIC_KEL_ENV === "staging" ||
    process.env.VERCEL_ENV === "preview";

  if (isNonProd) {
    return {
      rules: {
        userAgent: "*",
        disallow: "/",
      },
    };
  }

  return {
    rules: {
      userAgent: "*",
      allow: "/",
      // Index public offering pages (/way/<id>, /goal/<id> — title + what it offers),
      // while blocking raw procedure source and private/app surfaces from crawlers.
      disallow: [
        "/way/*/procedure.md",
        "/proc/",
        "/api/",
        "/account/",
        "/studio",
        "/chat",
        "/oauth/",
        "/moderation",
        "/org/",
        "/labs/",
        "/review",
      ],
    },
    sitemap: "https://www.kell.org.in/sitemap.xml",
  };
}
