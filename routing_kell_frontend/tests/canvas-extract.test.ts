import { describe, expect, it } from "vitest"
import { canvasDocHeading, extractCanvasDoc } from "@/lib/chat/canvas-extract"

describe("extractCanvasDoc", () => {
  it("extracts HTML from an unclosed/truncated ```html fence", () => {
    const raw =
      "```html\n<!DOCTYPE html>\n<html lang=\"en\">\n<head><title>Deck</title></head>\n<body><section>Slide 1</section><script>var idx = 0; function render() { progress"
    const doc = extractCanvasDoc(raw, "Build Executive Deck", 3)
    expect(doc).not.toBeNull()
    expect(doc?.name).toBe("build_executive_deck.html")
    expect(doc?.media_type).toBe("text/html")
    expect(doc?.inlineText?.startsWith("<!DOCTYPE html>")).toBe(true)
    expect(canvasDocHeading(doc!)).toBe("HTML output")
  })

  it("unwraps HTML embedded inside a nested Way JSON envelope", () => {
    const envelope = JSON.stringify({
      step_2: null,
      step_3:
        "<!DOCTYPE html>\n<html lang=\"en\"><head><title>Brief</title></head><body><h1>Research Brief</h1></body></html>",
      research_question_or_topic: "underrated platforms",
    })
    const doc = extractCanvasDoc(envelope, "Run Research Sub-Way", 2)
    expect(doc).not.toBeNull()
    expect(doc?.name).toBe("run_research_sub_way.html")
    expect(doc?.media_type).toBe("text/html")
    expect(doc?.inlineText).toContain("<h1>Research Brief</h1>")
  })

  it("extracts raw HTML even with a leading prose line", () => {
    const raw = "Here is the final presentation:\n\n<!DOCTYPE html><html><body><div>Hello</div></body></html>"
    const doc = extractCanvasDoc(raw, "Slides", 4)
    expect(doc?.media_type).toBe("text/html")
    expect(doc?.inlineText?.startsWith("<!DOCTYPE html>")).toBe(true)
  })

  it("extracts LaTeX from an unclosed ```latex fence", () => {
    const raw = "```latex\n\\documentclass{beamer}\n\\begin{document}\n\\begin{frame}Hello"
    const doc = extractCanvasDoc(raw, "Beamer Deck", 5)
    expect(doc?.name).toBe("beamer_deck.tex")
    expect(doc?.media_type).toBe("application/x-tex")
    expect(canvasDocHeading(doc!)).toBe("LaTeX output")
  })

  it("extracts structured JSON outputs for the JSON Canvas viewer", () => {
    const raw = JSON.stringify({ cohorts: [{ month: "2026-01", nrr: 1.12 }], concentration: 0.24 })
    const doc = extractCanvasDoc(raw, "Cohort Analysis", 5)
    expect(doc?.name).toBe("cohort_analysis.json")
    expect(doc?.media_type).toBe("application/json")
    expect(canvasDocHeading(doc!)).toBe("JSON output")
  })

  it("extracts CSV tables for the CSV Canvas viewer", () => {
    const raw = "source,metric,value\nStripe,ARR,1200000\nHubSpot,Closed Won,1180000\nDeck,Claimed,1300000"
    const doc = extractCanvasDoc(raw, "Reconcile ARR", 4)
    expect(doc?.name).toBe("reconcile_arr.csv")
    expect(doc?.media_type).toBe("text/csv")
    expect(canvasDocHeading(doc!)).toBe("CSV table")
  })

  it("wraps Markdown deliverables only when includeMarkdown is true", () => {
    const md = "# Executive Summary\n\nThis report covers the verified ARR and retention analysis."
    expect(extractCanvasDoc(md, "Write Brief", 6)).toBeNull()
    const doc = extractCanvasDoc(md, "Write Brief", 6, { includeMarkdown: true })
    expect(doc?.name).toBe("write_brief.md")
    expect(doc?.media_type).toBe("text/markdown")
    expect(doc?.inlineText).toBe(md)
  })
})
