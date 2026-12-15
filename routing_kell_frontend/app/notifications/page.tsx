import type { Metadata } from "next";
import NotificationsView from "@/components/notifications/NotificationsView";

export const metadata: Metadata = {
  title: "Notifications",
  description: "Likes, reposts, and comments on your procedures on keळ.",
};

export default function NotificationsPage() {
  return <NotificationsView />;
}
