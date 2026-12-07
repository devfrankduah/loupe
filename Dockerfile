# loupe's container images, built from this checkout. docs/docker.md says how to run them.
#
#   docker build --target slim --tag loupe:slim .    markup scans only
#   docker build --tag loupe .                        markup and rendered scans, with Chromium
#
# Debian 12, since on Debian 13 the libgbm1 Chromium needs brings Mesa's drivers and LLVM with it, about 195 MB that
# a headless browser never uses. Debian LTS gives Debian 12 security fixes until June 2028. Dependabot updates the
# digest.
FROM python:3.15-slim-bookworm@sha256:498829c717b1e59fc42f0e7865eafe4e04ca0f70a3769d4ae70ba218df54507c AS base

LABEL org.opencontainers.image.source="https://github.com/devfrankduah/loupe" \
      org.opencontainers.image.description="Find text on web pages that human readers can't see but AI agents can." \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

# tini runs as process 1, so the Chromium processes each rendered page leaves behind are reaped instead of piling up
# as zombies, and docker stop's SIGTERM reaches loupe.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin loupe

# As the GitHub Action does: loupe's dependencies, and the setuptools that builds it, come only from the lock, pinned
# and checked by hash, and loupe itself from this checkout, so the image is the commit it's built from.
RUN --mount=type=bind,source=.,target=/src,rw \
    pip install --require-hashes --only-binary :all: -r /src/.github/action-requirements.txt \
    && pip install --no-deps --no-build-isolation /src

WORKDIR /home/loupe
ENTRYPOINT ["/usr/bin/tini", "--", "loupe"]

FROM base AS slim
USER 10001:10001

FROM base AS full
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
# The libraries Playwright lists for Chromium on Debian 12. playwright install --with-deps would add an X server and
# fonts for headed browsers, about 270 MB more, and fontconfig already brings the DejaVu fonts. libatomic1 is for the
# Node.js Playwright runs on arm64.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 libcairo2 libcups2 libdbus-1-3 libdrm2 libgbm1 \
        libglib2.0-0 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 \
        libxfixes3 libxkbcommon0 libxrandr2 libatomic1 \
    && rm -rf /var/lib/apt/lists/*
# The render lock adds Playwright to what the base installed. loupe launches Chromium headless, which Playwright does
# with Chromium's headless shell, so that's the only browser installed.
RUN --mount=type=bind,source=.github,target=/locks \
    pip install --require-hashes --only-binary :all: -r /locks/action-render-requirements.txt \
    && python -m playwright install --only-shell chromium
# Chromium's sandbox starts only with the seccomp profile in docker/seccomp.json, as docs/docker.md says.
USER 10001:10001
