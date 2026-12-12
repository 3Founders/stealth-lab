// @vitest-environment jsdom
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import ExampleOutputCanvas, { resolveExampleContent } from "@/components/way/ExampleOutputCanvas";
import { clearLatexCompileCache } from "@/lib/latex-compile";

const SAMPLE_PDF_B64 = btoa("%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n");

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
const wait = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

describe("ExampleOutputCanvas LaTeX compilation", () => {
  beforeEach(() => {
    clearLatexCompileCache();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:sample-latex-pdf"),
      revokeObjectURL: vi.fn(),
    });
  });

  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    host = null;
    root = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("detects raw and fenced LaTeX documents even when stored as markdown", () => {
    const fenced = "Here is the paper:\n\n```latex\n\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n```\n";
    const r1 = resolveExampleContent("markdown", fenced);
    expect(r1.kind).toBe("latex");
    expect(r1.source).toContain("\\documentclass{article}");

    const r2 = resolveExampleContent("markdown", "# Normal Report\nJust prose.");
    expect(r2.kind).toBe("markdown");
  });

  it("compiles LaTeX example run outcome on /way/[id] to PDF via /v1/latex/compile", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        engine: "tectonic",
        digest: "sample123",
        pdf_base64: SAMPLE_PDF_B64,
        cached: false,
        packages_downloaded: ["booktabs.sty"],
        warnings: [],
        error: null,
        log_tail: "OK",
        duration_ms: 1100,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    act(() => {
      root!.render(
        <ExampleOutputCanvas
          title="NeurIPS Paper"
          example={{
            run_id: "run-1",
            inputs: { repo: "https://github.com/example/proj" },
            output_kind: "markdown",
            preview: "LaTeX paper",
            content: "```latex\n\\documentclass{article}\n\\usepackage{booktabs}\n\\begin{document}\nHello NeurIPS\n\\end{document}\n```",
          }}
        />,
      );
    });

    await wait(500);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(host.textContent).toContain("latex");
    expect(host.textContent).toContain("tectonic");
    expect(host.textContent).toContain("fetched booktabs.sty");
    expect(host.textContent).toContain("Download PDF");
  });
});
