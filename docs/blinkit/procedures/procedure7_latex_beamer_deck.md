# Academic & Technical LaTeX Beamer Presentation (Rendered Live in Canvas)

Turns a talk topic, audience, and optional source paper or notes into a publication-grade 16:9 LaTeX Beamer (`Metropolis`) slide deck (`presentation.tex`) that opens and renders live as interactive slide cards with typeset KaTeX mathematics and collapsible speaker notes directly inside Kell's Canvas.

Specializes: Presentation Authoring
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Presentation topic and audience, Key claims or source paper (optional), Target duration in minutes (optional)

## Steps

1. [Provide talk topic and source material][human][human:self]
   - assignee: buyer
   - do: Enter your talk title/topic and target audience (e.g., research seminar, conference talk, technical design review). Optionally attach a paper/notes and specify target talk length in minutes.
   - needs: Presentation topic and audience, Key claims or source paper (file:.md,.txt,.pdf,.tex, optional), Target duration in minutes (optional)
   - outputs: talk_brief

2. [Structure slide-by-slide Beamer outline][model][auto]
   - prompt: Design a crisp 10–12 slide academic/technical outline from the talk brief and any attached source material. Enforce one idea per slide: assertion-style frame titles, 3–4 short bullets with bold lead-ins, exact equations/notation where relevant, any comparison table, and 2 appendix/backup slides for Q&A. Return clean Markdown.
   - group: planning
   - outputs: outline_md
   - check: $.outline_md != ''

3. [Approve outline and confirm presenter details][human][human:self]
   - assignee: buyer
   - do: Review the outline above. Enter the exact author/institution line for the title slide and optionally note any equations, slides, or emphasis to adjust before generating the LaTeX deck.
   - needs: Presenter name and affiliation, Outline adjustments (optional)
   - outputs: presenter_approval

4. [Generate LaTeX Beamer Metropolis deck][model][auto]
   - prompt: Using the approved outline and presenter details, write a complete, compilable 16:9 LaTeX Beamer presentation (`presentation.tex`) that renders cleanly both in LuaLaTeX/Overleaf and live inside Kell's Canvas. Hard requirements: (1) Start immediately with `\documentclass[aspectratio=169, xcolor=dvipsnames]{beamer}` and `\usetheme[progressbar=frametitle, block=fill]{metropolis}`. (2) Load `booktabs`, `amsmath`, `amssymb`, and `appendixnumberbeamer`. (3) Include `\title{...}`, `\subtitle{...}`, `\author{...}`, `\institute{...}`, `\date{\today}`, a `\begin{frame}\maketitle\end{frame}` title slide, and `\section{...}` dividers. (4) Use clean `\begin{frame}{Assertion Title} ... \end{frame}` blocks — one idea per frame, `\textbf{Lead-in:}` bullets, `booktabs` tables (`\toprule`, `\midrule`, `\bottomrule`, never vertical rules), isolated centered display math (`\begin{equation*} ... \end{equation*}` using standard KaTeX-compatible LaTeX math), Metropolis `\begin{block}{Key Takeaway}` for callouts, and a concise `\note{...}` presenter cue inside each frame. (5) Place 2 Q&A backup frames after `\appendix`. Return ONLY the raw LaTeX document from `\documentclass` to `\end{document}` with no surrounding prose.
   - group: latex_deck
   - outputs: presentation_tex
   - produces: presentation.tex
   - check: $.presentation_tex != ''
