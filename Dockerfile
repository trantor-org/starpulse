# The StarPulse image: the server with its built page, the NATS server, git, an SSH client and herdr's `hc`, so a
# start downloads nothing. `ci/run.sh image TAG` builds it: the build context holds the tree's wheel, pyproject.toml and uv.lock.
FROM ghcr.io/astral-sh/uv:0.14.0-python3.15-trixie@sha256:2761e96ae62e65faf6ffb72e70557c0e43fbe2a3d05112adc3665739ad7b40fa AS build
# The `hc` release, checked against the digest its manifest names.
ADD --checksum=sha256:c2779a183d8dae5183e08a3492b7fcb24e95d5da26386428365a884a9c02066d \
    https://releases.herdr.dev/core/0.1.23/herdr-core-linux-x86_64.tar.gz /tmp/hc.tar.gz
RUN mkdir /opt/hc && tar -xzf /tmp/hc.tar.gz -C /opt/hc
ENV UV_PROJECT_ENVIRONMENT=/opt/starpulse UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /src
# The locked dependencies first, then the package alone, so nothing resolves a version the lock does not hold.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY *.whl ./
RUN uv pip install --python /opt/starpulse/bin/python --no-deps ./*.whl

FROM python:3.15-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/hc/herdr-core /usr/local/bin/herdr-core
COPY --from=build /opt/hc/LICENSE /opt/hc/THIRD-PARTY-NOTICES /usr/share/doc/herdr-core/
RUN ln -s herdr-core /usr/local/bin/hc
COPY --from=build /opt/starpulse /opt/starpulse
ENV PATH=/opt/starpulse/bin:$PATH XDG_CACHE_HOME=/var/cache
# The NATS server, at the version and digest `serve` pins, into the cache a start reads it from.
RUN python -c "from starpulse.runtime.nats_server.server import ensure_binary; ensure_binary()"
WORKDIR /data
EXPOSE 8766
# Every command, `init` too, stops here when its user cannot write the mounted folder, before it can half start.
COPY --chmod=755 <<'EOF' /usr/local/bin/starpulse-entrypoint
#!/bin/sh
for folder in "$PWD" "$PWD/.starpulse"; do
    if [ -e "$folder" ] && ! [ -w "$folder" ]; then
        echo "starpulse: user $(id -u):$(id -g) cannot write ${STARPULSE_FOLDER:-$PWD} ($folder in the container):" \
            "give that user the folder, or run the container as its owner" >&2
        exit 78
    fi
done
exec "$@"
EOF
ENTRYPOINT ["starpulse-entrypoint"]
# Every interface of the container; what the host publishes decides who reaches it.
ENV STARPULSE_INTAKE_HOST=0.0.0.0
CMD ["starpulse", "serve", "--host", "0.0.0.0"]
