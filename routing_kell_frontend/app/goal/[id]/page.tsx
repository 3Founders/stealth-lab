import GoalPage from "@/components/goal/GoalPage";

export const metadata = {
  title: "Goal — keळ",
  description: "Explore procedures, verified outcomes, and community discussions for this Goal.",
};

export default async function GoalRoute({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <GoalPage id={id} />;
}
