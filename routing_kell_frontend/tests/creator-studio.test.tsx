// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
// @ts-ignore this app does not install @types/react-dom; the test only needs createRoot at runtime
import { createRoot } from "react-dom/client";

const mockList = vi.fn();
const mockGetSession = vi.fn();
const mockGetAccessToken = vi.fn();
const mockOnSessionChange = vi.fn((_cb?: unknown) => () => {});

vi.mock("@/lib/session", () => ({
  getSession: () => mockGetSession(),
  getAccessToken: () => mockGetAccessToken(),
  onSessionChange: (cb: unknown) => mockOnSessionChange(cb),
}));

vi.mock("@/lib/submissions-api", () => ({
  submissionsApi: () => ({
    list: () => mockList(),
    get: vi.fn(),
    create: vi.fn(),
    preview: vi.fn(),
    refine: vi.fn(),
    rewrite: vi.fn(),
    fixSteps: vi.fn(),
    withdraw: vi.fn(),
    suggest: vi.fn(),
    run: vi.fn(),
  }),
}));

vi.mock("@/components/submit/SubmitWay", () => ({
  default: ({ initial }: { initial?: string }) => <div data-testid="submit-way">SubmitWay:{initial ?? "new"}</div>,
}));

vi.mock("@/components/submit/ThumbnailSuggestion", () => ({
  default: () => <div data-testid="thumb-suggest" />,
}));

vi.mock("@/components/trial/GithubImportDialog", () => ({
  default: () => <div data-testid="github-import" />,
}));

import CreatorStudio from "@/components/studio/CreatorStudio";

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

beforeEach(() => {
  (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  mockList.mockReset();
  mockGetSession.mockReset();
  mockGetAccessToken.mockReset();
  mockOnSessionChange.mockClear();
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  host.remove();
});

describe("CreatorStudio", () => {
  it("prompts signed-out visitors to sign in with /studio redirect", async () => {
    mockGetSession.mockResolvedValue(null);
    await act(async () => { root.render(<CreatorStudio />); });
    expect(host.textContent).toContain("Sign in to open Creator Studio");
    const link = host.querySelector('a[href="/sign-in?redirect=/studio"]');
    expect(link).not.toBeNull();
  });

  it("renders spring motion variables, sliding rail tabs, and switches between Author, My Ways, and Supply", async () => {
    mockGetSession.mockResolvedValue({ user: { id: "u1", email: "c@example.com" } });
    mockGetAccessToken.mockResolvedValue("tok-1");
    mockList.mockResolvedValue([
      {
        id: "sub-1",
        goal_name: "Series A Readiness for Biotech",
        mode: "headless",
        status: "approved",
        created_at: "2026-12-10T00:00:00Z",
        steps: 4,
        rejected: 0,
        pricing: { state: "priced", price_paise: 14900, measured_runs: 3 },
      },
    ]);

    await act(async () => { root.render(<CreatorStudio />); });

    const section = host.querySelector(".st-page") as HTMLElement | null;
    expect(section).not.toBeNull();
    expect(section!.style.getPropertyValue("--dg-smooth")).toBeTruthy();

    const nav = host.querySelector("nav.st-nav");
    expect(nav?.classList.contains("dg-slide")).toBe(true);
    expect(host.querySelector('[data-testid="submit-way"]')?.textContent).toBe("SubmitWay:new");

    const navTabs = [...host.querySelectorAll<HTMLButtonElement>('nav.st-nav button[role="tab"]')];
    expect(navTabs.length).toBe(3);

    // Switch authoring mode to goal.md / procedure.md
    const modeTabs = [...host.querySelectorAll<HTMLButtonElement>('[aria-label="Authoring format"] button[role="tab"]')];
    await act(async () => { modeTabs[1].click(); });
    expect(host.querySelector('textarea[aria-label="procedure.md editor"]')).not.toBeNull();

    await act(async () => { navTabs[1].click(); });
    expect(host.textContent).toContain("Series A Readiness for Biotech");
    expect(host.textContent).toContain("₹149");

    await act(async () => { navTabs[2].click(); });
    expect(host.textContent).toContain("Models & BYO Keys");
    expect(host.textContent).toContain("Registered Tools & MCP");
    expect(host.textContent).toContain("Earnings & Settlements");
    expect(host.textContent).not.toContain("Expert Review");
    expect(host.textContent).not.toContain("Razorpay");
  });
});
