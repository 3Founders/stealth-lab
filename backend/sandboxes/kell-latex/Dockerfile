# Kell LaTeX + Python + Node sandbox template for Agent37 (`kell-latex`).
# Built remotely via: npx agent37 templates build backend/sandboxes/kell-latex --name kell-latex
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        nodejs \
        texlive-latex-base \
        texlive-latex-extra \
        texlive-fonts-recommended \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /workspace /out
WORKDIR /workspace
