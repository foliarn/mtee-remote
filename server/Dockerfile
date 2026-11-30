# MTEE Remote server image (plan 124.8).
#
# Builds the self-hosted MTEE Remote server: Python 3.12, ffmpeg, and the `mtee` package
# from GitHub at the commit MTEE_REF, running as a non-root user. The build context is this
# folder (server/), so run this from the repository root:
#
#   docker build -f server/Dockerfile -t mtee-remote:local server
#
# (server/compose.yaml runs the same build.) The image is built locally and is never published.

FROM python:3.12-slim

# The container user's ids. Set them to the owner of the music files (`id -u`, `id -g`).
ARG UID=1000
ARG GID=1000

# The commit of foliarn/mtee the server is built with. It is pinned on purpose: change it only
# with a deliberate update, and pass another commit with `--build-arg MTEE_REF=<commit>`.
ARG MTEE_REF=74b046f84aaa9b5432bccd6ebc7b68d34968e135

# git is needed to fetch `mtee` from GitHub; it is removed again once `mtee` is installed.
# The apt lists are removed in the same layer so they do not stay in the image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg git \
    && rm -rf /var/lib/apt/lists/*

# uv is pinned to the version used on the development machine.
COPY --from=ghcr.io/astral-sh/uv:0.12.12 /uv /bin/uv

WORKDIR /app/server
COPY . ./

# The locked dependencies, without `mtee`: its path source (`../../MTEE`) exists only on the
# development machine. The project itself is installed non-editable, as before.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN uv sync --frozen --no-dev --no-editable --no-install-package mtee

# `mtee` from GitHub at the pinned commit, without its dependencies: those came from the lock
# above (the lock leaves PySide6 out, see the override in pyproject.toml).
RUN uv pip install --python /opt/venv/bin/python --no-deps "mtee @ git+https://github.com/foliarn/mtee@${MTEE_REF}" \
    && apt-get purge -y --auto-remove git \
    && rm -rf /root/.cache

# The server must never import Qt: fail the build if PySide6 came in.
RUN /opt/venv/bin/python -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('PySide6') is not None)"

RUN groupadd -g $GID mtee \
    && useradd -u $UID -g $GID -M -d /nonexistent -s /usr/sbin/nologin mtee \
    && mkdir -p /data /music \
    && chown mtee:mtee /data /music

USER mtee

ENV PATH=/opt/venv/bin:$PATH MTEE_REMOTE_DATA=/data MTEE_REMOTE_MUSIC=/music PYTHONUNBUFFERED=1

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"

CMD ["mtee-remote", "serve", "--host", "0.0.0.0", "--port", "8080"]
