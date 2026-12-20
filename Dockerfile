# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS frontend-build
WORKDIR /src/frontend
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_BASE_URL=""
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY frontend/ ./
RUN mkdir -p public && npm run build

FROM python:3.11-slim-bookworm AS python-build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY backend/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
RUN --mount=type=cache,target=/root/.cache/pip pip install -r /tmp/requirements.txt
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

FROM python:3.11-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    nginx-light tini libstdc++6 libglib2.0-0 libgl1 ca-certificates fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=python-build /opt/venv /opt/venv
COPY --from=python-build /opt/tiktoken-cache /opt/tiktoken-cache
COPY --from=frontend-build /usr/local/bin/node /usr/local/bin/node
WORKDIR /app
ENV PATH="/opt/venv/bin:$PATH" PYTHONPATH=/app/backend PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 NEXT_TELEMETRY_DISABLED=1 NODE_ENV=production \
    XDG_CACHE_HOME=/app/.cache TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache \
    HF_HOME=/app/.cache/huggingface
COPY backend/ /app/backend/
COPY ability_tree.json /app/ability_tree.json
COPY --from=frontend-build /src/frontend/.next/standalone/ /app/frontend/
COPY --from=frontend-build /src/frontend/.next/static/ /app/frontend/.next/static/
COPY --from=frontend-build /src/frontend/public/ /app/frontend/public/
COPY docker/ /app/docker/
RUN mkdir -p /app/output /app/.cache
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "/app/docker/healthcheck.py"]
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/app/docker/start.py"]
