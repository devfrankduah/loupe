# loupe's container images, built from this checkout. docs/docker.md says how to run them.
#
#   docker build --target slim --tag loupe:slim .    markup scans only
#   docker build --tag loupe .                        markup and rendered scans, with Chromium
#
# Debian 12, since on Debian 13 the libgbm1 Chromium needs brings Mesa's drivers and LLVM with it, about 195 MB that
# a headless browser never uses. Debian LTS gives Debian 12 security fixes until June 2028. Dependabot updates the
# digest.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS base

LABEL org.opencontainers.image.source="https://github.com/devfrankduah/loupe" \
      org.opencontainers.image.description="Find text on web pages that human readers can't see but AI agents can." \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

# tini runs as process 1, so the Chromium processes each rendered page leaves behind are reaped instead of piling up
# as zombies, and docker stop's SIGTERM reaches loupe. The base image takes Debian's security fixes only when it's
# rebuilt, so the build upgrades what it already holds.
RUN apt-get update \
    && apt-get upgrade --yes \
    && apt-get install --yes --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin loupe

# As the GitHub Action does: loupe's dependencies, and the setuptools that builds it, come only from the lock, pinned
# and checked by hash, and loupe itself from this checkout, so the image is the commit it's built from. loupe is built
# into a wheel and the wheel installed, since OpenSSF Scorecard counts an install from a local wheel as pinned and
# one from a source directory as not.
RUN --mount=type=bind,source=.,target=/src,rw \
    pip install --require-hashes --only-binary :all: -r /src/.github/action-requirements.txt \
    && pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/loupe-wheel /src \
    && pip install --no-deps /tmp/loupe-wheel/*.whl \
    && rm -rf /tmp/loupe-wheel

WORKDIR /home/loupe
ENTRYPOINT ["/usr/bin/tini", "--", "loupe"]

FROM base AS slim
# loupe runs without pip, and pip carries its own old copies of urllib3, msgpack and setuptools, which image scanners
# flag. Taken out once nothing more is installed.
RUN python -m pip uninstall --yes pip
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
    && python -m playwright install --only-shell chromium \
    && python -m pip uninstall --yes pip
# Chromium's sandbox starts only with the seccomp profile in docker/seccomp.json, as docs/docker.md says.
USER 10001:10001
