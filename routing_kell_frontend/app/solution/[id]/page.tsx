import SolutionPage from "@/components/solution/SolutionPage";

export const metadata = {
  title: "Solution — keळ",
  description: "Inspect a verified procedure, its real output, community discussion, and alternative solutions for this Goal.",
};

export default async function SolutionRoute({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <SolutionPage id={id} />;
}
