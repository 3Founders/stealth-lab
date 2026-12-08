import TrialRoomView from "@/components/trial/TrialRoomView";

// The stylesheet is imported once, in `app/layout.tsx` (`./trial/trial.css`). Importing it here as
// `./trial.css` resolved to `app/trial/[id]/trial.css`, which does not exist — and a missing CSS
// import fails `next build`, not `tsc`, so the whole site stayed on the last good deployment.

/**
 * One Trial room at /trial/[id]. Client-rendered: the blackboard is per-account and changes under
 * the page, so there is nothing worth pre-rendering and nothing to index. The id is handed to the
 * component so the page stays a plain function of its route (Next 15 makes `params` a promise).
 */
export const metadata = {
  title: "A trial",
  robots: { index: false, follow: false },
};

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <TrialRoomView roomId={id} />;
}
