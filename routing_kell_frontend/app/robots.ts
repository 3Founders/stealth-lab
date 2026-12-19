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
    },
  };
}
