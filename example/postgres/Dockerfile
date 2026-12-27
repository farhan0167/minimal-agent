# Built from the repo root (see compose.yaml), so the image has this
# checkout of mini-agent-kit and its web UI. Outside this repo, install the
# release instead: `pip install "mini-agent-kit[server,postgres]"`.

FROM node:22-slim AS ui
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npx vite build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/venv PATH="/venv/bin:$PATH" PYTHONUNBUFFERED=1
COPY minimal_agent /src/minimal_agent
COPY --from=ui /web/dist /src/minimal_agent/src/minimal_agent/server/static
WORKDIR /src/example/postgres
COPY example/postgres/pyproject.toml example/postgres/uv.lock ./
RUN uv sync --frozen
COPY example/postgres/*.py ./
