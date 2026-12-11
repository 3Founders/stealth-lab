# Dual-Format Presentation Studio (HTML Slide Deck + LaTeX Beamer)

Turns a topic, audience, and optional source notes into two synchronized, presentation-ready slide decks: a zero-dependency interactive HTML presentation (inspired by `frontend-slides`) that renders live in Kell's Canvas and exports cleanly to PDF, plus a publication-grade LaTeX Beamer `.tex` deck using the modern `Metropolis` theme — paired with a timed speaker script.

Specializes: Presentation Authoring
Visibility: public
Pricing: free
Data-Class: standard
Needs: Presentation topic and audience, Source notes or paper (optional), Visual style preference

## Steps

1. [Provide talk brief and source notes][human][human:self]
   - assignee: buyer
   - do: Enter your presentation topic, target audience (e.g., investors, engineering team, research seminar), and preferred visual tone (e.g., Editorial Light, Technical Dark, Academic Minimal). Optionally attach a paper, outline, or raw notes.
   - needs: Presentation topic and audience, Visual style preference, Source notes or paper (file:.md,.txt,.pdf, optional)
   - outputs: talk_brief

2. [Plan narrative arc and slide storyboard][model][auto]
   - prompt: Design a tight 10–12 slide storyboard from the talk brief and any attached source notes. Enforce strict "one idea per slide" discipline. For every slide specify: (1) slide number and assertion-style headline (a takeaway, not a generic label), (2) 3–4 crisp bullets with bold lead-ins (max 12 words per bullet), (3) any key equation, metric, or comparison table, (4) recommended visual layout (split two-column, big-number stat card, clean comparison table, centered equation, or section divider), and (5) a 1–2 sentence speaker transition cue. Include 2 backup/appendix slides at the end for Q&A.
   - group: planning
   - outputs: storyboard_md
   - produces: storyboard.md
   - check: $.storyboard_md != ''

3. [Review slide outline and lock presenter details][human][human:self]
   - assignee: buyer
   - do: Review the 10–12 slide storyboard above. Confirm the exact presentation title and presenter/organization line, and optionally list any slides to add, cut, or sharpen before both decks are generated.
   - needs: Confirmed deck title and presenter name, Outline edits or emphasis (optional)
   - outputs: outline_approval

4. [Build standalone interactive HTML slide deck][model][auto]
   - prompt: Using the approved storyboard and visual style preference, generate a complete, self-contained single-file HTML presentation (`presentation.html`) following standalone `frontend-slides` best practices. Hard requirements: (1) Zero external dependencies — all CSS and vanilla JS inline, no CDN links, so it renders reliably offline and inside a sandboxed iframe. (2) Anti-AI-slop editorial design system using `:root` CSS custom properties tailored to the requested style (high-contrast typography, generous whitespace, crisp tonal surfaces — never generic purple-blue gradients). (3) Fixed 16:9 viewport-fitted slides (`100vh`/`100dvh`, `overflow: hidden`, responsive `clamp()` font sizes, clean CSS Grid two-column/metric/table layouts so nothing overflows or scrolls inside a slide). (4) Full navigation: Left/Right/Space/Home/End keyboard shortcuts, clickable Prev/Next pill buttons, live slide counter (`3 / 12`), and a subtle top progress bar. (5) `@media print` rules that lay out 1 slide per landscape page for clean PDF export, plus `@media (prefers-reduced-motion: reduce)` support. Return ONLY the complete, valid `<!DOCTYPE html>...</html>` document with no surrounding prose.
   - group: html_deck
   - outputs: presentation_html
   - produces: presentation.html
   - check: $.presentation_html != ''

5. [Build LaTeX Beamer Metropolis deck][model][auto]
   - prompt: Using the same approved storyboard, generate a complete, compilable LaTeX Beamer deck (`presentation.tex`) following modern `Metropolis` Beamer best practices. Hard requirements: (1) `\documentclass[aspectratio=169, xcolor=dvipsnames]{beamer}` with `\usetheme[progressbar=frametitle, block=fill]{metropolis}`. (2) Load `booktabs`, `amsmath`, `amssymb`, and `appendixnumberbeamer` (place the 2 Q&A backup slides after `\appendix` so total slide counts exclude backups). (3) Clean title frame (`\maketitle`), concise outline frame (`\tableofcontents[hideallsubsections]`), and clear `\section{...}` dividers. (4) Strict visual discipline: one idea per frame, bold lead-ins on bullets, `\toprule/\midrule/\bottomrule` on all tables (never vertical rules), isolated centered display math (`equation*`) for key formulas, and Metropolis `block`/`alertblock` only for key takeaways. (5) Include a concise `\note{...}` block per frame with presenter cues. Return ONLY the complete, valid LaTeX source starting with `\documentclass` and ending with `\end{document}`.
   - group: latex_deck
   - outputs: presentation_tex
   - produces: presentation.tex
   - check: $.presentation_tex != ''

6. [Audit both decks and write timed speaker script][model][auto]
   - prompt: Cross-check `presentation_html` and `presentation_tex` against the approved storyboard to verify: (1) matching slide count and identical numbers/claims/equations across both formats, (2) no overcrowded slides or broken tags/environments, and (3) clean pacing. Then produce a slide-by-slide timed speaker script in Markdown (`speaker_notes.md`) with target seconds per slide, verbatim opening/closing lines, key transition phrases, and anticipated Q&A answers referencing the appendix slides.
   - outputs: speaker_notes_md
   - produces: speaker_notes.md
   - check: $.speaker_notes_md != ''
