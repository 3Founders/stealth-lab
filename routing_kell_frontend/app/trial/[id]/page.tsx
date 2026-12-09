import { permanentRedirect } from "next/navigation";

/**
 * `/trial/[id]` is retired: it now redirects permanently to the Way Room (S02 §3.5).
 *
 * There is one execution screen — `RoomView` + `WayRunPanel` at `/chat?room=<id>` — and `TrialRoomView`, the parallel
 * trial screen this page used to mount, is deleted. `permanentRedirect` is a 308 (not `redirect`'s 307): the old path
 * is never coming back, and a 308 tells browsers and crawlers to stop asking for it and remember the new one.
 *
 * Links from the GitHub importer and the "new trial" page still land here; they are forwarded rather than 404'd so a
 * saved link, an open tab or a bookmark keeps working.
 */
export const metadata = {
  title: "A room",
  robots: { index: false, follow: false },
};

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  permanentRedirect(`/chat?room=${encodeURIComponent(id)}`);
}
