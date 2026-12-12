# Kell LaTeX + Tectonic + Python + Node sandbox template for Agent37 (`kell-latex`).
# Built remotely via: npx agent37 templates build backend/sandboxes/kell-latex --name kell-latex
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        nodejs \
        latexmk \
        biber \
        xzdec \
        texlive-latex-base \
        texlive-latex-extra \
        texlive-fonts-recommended \
        texlive-pictures \
        texlive-science \
        texlive-bibtex-extra \
        texlive-xetex \
        libfontconfig1 \
        libgraphite2-3 \
        libharfbuzz0b \
        libicu72 \
    && rm -rf /var/lib/apt/lists/*

# Install Tectonic (modern XeTeX engine with on-demand CTAN bundle auto-downloads).
RUN curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh \
    && mv /tectonic /usr/local/bin/tectonic \
    && chmod +x /usr/local/bin/tectonic \
    && tectonic --version

# Warm Tectonic's base format/package cache so standard articles compile in ~1-2s.
RUN mkdir -p /tmp/warm /workspace /out \
    && printf '\\documentclass{article}\n\\usepackage{amsmath,amssymb,booktabs,geometry,hyperref,xcolor}\n\\begin{document}\n$E=mc^2$\n\\end{document}\n' > /tmp/warm/warm.tex \
    && tectonic --outdir /tmp/warm /tmp/warm/warm.tex \
    && rm -rf /tmp/warm

WORKDIR /workspace
