# Kell headless coding-agent harness template for Agent37 (`kell-harness`).
# Built remotely via: npx agent37 templates build backend/sandboxes/kell-harness --name kell-harness
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        jq \
        nodejs \
        npm \
        ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @mariozechner/pi-coding-agent \
    && npm cache clean --force

RUN mkdir -p /workspace /out
WORKDIR /workspace
