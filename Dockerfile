# The Hugging Face Space (spec §9.1): the FastAPI server, Audiveris with its own Java runtime and
# OCR languages, and the built frontend, in one image. Build context: the repository root, or the
# tree deploy/space-tree.sh assembles for the Space.

# --- Frontend: static assets ----------------------------------------------------------------
FROM node:24-bookworm-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- Audiveris and its OCR languages, fetched and checked --------------------------------------
FROM ubuntu:24.04 AS audiveris
ARG AUDIVERIS_VERSION=5.11.0
ARG AUDIVERIS_SHA256=f20113aaa33b3149ec8d6a09b2a7963360e65fafd92d69389987a85bbc3ec7a3
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /fetch
# The .deb bundles its own Java runtime; it is unpacked, not installed (no desktop integration).
RUN curl -sSLf -o audiveris.deb "https://github.com/Audiveris/audiveris/releases/download/${AUDIVERIS_VERSION}/Audiveris-${AUDIVERIS_VERSION}-ubuntu24.04-x86_64.deb" \
    && echo "${AUDIVERIS_SHA256}  audiveris.deb" | sha256sum -c - \
    && dpkg-deb -x audiveris.deb /unpacked && rm audiveris.deb
# Without OCR languages Audiveris reads no staff labels and no lyrics.
RUN mkdir /tessdata && cd /tessdata \
    && for lang in eng lat deu; do \
         curl -sSLf -o "$lang.traineddata" "https://github.com/tesseract-ocr/tessdata/raw/4.1.0/$lang.traineddata"; \
       done \
    && printf '%s\n' \
         "daa0c97d651c19fba3b25e81317cd697e9908c8208090c94c3905381c23fc047  eng.traineddata" \
         "790fc854bc28655aa70a776e3e014548bd42e8811847b84a61c9e53ef0b0ea2c  lat.traineddata" \
         "896b3b4956503ab9daa10285db330881b2d74b70d889b79262cc534b9ec699a4  deu.traineddata" \
       | sha256sum -c -

# --- The server ------------------------------------------------------------------------------
FROM ubuntu:24.04
# Python 3.12 is Ubuntu 24.04's own. The X11 and ALSA libraries are what Audiveris's Java runtime
# links against even when headless; fontconfig and one font keep Java's font setup from failing.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.12 ca-certificates fontconfig fonts-dejavu-core \
        libasound2t64 libbsd0 libgcc-s1 libmd0 libstdc++6 libx11-6 libxau6 libxcb1 libxdmcp6 \
        libxext6 libxi6 libxrender1 libxtst6 zlib1g \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
COPY --from=audiveris /unpacked/opt/audiveris /opt/audiveris

# Spaces run the container as uid 1000, which the Ubuntu image gives to "ubuntu". userdel may
# complain about a missing mail spool; useradd fails if uid 1000 is still taken.
RUN (userdel -r ubuntu || true) && useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/app/.venv/bin:$PATH \
    UV_PYTHON=/usr/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /home/user/app
COPY --chown=user --from=audiveris /tessdata /home/user/.config/AudiverisLtd/audiveris/tessdata

COPY --chown=user pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY --chown=user src/ src/
RUN uv sync --frozen --no-dev --no-editable
COPY --chown=user --from=frontend /src/dist static/

ENV HOST=0.0.0.0 \
    PORT=7860 \
    SHASHEETREADER_STATIC=/home/user/app/static \
    AUDIVERIS_BIN=/opt/audiveris/bin/Audiveris \
    FORWARDED_HOPS=1

# Smoke test: read a two-page score end to end (Das Lied by L. Spohr, Mutopia Project, CC BY 3.0).
# It proves Java, the OCR natives and the pipeline work in this image, and unpacks Tesseract's
# native libraries now rather than on the first user's upload.
COPY --chown=user eval/corpus/mutopia/1828/score.pdf smoke/score.pdf
RUN shasheetreader smoke/score.pdf --out /tmp/smoke && ls /tmp/smoke/midi/*.mid && rm -rf /tmp/smoke

EXPOSE 7860
CMD ["shasheetreader-web"]
