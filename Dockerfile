# syntax=docker/dockerfile:1

# ---- Stage 1: build the React web UI -------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- Stage 2: Python backend + built UI ----------------------------------------------
# Ubuntu's own Python is used because pyautogui exits at import time on Linux unless
# tkinter is present, and the official slim Python images do not include tkinter.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    KIRA_DOCKER=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PATH="/opt/venv/bin:$PATH"

# python3-tk + xvfb: pyautogui needs tkinter and a (virtual) screen just to be imported.
# espeak-ng: pyttsx3 needs a speech engine to start. libportaudio2: sounddevice needs it.
# libatomic1: Playwright's bundled Node cannot start without it on a minimal Ubuntu image
# (the build otherwise fails with exit code 127 at 'playwright install').
# tini: a tiny init program. xvfb-run hangs forever (Python never starts) when it is the
# container's first process (PID 1), so tini runs first and xvfb-run runs under it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-tk libatomic1 tini xvfb xauth espeak-ng libespeak1 libportaudio2 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv

WORKDIR /app
COPY requirements-docker.txt ./
RUN pip install -r requirements-docker.txt \
    && playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

COPY *.py ./
COPY --from=web /web/dist ./web/dist

# Run as a normal user, not root.
RUN useradd --create-home --uid 10001 kira && chown -R kira:kira /app
USER kira

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["xvfb-run", "-a", "python", "assistant_fast.py", "--ui", "--host", "0.0.0.0", "--port", "8000"]
