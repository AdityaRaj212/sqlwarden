# The sqlwarden service image (M6). Used by deploy/compose.yaml; see docs/onboarding.md.
#
# Two stages: uv installs the locked dependencies and sqlwarden into a virtual
# environment, and only that environment is copied into the final image. No compiler,
# no uv and no source tree in the image that runs. Base images are pinned by digest, so
# a rebuild gets the same Python and the same uv (ADR 0002, ADR 0003).

FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.10@sha256:cbe0a44ba994e327b8fe7ed72beef1aaa7d2c4c795fd406d1dbf328bacb2f1c5 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
# A fixed, unprivileged user. Compose can run it as the host user instead (see there).
RUN groupadd --system --gid 10001 sqlwarden \
    && useradd --system --uid 10001 --gid 10001 --no-create-home sqlwarden
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
# The configuration and the semantic files are mounted here.
WORKDIR /srv
USER sqlwarden
EXPOSE 8000
ENTRYPOINT ["sqlwarden"]
# Inside the container the server must listen on every interface to be reachable; the
# Compose file publishes the port on the host's loopback address only.
CMD ["serve", "--host", "0.0.0.0", "--config", "/srv/sqlwarden.yaml"]
