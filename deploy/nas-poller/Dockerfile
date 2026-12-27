# The poller: stdlib Python, git, uv, and the Docker CLI. Host networking and
# the Docker socket are set by docker-compose.yml — the socket is
# root-equivalent, so this container is the trusted local build runner.
FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.0 /uv /usr/local/bin/
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins

WORKDIR /poller
COPY poller.py .

CMD ["python", "poller.py"]
