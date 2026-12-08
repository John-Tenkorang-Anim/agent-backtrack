# Agent Backtrack: the API with the web UI built in, served on port 8000.
#   docker compose up --build        (starts Postgres too; see README)

# 1. Build the web UI.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# 2. The Python app. An editable install keeps sql/ and web/dist where the package
# expects them (next to backtrack/).
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml README.md LICENSE ./
COPY backtrack ./backtrack
RUN pip install --no-cache-dir -e .
COPY sql ./sql
COPY demo ./demo
COPY --from=web /web/dist ./web/dist

RUN useradd --create-home backtrack
USER backtrack

EXPOSE 8000
# install is idempotent, so every start makes sure the schema is current.
CMD ["sh", "-c", "backtrack install && exec uvicorn backtrack.api.main:app --host 0.0.0.0 --port 8000"]
