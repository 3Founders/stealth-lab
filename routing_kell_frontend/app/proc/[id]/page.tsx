import WayPage from "@/components/way/WayPage";

/**
 * Service/procedure detail route at /proc/[id] (canonical alias alongside /way/[id]).
 */
export const metadata = {
  title: "Service",
  robots: { index: false, follow: false },
};

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <WayPage id={id} />;
}
