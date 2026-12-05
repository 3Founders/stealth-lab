import { redirect } from "next/navigation";

/** The Ways catalogue is the homepage now (2026-12-05); an old /home link lands there. */
export default function Home() {
  redirect("/");
}
