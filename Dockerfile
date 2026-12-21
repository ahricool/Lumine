FROM --platform=$BUILDPLATFORM node:24-slim AS ui
WORKDIR /build
RUN corepack enable
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev && mkdir data && chown 10001:10001 data
COPY alembic.ini ./
COPY migrations/ migrations/
COPY src/ src/
COPY --from=ui /build/dist web/dist
ARG LUMINE_REVISION
ENV LUMINE_REVISION=$LUMINE_REVISION
ENV USER=lumine PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8000
CMD ["sh", "-ec", ".venv/bin/alembic upgrade head && exec .venv/bin/uvicorn lumine.api:app --host 0.0.0.0 --port 8000"]
