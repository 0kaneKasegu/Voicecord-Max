# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install the package from a scratch directory, then delete the sources.
WORKDIR /build
COPY pyproject.toml README.md ./
COPY voicecord_max ./voicecord_max
RUN pip install . && cd / && rm -rf /build
WORKDIR /

# Run as an unprivileged user. The app keeps what the commands changed in data/state.json, which
# from the working directory / is /data: the only place it writes. Mount a volume there to keep it
# when the container is recreated (compose.yaml does).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin keeper \
    && mkdir /data \
    && chown keeper:keeper /data

USER keeper

# No port is opened: the app only makes outgoing connections to Discord.
CMD ["python", "-m", "voicecord_max"]
